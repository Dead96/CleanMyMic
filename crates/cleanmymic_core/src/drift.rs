//! PI controller that keeps the output ring's *trough* at a target by nudging the resampling ratio.
//! Port of `src/cleanmymic/drift.py` (same constants, same anti-windup).

// Loop dynamics (the plant is an integrator: ratio error x 48000 samples/s moves the fill, one update per 10 ms chunk):
// wn = sqrt(ki * 48000 * 100), damping = kp * 48000 / (2 * wn). The first version (1e-6, 2e-9) had a damping of only
// 0.25: after a burst of late Bluetooth audio the integral wound up and the fill swung 52 ms -> 2.4 ms with a ~60 s period
// (underruns audible as one-second "robotic" voice in a real call). These give a damping of about 1.
const KP: f64 = 3.5e-6;
const KI: f64 = 1.5e-9;

pub struct DriftController {
    pub target: f64,
    kp: f64,
    ki: f64,
    max: f64,
    int_max: f64,
    alpha: f64,
    fill: Option<f64>,
    integral: f64,
    pub factor: f64,
}

impl DriftController {
    pub fn new(target: f64) -> Self {
        Self::with_gains(target, KP, KI)
    }

    pub fn with_gains(target: f64, kp: f64, ki: f64) -> Self {
        // +-5000 ppm: a Bluetooth HFP microphone clock was measured ~1800 ppm away from CABLE's, more than the
        // original +-1000 ppm range (0.5% is about 9 cents: inaudible on speech).
        let max = 5000.0e-6;
        DriftController {
            target,
            kp,
            ki,
            max,
            // Clocks can differ by several hundred ppm (QPC vs CABLE measured ~540 ppm).
            int_max: 0.9 * max,
            alpha: 0.02,
            fill: None,
            integral: 0.0,
            factor: 1.0,
        }
    }

    pub fn ppm(&self) -> f64 {
        (self.factor - 1.0) * 1e6
    }

    pub fn smoothed_fill(&self) -> f64 {
        self.fill.unwrap_or(self.target)
    }

    /// Feed the current trough (samples); returns the ratio factor to use next.
    pub fn update(&mut self, fill_samples: f64) -> f64 {
        let f = match self.fill {
            None => fill_samples,
            Some(prev) => prev + self.alpha * (fill_samples - prev),
        };
        self.fill = Some(f);
        let err = f - self.target; // > 0: too much buffered -> produce fewer samples
        // Conditional integration: while saturated, only integrate if it moves the integral back to zero.
        let saturated = (self.kp * err + self.ki * (self.integral + err)).abs() > self.max;
        if !saturated || self.integral * err < 0.0 {
            self.integral += err;
        }
        let limit = self.int_max / self.ki;
        self.integral = self.integral.clamp(-limit, limit);
        let corr = (self.kp * err + self.ki * self.integral).clamp(-self.max, self.max);
        self.factor = 1.0 - corr;
        self.factor
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn simulate(true_ppm: f64, start_fill: f64, minutes: usize) -> (f64, f64) {
        let target = 1440.0;
        let mut ctl = DriftController::new(target);
        let mut fill = start_fill;
        for _ in 0..(minutes * 6000) {
            // 10 ms steps; the producer runs `true_ppm` fast relative to the consumer
            let produced = 480.0 * (1.0 + true_ppm * 1e-6) * ctl.factor;
            fill += produced - 480.0;
            ctl.update(fill);
        }
        (fill - target, ctl.ppm())
    }

    /// Producer 1800 ppm fast (Bluetooth mic), settled for 3 minutes, then a burst of late audio adds `burst` samples to the
    /// fill at once. Returns (lowest fill relative to target after the burst, error 4 minutes later, largest |ppm| seen).
    fn burst_response(kp: f64, ki: f64, burst: f64) -> (f64, f64, f64) {
        let target = 960.0;
        let mut ctl = DriftController::with_gains(target, kp, ki);
        let mut fill = target;
        let step = |ctl: &mut DriftController, fill: &mut f64| {
            *fill += 480.0 * (1.0 + 1800e-6) * ctl.factor - 480.0;
            ctl.update(*fill);
        };
        for _ in 0..18_000 {
            step(&mut ctl, &mut fill);
        }
        fill += burst;
        let (mut lowest, mut max_ppm) = (f64::MAX, 0f64);
        for _ in 0..24_000 {
            step(&mut ctl, &mut fill);
            lowest = lowest.min(fill - target);
            max_ppm = max_ppm.max(ctl.ppm().abs());
        }
        (lowest, fill - target, max_ppm)
    }

    #[test]
    fn a_burst_of_late_audio_does_not_make_the_fill_undershoot() {
        // 30 ms of backlog (the high-water mark drops anything above 40 ms, so this is the worst that gets through).
        let (lowest, final_err, _) = burst_response(KP, KI, 1440.0);
        assert!(lowest > -240.0, "undershoot of {lowest} samples (5 ms) would starve the renderer");
        assert!(final_err.abs() < 60.0, "final error {final_err}");
        // The first tuning wound up and swung well below the target (regression guard: the test must be able to fail).
        let (old_lowest, old_final, old_ppm) = burst_response(1.0e-6, 2.0e-9, 1440.0);
        let (_, _, new_ppm) = burst_response(KP, KI, 1440.0);
        println!("new: lowest {lowest:.0}, final {final_err:.0}, max |ppm| {new_ppm:.0}; old: lowest {old_lowest:.0}, final {old_final:.0}, max |ppm| {old_ppm:.0}");
        assert!(old_lowest < -600.0, "old gains no longer reproduce the problem ({old_lowest})");
    }

    #[test]
    fn converges_on_300ppm_mismatch() {
        let (err, ppm) = simulate(300.0, 1440.0, 33);
        assert!(err.abs() < 20.0, "err {err}");
        assert!((ppm + 300.0).abs() < 40.0, "ppm {ppm}");
    }

    #[test]
    fn converges_on_1800ppm_mismatch_like_a_bluetooth_mic() {
        let (err, ppm) = simulate(1800.0, 960.0, 10);
        assert!(err.abs() < 40.0, "err {err}");
        assert!((ppm + 1800.0).abs() < 150.0, "ppm {ppm}");
    }

    #[test]
    fn converges_on_540ppm_mismatch_from_a_bad_start() {
        // Regression for the windup seen in the Python pipeline: start 40 ms too full, clocks 540 ppm apart.
        let (err, ppm) = simulate(540.0, 1440.0 + 1920.0, 10);
        assert!(err.abs() < 30.0, "err {err}");
        assert!((ppm + 540.0).abs() < 60.0, "ppm {ppm}");
    }
}
