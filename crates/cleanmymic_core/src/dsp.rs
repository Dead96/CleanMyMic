//! Enhancers: DeepFilterNet3 (`dfn3_rs`) and RNNoise (`nnnoiseless`) behind one switchable bank.
//!
//! Design: **constant latency in every mode** (30 ms = DeepFilterNet3's algorithmic delay) so that switching never shifts the
//! timing and A/B comparisons are fair.
//! * `Bypass` and `Dfn3` are the same DFN3 chain with a different attenuation limit (0 dB = exactly the delayed input and no
//!   neural work, 100 dB = full enhancement); `dfn3_rs` ramps the limit smoothly (20 ms), so toggling is click free.
//! * `Rnnoise` is a separate path (RNNoise + a delay line that aligns it to 30 ms), blended with the DFN path by a 20 ms
//!   linear cross-fade. While it is not selected and its weight is 0, it does not run.
//! * `Off` (engine level, see `Engine`) does not use the bank at all: plain passthrough with no added latency.

use std::time::Duration;

use dfn3_rs::Denoiser;
use nnnoiseless::DenoiseState;

pub const FRAME: usize = 480; // 10 ms at 48 kHz
/// Algorithmic delay of every mode of the bank, in samples at 48 kHz (DeepFilterNet3: 30 ms).
pub const BANK_DELAY: usize = dfn3_rs::ALGORITHM_DELAY;
const FADE_SAMPLES: f32 = 960.0; // 20 ms

pub trait Enhancer: Send {
    /// Process one 480-sample (10 ms @ 48 kHz) mono frame in place.
    fn process(&mut self, frame: &mut [f32]);
    /// Algorithmic delay added, in samples at 48 kHz.
    fn latency_samples(&self) -> usize {
        0
    }
}

pub struct Passthrough;

impl Enhancer for Passthrough {
    fn process(&mut self, _frame: &mut [f32]) {}
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
#[repr(u8)]
pub enum Mode {
    /// Not part of the bank: the engine runs plain passthrough (latency 0). Only valid as the engine's initial mode.
    Off = 0,
    Bypass = 1,
    Rnnoise = 2,
    Dfn3 = 3,
}

impl Mode {
    pub fn from_u8(v: u8) -> Mode {
        match v {
            1 => Mode::Bypass,
            2 => Mode::Rnnoise,
            3 => Mode::Dfn3,
            _ => Mode::Off,
        }
    }

    pub fn parse(s: &str) -> Option<Mode> {
        match s.to_ascii_lowercase().as_str() {
            "off" => Some(Mode::Off),
            "bypass" => Some(Mode::Bypass),
            "rnnoise" => Some(Mode::Rnnoise),
            "dfn3" | "dfn" | "deepfilternet" => Some(Mode::Dfn3),
            _ => None,
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Mode::Off => "off",
            Mode::Bypass => "bypass",
            Mode::Rnnoise => "rnnoise",
            Mode::Dfn3 => "dfn3",
        }
    }
}

/// Fixed delay of `d` samples (`d == 0` is a pass-through).
pub struct DelayLine {
    buf: Vec<f32>,
    pos: usize,
}

impl DelayLine {
    pub fn new(d: usize) -> Self {
        DelayLine { buf: vec![0.0; d], pos: 0 }
    }

