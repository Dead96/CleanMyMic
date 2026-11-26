//! Streaming resampler emitting fixed 480-sample frames at 48 kHz, with per-call ratio correction.

use audioadapter_buffers::direct::InterleavedSlice;
use rubato::{
    Adjustable, Async, FixedAsync, Resampler, SincInterpolationParameters, SincInterpolationType,
    WindowFunction,
};

pub const MODEL_RATE: u32 = 48_000;
pub const FRAME: usize = 480; // 10 ms at 48 kHz
const CUSHION: usize = 32; // slack so a one-sample-short chunk never skips a frame

pub struct StreamResampler {
    rs: Async<f32>,
    nominal: f64,
    chunk_in: usize,
    out_buf: Vec<f32>,
    stage: Vec<f32>,
    delay: usize,
    last_rel: f64,
}

impl StreamResampler {
    /// `chunk_in`: input samples per `push` (10 ms of input).
    pub fn new(in_rate: u32, chunk_in: usize) -> Result<Self, String> {
        let nominal = MODEL_RATE as f64 / in_rate as f64;
        let params = SincInterpolationParameters::new(64, WindowFunction::Blackman2)
            .oversampling_factor(256)
            .interpolation(SincInterpolationType::Linear);
        let rs = Async::<f32>::new_sinc(nominal, 1.01, &params, chunk_in, 1, FixedAsync::Input)
            .map_err(|e| format!("resampler: {e}"))?;
        let out_cap = rs.output_frames_max();
        let delay = rs.output_delay();
        Ok(StreamResampler {
            rs,
            nominal,
            chunk_in,
            out_buf: vec![0.0; out_cap],
            stage: Vec::with_capacity(4 * FRAME),
            delay,
            last_rel: 1.0,
        })
    }

    /// Samples (at 48 kHz) of latency this stage adds: filter delay + cushion.
    pub fn latency_samples(&self) -> usize {
        self.delay + CUSHION
    }

    pub fn nominal(&self) -> f64 {
        self.nominal
    }

    /// Resample one `chunk_in` chunk with ratio = nominal * `factor`; calls `emit` for every
    /// complete 480-sample frame that becomes available.
    pub fn push(&mut self, x: &[f32], factor: f64, mut emit: impl FnMut(&mut [f32])) -> Result<(), String> {
        assert_eq!(x.len(), self.chunk_in, "push needs exactly one chunk");
        if (factor - self.last_rel).abs() > 1e-9 {
            self.rs
                .set_resample_ratio_relative(factor, false)
                .map_err(|e| format!("ratio: {e}"))?;
            self.last_rel = factor;
        }
        let input = InterleavedSlice::new(x, 1, self.chunk_in).map_err(|e| format!("in adapter: {e:?}"))?;
        let cap = self.out_buf.len();
        let mut output = InterleavedSlice::new_mut(&mut self.out_buf[..], 1, cap)
            .map_err(|e| format!("out adapter: {e:?}"))?;
        let (_nin, nout) = self
            .rs
            .process_into_buffer(&input, &mut output, None)
            .map_err(|e| format!("process: {e}"))?;
        if self.stage.is_empty() && self.delay == 0 {
            // nothing special; keep the cushion invariant below
        }
        self.stage.extend_from_slice(&self.out_buf[..nout]);
        // First call: pre-fill with the cushion so a frame is ready right after every push.
        let mut start = 0;
        while self.stage.len() - start >= FRAME {
            emit(&mut self.stage[start..start + FRAME]);
            start += FRAME;
        }
        if start > 0 {
            self.stage.drain(..start);
        }
        Ok(())
    }

    /// Pre-fill the frame stage with `CUSHION` zeros (call once before the first push).
    pub fn prime(&mut self) {
        self.stage.clear();
        self.stage.resize(CUSHION, 0.0);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run_tone(in_rate: u32, hz: f32, secs: f32) -> (Vec<f32>, StreamResampler) {
        let chunk = (in_rate / 100) as usize;
        let mut rs = StreamResampler::new(in_rate, chunk).unwrap();
        rs.prime();
        let n = (in_rate as f32 * secs) as usize / chunk * chunk;
        let x: Vec<f32> = (0..n).map(|i| (2.0 * std::f32::consts::PI * hz * i as f32 / in_rate as f32).sin()).collect();
        let mut out = Vec::new();
        for c in x.chunks(chunk) {
            rs.push(c, 1.0, |f| out.extend_from_slice(f)).unwrap();
        }
        (out, rs)
    }

    #[test]
    fn upsampling_16k_to_48k_keeps_frequency_and_length() {
        let (out, _rs) = run_tone(16_000, 1000.0, 2.0);
        // ~3x samples (within a few frames of latency)
        assert!((out.len() as i64 - 3 * 32_000).abs() < 6 * FRAME as i64, "len {}", out.len());
        // locate the dominant frequency with a naive DFT bin search around 1 kHz
        let y = &out[12_000..12_000 + 24_000];
        let mut best = (0.0f64, 0.0f64);
        for hz in (900..1100).step_by(5) {
            let w = 2.0 * std::f64::consts::PI * hz as f64 / 48_000.0;
            let (mut re, mut im) = (0.0f64, 0.0f64);
            for (i, v) in y.iter().enumerate() {
                re += *v as f64 * (w * i as f64).cos();
                im += *v as f64 * (w * i as f64).sin();
            }
            let p = re * re + im * im;
            if p > best.1 {
                best = (hz as f64, p);
            }
        }
        assert!((best.0 - 1000.0).abs() <= 10.0, "peak {} Hz", best.0);
    }

    #[test]
    fn reports_filter_delay_and_snr_at_6khz() {
        let (out, rs) = run_tone(16_000, 6000.0, 2.0);
        let delay_ms = rs.latency_samples() as f64 / 48.0;
        println!("rubato 16k->48k: output_delay+cushion = {} samples = {delay_ms:.2} ms", rs.latency_samples());
        // SNR of the 6 kHz tone: fit a sinusoid at 6 kHz and measure the residual power
        let y = &out[12_000..12_000 + 24_000];
        let w = 2.0 * std::f64::consts::PI * 6000.0 / 48_000.0;
        let (mut c, mut s) = (0.0f64, 0.0f64);
        for (i, v) in y.iter().enumerate() {
            c += *v as f64 * (w * i as f64).cos();
            s += *v as f64 * (w * i as f64).sin();
        }
        let n = y.len() as f64;
        let (a, b) = (2.0 * c / n, 2.0 * s / n);
        let (mut sig, mut res) = (0.0f64, 0.0f64);
        for (i, v) in y.iter().enumerate() {
            let fit = a * (w * i as f64).cos() + b * (w * i as f64).sin();
            sig += fit * fit;
            res += (*v as f64 - fit).powi(2);
        }
        let snr = 10.0 * (sig / res.max(1e-30)).log10();
        println!("rubato 16k->48k SNR @6 kHz = {snr:.1} dB");
        assert!(snr > 60.0, "snr {snr}");
    }
}
