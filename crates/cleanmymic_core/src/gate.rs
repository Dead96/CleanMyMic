//! Pieces of the speaker gate that live in the real-time path (the decisions are made in Python, see `cleanmymic.gate`):
//! a 48 -> 16 kHz decimator that feeds the analysis ring, and the smoothed gain applied to the outgoing audio.

use crate::resample::{FRAME, MODEL_RATE};

const TAPS: usize = 33;
const DECIM: usize = 3;
/// Output of the analysis tap: what the speaker embedding model expects.
pub const GATE_RATE: u32 = MODEL_RATE / DECIM as u32;

/// Windowed-sinc low-pass (cut-off 7 kHz) followed by keeping every third sample, with state kept across frames.
pub struct Decim3 {
    taps: [f32; TAPS],
    hist: [f32; TAPS - 1],
}

impl Default for Decim3 {
    fn default() -> Self {
        Self::new()
    }
}

impl Decim3 {
    pub fn new() -> Self {
        let fc = 7_000.0 / MODEL_RATE as f64; // cycles per sample
        let mid = (TAPS - 1) as f64 / 2.0;
        let mut taps = [0f32; TAPS];
        let mut sum = 0.0;
        for (i, t) in taps.iter_mut().enumerate() {
            let x = i as f64 - mid;
            let sinc = if x == 0.0 { 2.0 * fc } else { (2.0 * std::f64::consts::PI * fc * x).sin() / (std::f64::consts::PI * x) };
            let w = 0.54 - 0.46 * (2.0 * std::f64::consts::PI * i as f64 / (TAPS - 1) as f64).cos();
            let v = sinc * w;
            sum += v;
            *t = v as f32;
        }
        for t in taps.iter_mut() {
            *t = (*t as f64 / sum) as f32; // unity gain at DC
        }
        Decim3 { taps, hist: [0.0; TAPS - 1] }
    }

    /// `x.len()` must be a multiple of 3 (a 10 ms frame is 480 samples). Appends `x.len() / 3` samples to `out`.
    pub fn process(&mut self, x: &[f32], out: &mut Vec<f32>) {
        debug_assert!(x.len() % DECIM == 0 && x.len() <= FRAME);
        let mut buf = [0f32; TAPS - 1 + FRAME];
        buf[..TAPS - 1].copy_from_slice(&self.hist);
        buf[TAPS - 1..TAPS - 1 + x.len()].copy_from_slice(x);
        for k in (0..x.len()).step_by(DECIM) {
            // y[k] = sum_j taps[j] * x[k - j]; buf index of x[k] is k + TAPS - 1.
            let mut acc = 0.0f32;
            for (j, t) in self.taps.iter().enumerate() {
                acc += t * buf[k + TAPS - 1 - j];
            }
            out.push(acc);
        }
        let n = x.len();
        self.hist.copy_from_slice(&buf[n..n + TAPS - 1]);
    }
}

/// Gain applied to the outgoing audio. The target is set from another thread; the applied gain follows it with a
/// one-pole smoother, slowly when going down (no audible "gating" click) and quickly when coming back up (the user's
/// first syllable must not be eaten). At target 1.0 and settled gain 1.0 the audio is left untouched, bit for bit.
pub struct GateSmoother {
    g: f32,
    down: f32,
    up: f32,
}

impl Default for GateSmoother {
    fn default() -> Self {
        Self::new()
    }
}

impl GateSmoother {
    const DOWN_MS: f64 = 80.0;
    const UP_MS: f64 = 15.0;

    pub fn new() -> Self {
        let coef = |ms: f64| (1.0 - (-1.0 / (ms / 1000.0 * MODEL_RATE as f64)).exp()) as f32;
        GateSmoother { g: 1.0, down: coef(Self::DOWN_MS), up: coef(Self::UP_MS) }
    }

    pub fn gain(&self) -> f32 {
        self.g
    }

    pub fn apply(&mut self, target: f32, x: &mut [f32]) {
        if self.g == 1.0 && target == 1.0 {
            return;
        }
        for s in x.iter_mut() {
            let c = if target < self.g { self.down } else { self.up };
            self.g += (target - self.g) * c;
            if (target - self.g).abs() < 1e-4 {
                self.g = target;
            }
            *s *= self.g;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tone(freq: f64, n: usize) -> Vec<f32> {
        (0..n).map(|i| (2.0 * std::f64::consts::PI * freq * i as f64 / MODEL_RATE as f64).sin() as f32).collect()
    }

    fn rms(x: &[f32]) -> f64 {
        (x.iter().map(|v| (*v as f64).powi(2)).sum::<f64>() / x.len() as f64).sqrt()
    }

    #[test]
    fn decimator_keeps_speech_band_and_removes_what_would_alias() {
        for (freq, lo, hi) in [(1_000.0, 0.69, 0.72), (4_000.0, 0.69, 0.72), (12_000.0, 0.0, 0.02)] {
            let mut d = Decim3::new();
            let x = tone(freq, FRAME * 40);
            let mut out = Vec::new();
            for f in x.chunks(FRAME) {
                d.process(f, &mut out);
            }
            assert_eq!(out.len(), x.len() / 3);
            let r = rms(&out[200..]); // skip the filter's start-up
            assert!(r >= lo && r <= hi, "{freq} Hz -> rms {r}");
        }
    }

    #[test]
    fn decimator_has_unity_gain_at_dc() {
        let mut d = Decim3::new();
        let mut out = Vec::new();
        for _ in 0..4 {
            d.process(&[0.5; FRAME], &mut out);
        }
        assert!((out[out.len() - 1] - 0.5).abs() < 1e-4);
    }

    #[test]
    fn open_gate_is_bit_exact_passthrough() {
        let mut g = GateSmoother::new();
        let src = tone(300.0, FRAME);
        let mut x = src.clone();
        g.apply(1.0, &mut x);
        assert_eq!(x, src);
    }

    #[test]
    fn gain_moves_smoothly_down_fast_up_and_settles_exactly() {
        let mut g = GateSmoother::new();
        let target = 0.056; // about -25 dB
        let mut max_step = 0f32;
        let mut prev = g.gain();
        let mut frames_down = 0;
        while g.gain() != target {
            let mut x = [1.0f32; FRAME];
            g.apply(target, &mut x);
            for v in x {
                max_step = max_step.max((v - prev).abs());
                prev = v;
            }
            frames_down += 1;
            assert!(frames_down < 100);
        }
        assert!(max_step < 0.01, "no step: {max_step}"); // a hard mute would jump by 0.94
        let mut frames_up = 0;
        while g.gain() != 1.0 {
            let mut x = [1.0f32; FRAME];
            g.apply(1.0, &mut x);
            frames_up += 1;
            assert!(frames_up < 100);
        }
        assert!(frames_up < frames_down, "opening ({frames_up} frames) is faster than closing ({frames_down})");
        let mut x = tone(300.0, FRAME);
        let src = x.clone();
        g.apply(1.0, &mut x);
        assert_eq!(x, src);
    }
}