    pub fn process(&mut self, x: &mut [f32]) {
        if self.buf.is_empty() {
            return;
        }
        for v in x.iter_mut() {
            let out = self.buf[self.pos];
            self.buf[self.pos] = *v;
            *v = out;
            self.pos += 1;
            if self.pos == self.buf.len() {
                self.pos = 0;
            }
        }
    }
}

/// Algorithmic delay of the RNNoise path, in samples (measured by `rnnoise_delay_is_known` in the tests).
pub const RNNOISE_DELAY: usize = 480;

pub struct EnhancerBank {
    dfn: Box<Denoiser>,
    rnn: Box<DenoiseState<'static>>,
    rnn_delay: DelayLine,
    mode: Mode,
    dfn_db: f32,
    /// Attenuation limit used in `Dfn3` mode (dB): lower = more natural voice, less noise removed.
    dfn_limit: f32,
    rnn_w: f32,
    dfn_out: [f32; FRAME],
    rnn_in: [f32; FRAME],
    rnn_out: [f32; FRAME],
    pub last_lsnr: f32,
}

impl EnhancerBank {
    /// Allocates and warms up everything; call outside the real-time thread.
    pub fn new(mode: Mode) -> Self {
        let mut bank = EnhancerBank {
            dfn: Box::new(Denoiser::new()),
            rnn: DenoiseState::new(),
            rnn_delay: DelayLine::new(BANK_DELAY - RNNOISE_DELAY),
            mode: Mode::Bypass,
            dfn_db: 0.0,
            dfn_limit: 100.0,
            rnn_w: 0.0,
            dfn_out: [0.0; FRAME],
            rnn_in: [0.0; FRAME],
            rnn_out: [0.0; FRAME],
            last_lsnr: -15.0,
        };
        bank.dfn.set_attenuation_limit(0.0);
        bank.prewarm();
        bank.set_mode(mode);
        bank
    }

    /// Runs a few quiet frames through both neural paths so weights are paged in and caches are hot: the first DFN3 frame
    /// after construction used to cost ~3.7 ms, which showed up as an underrun at the first mode switch.
    fn prewarm(&mut self) {
        fn fill(seed: &mut u32, buf: &mut [f32], scale: f32) {
            for v in buf.iter_mut() {
                *seed ^= *seed << 13;
                *seed ^= *seed >> 17;
                *seed ^= *seed << 5;
                *v = (*seed as f32 / u32::MAX as f32 * 2.0 - 1.0) * scale;
            }
        }
        let mut seed = 0x9E37_79B9u32;
        let mut buf = [0f32; FRAME];
        self.dfn.set_thresholds(-100.0, 100.0, 100.0); // force every neural stage to run
        self.dfn.set_attenuation_limit(100.0);
        for _ in 0..16 {
            fill(&mut seed, &mut buf, 1e-3);
            self.dfn.process_frame(&mut buf);
        }
        self.dfn.reset();
        self.dfn.set_thresholds(-10.0, 30.0, 20.0); // upstream defaults
        self.dfn.set_attenuation_limit(0.0);
        let mut out = [0f32; FRAME];
        for _ in 0..16 {
            fill(&mut seed, &mut buf, 1e-3 * 32768.0);
            self.rnn.process_frame(&mut out, &buf);
        }
        self.rnn = DenoiseState::new();
        self.rnn_delay = DelayLine::new(BANK_DELAY - RNNOISE_DELAY);
    }

    pub fn mode(&self) -> Mode {
        self.mode
    }

    pub fn set_mode(&mut self, m: Mode) {
        // `Off` is handled by the engine; inside the bank it behaves like Bypass.
        self.mode = if m == Mode::Off { Mode::Bypass } else { m };
    }

    pub fn latency_samples(&self) -> usize {
        BANK_DELAY
    }

    /// Attenuation limit of the DFN3 mode in dB (clamped to 0..=100); changes are ramped over 20 ms.
    pub fn set_dfn_limit(&mut self, db: f32) {
        self.dfn_limit = db.clamp(0.0, 100.0);
    }

    pub fn process(&mut self, frame: &mut [f32]) {
        debug_assert_eq!(frame.len(), FRAME);
        let target_db = if self.mode == Mode::Dfn3 { self.dfn_limit } else { 0.0 };
        if target_db != self.dfn_db {
            self.dfn.set_attenuation_limit_smooth(target_db, Duration::from_millis(20));
            self.dfn_db = target_db;
        }
        self.dfn_out.copy_from_slice(frame);
        self.last_lsnr = self.dfn.process_frame(&mut self.dfn_out);

        let want_rnn = self.mode == Mode::Rnnoise;
        if want_rnn || self.rnn_w > 0.0 {
            for (o, v) in self.rnn_in.iter_mut().zip(frame.iter()) {
                *o = *v * 32768.0; // nnnoiseless expects 16-bit scaled floats
            }
            self.rnn.process_frame(&mut self.rnn_out, &self.rnn_in);
            for v in self.rnn_out.iter_mut() {
                *v *= 1.0 / 32768.0;
            }
            self.rnn_delay.process(&mut self.rnn_out);
            let target_w = if want_rnn { 1.0 } else { 0.0 };
            let step = 1.0 / FADE_SAMPLES;
            for i in 0..FRAME {
                let d = target_w - self.rnn_w;
                self.rnn_w += d.clamp(-step, step);
                frame[i] = (1.0 - self.rnn_w) * self.dfn_out[i] + self.rnn_w * self.rnn_out[i];
            }
        } else {
            frame.copy_from_slice(&self.dfn_out);
        }
    }
}

impl Enhancer for EnhancerBank {
    fn process(&mut self, frame: &mut [f32]) {
        EnhancerBank::process(self, frame);
    }

    fn latency_samples(&self) -> usize {
        BANK_DELAY
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn noise(n: usize, amp: f32, seed: u32) -> Vec<f32> {
        let mut s = seed;
        (0..n)
            .map(|_| {
                s ^= s << 13;
                s ^= s >> 17;
                s ^= s << 5;
                (s as f32 / u32::MAX as f32 * 2.0 - 1.0) * amp
            })
            .collect()
    }

    fn run(bank: &mut EnhancerBank, x: &[f32]) -> Vec<f32> {
        let mut out = x.to_vec();
        for f in out.chunks_exact_mut(FRAME) {
            bank.process(f);
        }
        out
    }

    #[test]
    fn bypass_is_exactly_the_input_delayed_by_30_ms() {
        let mut bank = EnhancerBank::new(Mode::Bypass);
        let x = noise(FRAME * 40, 0.3, 7);
        let y = run(&mut bank, &x);
        for i in BANK_DELAY..x.len() {
            assert!((y[i] - x[i - BANK_DELAY]).abs() < 1e-5, "sample {i}: {} vs {}", y[i], x[i - BANK_DELAY]);
        }
    }

    /// Speech-like test signal: harmonic stack on 120 Hz with a formant-ish tilt, 3 Hz syllable modulation.
    fn voiced(n: usize) -> Vec<f32> {
        (0..n)
            .map(|i| {
                let t = i as f32 / 48_000.0;
                let env = 0.5 + 0.5 * (2.0 * std::f32::consts::PI * 3.0 * t).sin();
                let mut v = 0.0;
                for k in 1..=25 {
                    let f = 120.0 * k as f32;
                    v += (1.0 / k as f32) * (2.0 * std::f32::consts::PI * f * t).sin();
                }
                0.25 * env * v
            })
            .collect()
    }

    /// Lag (in samples) where `y` best matches `x` (cross-correlation over 0..max_lag).
    fn best_lag(x: &[f32], y: &[f32], max_lag: usize) -> usize {
        let n = x.len() - max_lag;
        let mut best = (0usize, f32::MIN);
        for lag in (0..max_lag).step_by(1) {
            let mut c = 0.0f32;
            for i in (0..n).step_by(4) {
                c += x[i] * y[i + lag];
            }
            if c > best.1 {
                best = (lag, c);
            }
        }
        best.0
    }

    #[test]
    fn rnnoise_delay_is_known() {
        // RNNoise (+ alignment delay) must be aligned to BANK_DELAY like the other paths.
        let mut bank = EnhancerBank::new(Mode::Rnnoise);
        let x = voiced(FRAME * 300);
        let y = run(&mut bank, &x);
        let lag = best_lag(&x[FRAME * 100..], &y[FRAME * 100..], 2400);
        println!("RNNoise path (aligned): measured delay {lag} samples (target {BANK_DELAY})");
        assert!((lag as i64 - BANK_DELAY as i64).abs() <= 24, "delay {lag}");
    }

    #[test]
    fn raw_rnnoise_delay_value() {
        // Measures nnnoiseless' own delay (no alignment line) to set RNNOISE_DELAY.
        let mut rnn = DenoiseState::new();
        let x = voiced(FRAME * 300);
        let mut y = vec![0f32; x.len()];
        let (mut i, mut o) = ([0f32; FRAME], [0f32; FRAME]);
        for (xf, yf) in x.chunks_exact(FRAME).zip(y.chunks_exact_mut(FRAME)) {
            for k in 0..FRAME {
                i[k] = xf[k] * 32768.0;
            }
            rnn.process_frame(&mut o, &i);
            for k in 0..FRAME {
                yf[k] = o[k] / 32768.0;
            }
        }
        let lag = best_lag(&x[FRAME * 100..], &y[FRAME * 100..], 2400);
        println!("raw RNNoise delay: {lag} samples (constant RNNOISE_DELAY = {RNNOISE_DELAY})");
        assert!((lag as i64 - RNNOISE_DELAY as i64).abs() <= 24, "raw delay {lag}");
    }

    #[test]
    fn all_modes_stay_finite_and_switching_has_no_jump() {
        let mut bank = EnhancerBank::new(Mode::Bypass);
        let x = noise(FRAME * 120, 0.2, 11);
        let mut y = x.clone();
        let modes = [Mode::Bypass, Mode::Dfn3, Mode::Rnnoise, Mode::Dfn3, Mode::Bypass, Mode::Rnnoise];
        for (k, f) in y.chunks_exact_mut(FRAME).enumerate() {
            bank.set_mode(modes[(k / 20) % modes.len()]);
            bank.process(f);
        }
        assert!(y.iter().all(|v| v.is_finite()));
        let max_jump = y.windows(2).map(|w| (w[1] - w[0]).abs()).fold(0f32, f32::max);
        assert!(max_jump < 1.0, "max sample-to-sample jump {max_jump}");
    }

    #[test]
    fn a_lower_attenuation_limit_removes_less_noise() {
        let x = noise(FRAME * 200, 0.05, 21);
        let rms = |s: &[f32]| (s.iter().map(|v| v * v).sum::<f32>() / s.len() as f32).sqrt();
        let level = |limit: f32| {
            let mut bank = EnhancerBank::new(Mode::Dfn3);
            bank.set_dfn_limit(limit);
            let y = run(&mut bank, &x);
            20.0 * (rms(&y[FRAME * 100..]) / rms(&x[FRAME * 100..])).log10()
        };
        let (full, mid, light) = (level(100.0), level(30.0), level(12.0));
        println!("DFN3 on white noise: limit 100 dB -> {full:.1} dB, 30 dB -> {mid:.1} dB, 12 dB -> {light:.1} dB");
        assert!(light > -13.5 && light < -9.0, "12 dB limit gave {light}");
        assert!(mid > full && light > mid, "{full} {mid} {light}");
    }

    #[test]
    fn dfn3_reduces_stationary_noise() {
        let mut bank = EnhancerBank::new(Mode::Dfn3);
        let x = noise(FRAME * 200, 0.05, 21); // white noise, no speech
        let y = run(&mut bank, &x);
        let rms = |s: &[f32]| (s.iter().map(|v| v * v).sum::<f32>() / s.len() as f32).sqrt();
        let (a, b) = (rms(&x[FRAME * 100..]), rms(&y[FRAME * 100..]));
        let db = 20.0 * (b / a).log10();
        println!("DFN3 on white noise (no speech): level change {db:.1} dB");
        assert!(db < -10.0, "level change {db}");
    }
}
