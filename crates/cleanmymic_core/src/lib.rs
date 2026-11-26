//! CleanMyMic native real-time core.

pub mod capture;
pub mod diag;
pub mod drift;
pub mod dsp;
pub mod engine;
pub mod gate;
pub mod render;
pub mod tap;
pub mod resample;
pub mod ring;
pub mod winutil;

use std::sync::Mutex;

use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::engine::{Engine, EngineConfig};

/// Version of the native core.
#[pyfunction]
fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

/// Sanity check that the extension really runs native code: sum of squares of a slice.
#[pyfunction]
fn sum_squares(x: Vec<f32>) -> f32 {
    x.iter().map(|v| v * v).sum()
}

/// Current time in seconds on the QPC clock: the same base as Python's `time.perf_counter()`.
#[pyfunction]
fn now() -> f64 {
    winutil::qpc_seconds()
}

/// Diagnostics: intervals (us) between wake-ups of a bare timer thread.
#[pyfunction]
fn timer_jitter(py: Python<'_>, seconds: f64, period_us: u64, boost: bool) -> Vec<u32> {
    py.detach(|| diag::timer_jitter(seconds, period_us, boost))
}

#[pyfunction]
fn spin_start(n: usize) {
    diag::spin_start(n);
}

#[pyfunction]
fn spin_stop() {
    diag::spin_stop();
}

/// Active endpoints with mix format and engine periods (capture or render).
#[pyfunction]
fn list_devices<'py>(py: Python<'py>, capture: bool) -> PyResult<Vec<Bound<'py, PyDict>>> {
    let mut out = Vec::new();
    for e in capture::list_devices(capture) {
        let d = PyDict::new(py);
        d.set_item("name", e.name)?;
        d.set_item("rate", e.rate)?;
        d.set_item("channels", e.channels)?;
        d.set_item("bits", e.bits)?;
        d.set_item("default_period_frames", e.default_period_frames)?;
        d.set_item("min_period_frames", e.min_period_frames)?;
        d.set_item("error", e.error)?;
        out.push(d);
    }
    Ok(out)
}

/// Capture `seconds` of mono audio from an endpoint: returns (info dict, samples). For probes and tests.
#[pyfunction]
fn capture_samples<'py>(py: Python<'py>, name: String, seconds: f64) -> PyResult<(Bound<'py, PyDict>, Vec<f32>)> {
    use std::sync::atomic::Ordering;
    use std::sync::{Arc, Mutex as StdMutex};
    let buf: Arc<StdMutex<Vec<f32>>> = Arc::new(StdMutex::new(Vec::new()));
    let sink_buf = buf.clone();
    let (info, stats) = py
        .detach(|| -> Result<_, String> {
            let mut cap = capture::Capturer::start(
                &name,
                128,
                true,
                Box::new(move |m: &[f32], _t: f64| sink_buf.lock().unwrap().extend_from_slice(m)),
            )?;
            std::thread::sleep(std::time::Duration::from_secs_f64(seconds));
            cap.stop();
            Ok((cap.info.clone(), cap.stats.clone()))
        })
        .map_err(PyRuntimeError::new_err)?;
    let d = PyDict::new(py);
    d.set_item("endpoint", info.endpoint)?;
    d.set_item("rate", info.rate)?;
    d.set_item("channels", info.channels)?;
    d.set_item("period_frames", info.period_frames)?;
    d.set_item("min_period_frames", info.min_period_frames)?;
    d.set_item("buffer_frames", info.buffer_frames)?;
    d.set_item("low_latency", info.low_latency)?;
    d.set_item("note", info.note)?;
    d.set_item("packets", stats.packets.load(Ordering::Relaxed))?;
    d.set_item("discontinuities", stats.discontinuities.load(Ordering::Relaxed))?;
    d.set_item("gap_max_ms", stats.gap_max_us.load(Ordering::Relaxed) as f64 / 1000.0)?;
    let samples = std::mem::take(&mut *buf.lock().unwrap());
    Ok((d, samples))
}

/// Offline enhancement with the exact streaming code (parity with the real-time path).
/// `samples`: mono 48 kHz floats. Returns the enhanced signal, delay-compensated to the input length.
#[pyfunction]
fn enhance(py: Python<'_>, samples: Vec<f32>, mode: String) -> PyResult<Vec<f32>> {
    use crate::dsp::{EnhancerBank, Mode, BANK_DELAY, FRAME};
    let m = Mode::parse(&mode).ok_or_else(|| PyRuntimeError::new_err(format!("unknown mode {mode:?}")))?;
    if m == Mode::Off {
        return Ok(samples);
    }
    Ok(py.detach(move || {
        let mut bank = EnhancerBank::new(m);
        let n = samples.len();
        let total = (n + BANK_DELAY).div_ceil(FRAME) * FRAME;
        let mut buf = samples;
        buf.resize(total, 0.0);
        for f in buf.chunks_exact_mut(FRAME) {
            bank.process(f);
        }
        buf[BANK_DELAY..BANK_DELAY + n].to_vec()
    }))
}

/// Raise the process priority class and opt out of power throttling; returns (priority ok, EcoQoS opt-out ok).
#[pyfunction]
fn boost_process() -> (bool, bool) {
    winutil::boost_process()
}

/// (ControlMask, StateMask) of the process power-throttling setting, or None.
#[pyfunction]
fn process_throttling_state() -> Option<(u32, u32)> {
    winutil::throttling_state()
}

/// Diagnostics: hold a silent Communications-category render stream open for `seconds` (what a call app does).
#[pyfunction]
#[pyo3(signature = (seconds, device=None, level=0.0))]
fn diag_comm_stream(py: Python<'_>, seconds: f64, device: Option<String>, level: f32) -> PyResult<String> {
    py.detach(|| diag::comm_stream(seconds, device.as_deref(), level)).map_err(PyRuntimeError::new_err)
}

/// How many other processes are capturing from the endpoint whose name contains `device` (e.g. "CABLE Output" = call apps that
/// use the virtual cable as their microphone). Raises if no such active endpoint exists.
#[pyfunction]
fn capture_active_sessions(device: String) -> PyResult<u32> {
    crate::capture::active_capture_sessions(&device).map_err(PyRuntimeError::new_err)
}

/// Windows default audio devices as a dict: playback/recording x default/communications (device names).
#[pyfunction]
fn default_devices<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    for (k, v) in diag::default_devices() {
        d.set_item(k, v)?;
    }
    Ok(d)
}

/// Real-time engine (R2: injected/test-source input, IAudioClient3 render to the virtual cable).
#[pyclass]
struct PyEngine {
    inner: Mutex<Engine>,
}

#[pymethods]
impl PyEngine {
    #[new]
    #[pyo3(signature = (output="CABLE Input".to_string(), in_rate=16000, target_ms=20.0, period_frames=128,
                        queue_periods=3, worker_boost=true, render_boost=true, record_intervals=false,
                        input=None, capture_period_frames=128, mode="off".to_string(), ducking_optout=true, monitor=None, atten_db=100.0))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        output: String,
        in_rate: u32,
        target_ms: f64,
        period_frames: u32,
        queue_periods: u32,
        worker_boost: bool,
        render_boost: bool,
        record_intervals: bool,
        input: Option<String>,
        capture_period_frames: u32,
        mode: String,
        ducking_optout: bool,
        monitor: Option<String>,
        atten_db: f32,
    ) -> PyResult<Self> {
        let mode = crate::dsp::Mode::parse(&mode)
            .ok_or_else(|| PyRuntimeError::new_err(format!("unknown mode {mode:?} (off, bypass, rnnoise, dfn3)")))?;
        let cfg = EngineConfig {
            mode, output, input, capture_period_frames, in_rate, target_ms, period_frames, queue_periods, worker_boost,
            render_boost, record_intervals, ducking_optout, monitor, atten_db,
        };
        let engine = Engine::new(cfg).map_err(PyRuntimeError::new_err)?;
        Ok(PyEngine { inner: Mutex::new(engine) })
    }

    fn start(&self) -> PyResult<()> {
        self.inner.lock().unwrap().start().map_err(PyRuntimeError::new_err)
    }

    fn start_test_source(&self) {
        self.inner.lock().unwrap().start_test_source();
    }

    fn fire_click(&self, level: f32) {
        self.inner.lock().unwrap().fire_click(level);
    }

    fn render_intervals(&self) -> Vec<u32> {
        self.inner.lock().unwrap().render_intervals()
    }

    fn render_event_times(&self) -> Vec<f64> {
        self.inner.lock().unwrap().render_event_times()
    }

    fn set_mode(&self, mode: String) -> PyResult<()> {
        let m = crate::dsp::Mode::parse(&mode)
            .ok_or_else(|| PyRuntimeError::new_err(format!("unknown mode {mode:?} (off, bypass, rnnoise, dfn3)")))?;
        self.inner.lock().unwrap().set_mode(m).map_err(PyRuntimeError::new_err)
    }

    fn set_atten(&self, db: f32) {
        self.inner.lock().unwrap().set_atten(db);
    }

    fn atten(&self) -> f32 {
        self.inner.lock().unwrap().atten()
    }

    fn mode(&self) -> String {
        self.inner.lock().unwrap().mode().name().to_string()
    }

    /// Speaker gate, analysis side: start/stop feeding the 16 kHz analysis ring (the enhanced audio *before* the gate gain).
    fn gate_tap(&self, on: bool) {
        self.inner.lock().unwrap().gate_tap(on);
    }

    /// Everything the analysis ring holds, 16 kHz mono (empty when the tap is off). Call it from one thread only.
    fn read_gate_audio(&self) -> Vec<f32> {
        self.inner.lock().unwrap().read_gate_audio()
    }

    /// Speaker gate, output side: target linear gain of the outgoing audio (1.0 = open), applied with a smoother.
    fn set_gate_gain(&self, gain: f32) {
        self.inner.lock().unwrap().set_gate_gain(gain);
    }

    fn gate_gain(&self) -> f32 {
        self.inner.lock().unwrap().gate_gain()
    }

    #[pyo3(signature = (dir, max_seconds=300.0))]
    fn tap_start(&self, dir: String, max_seconds: f64) -> PyResult<(String, String)> {
        self.inner.lock().unwrap().tap_start(&dir, max_seconds).map_err(PyRuntimeError::new_err)
    }

    fn tap_stop(&self) {
        self.inner.lock().unwrap().tap_stop();
    }

    fn arm_mic_clicks(&self) {
        self.inner.lock().unwrap().arm_mic_clicks();
    }

    fn mic_click_times(&self) -> Vec<f64> {
        self.inner.lock().unwrap().mic_click_times()
    }

    fn click_times(&self) -> Vec<f64> {
        self.inner.lock().unwrap().click_times()
    }

    fn inject(&self, chunk: Vec<f32>) -> usize {
        self.inner.lock().unwrap().shared.inject(&chunk)
    }

    fn stop(&self) {
        self.inner.lock().unwrap().stop();
    }

    fn stats<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let s = self.inner.lock().unwrap().snapshot();
        let d = PyDict::new(py);
        d.set_item("fill_ms", s.fill_ms)?;
        d.set_item("trough_ms", s.trough_ms)?;
        d.set_item("ppm", s.ppm)?;
        d.set_item("underruns", s.underruns)?;
        d.set_item("missing_samples", s.missing)?;
        d.set_item("reads", s.reads)?;
        d.set_item("min_fill_ms", s.min_fill_ms)?;
        d.set_item("in_overruns", s.in_overruns)?;
        d.set_item("out_overruns", s.out_overruns)?;
        d.set_item("frames", s.frames)?;
        d.set_item("dropped_frames", s.dropped_frames)?;
        d.set_item("starve_skipped_ms", s.skipped_ms)?;
        d.set_item("avg_frame_us", s.avg_frame_us)?;
        d.set_item("max_frame_us", s.max_frame_us)?;
        d.set_item("underrun_events", s.underrun_events)?;
        d.set_item("internal_latency_ms", s.latency_ms_internal)?;
        d.set_item("monitor_endpoint", s.monitor.unwrap_or_default())?;
        d.set_item("monitor_error", s.monitor_error)?;
        d.set_item("monitor_starved", s.monitor_starved)?;
        if let Some(c) = s.capture {
            d.set_item("capture_endpoint", c.info.endpoint.clone())?;
            d.set_item("capture_rate", c.info.rate)?;
            d.set_item("capture_channels", c.info.channels)?;
            d.set_item("capture_period_frames", c.info.period_frames)?;
            d.set_item("capture_min_period_frames", c.info.min_period_frames)?;
            d.set_item("capture_buffer_frames", c.info.buffer_frames)?;
            d.set_item("capture_low_latency", c.info.low_latency)?;
            d.set_item("capture_note", c.info.note.clone())?;
            d.set_item("capture_cycles", c.cycles)?;
            d.set_item("capture_packets", c.packets)?;
            d.set_item("capture_frames", c.frames)?;
            d.set_item("capture_discontinuities", c.discontinuities)?;
            d.set_item("capture_silent_packets", c.silent_packets)?;
            d.set_item("capture_stalls", c.stalls)?;
            d.set_item("capture_gap_gt5ms", c.gap_gt5)?;
            d.set_item("capture_gap_gt10ms", c.gap_gt10)?;
            d.set_item("capture_gap_gt30ms", c.gap_gt30)?;
            d.set_item("capture_gap_max_ms", c.gap_max_ms)?;
            d.set_item("capture_age_avg_ms", c.age_avg_ms)?;
            d.set_item("capture_age_max_ms", c.age_max_ms)?;
            d.set_item("capture_peak", c.peak)?;
            d.set_item("capture_mmcss", c.mmcss)?;
        }
        if let Some(r) = s.render {
            d.set_item("endpoint", r.endpoint)?;
            d.set_item("period_frames", r.period_frames)?;
            d.set_item("min_period_frames", r.min_period_frames)?;
            d.set_item("buffer_frames", r.buffer_frames)?;
            d.set_item("render_cycles", r.cycles)?;
            d.set_item("render_stalls", r.stalls)?;
            d.set_item("render_starved", r.starved)?;
            d.set_item("gap_gt5ms", r.gap_gt5)?;
            d.set_item("gap_gt10ms", r.gap_gt10)?;
            d.set_item("gap_gt30ms", r.gap_gt30)?;
            d.set_item("gap_max_ms", r.gap_max_ms)?;
            d.set_item("render_mmcss", r.mmcss)?;
            d.set_item("render_ducking_optout", r.ducking_optout)?;
        }
        Ok(d)
    }
}

#[pymodule]
fn cleanmymic_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(version, m)?)?;
    m.add_function(wrap_pyfunction!(sum_squares, m)?)?;
    m.add_function(wrap_pyfunction!(now, m)?)?;
    m.add_function(wrap_pyfunction!(boost_process, m)?)?;
    m.add_function(wrap_pyfunction!(process_throttling_state, m)?)?;
    m.add_function(wrap_pyfunction!(diag_comm_stream, m)?)?;
    m.add_function(wrap_pyfunction!(default_devices, m)?)?;
    m.add_function(wrap_pyfunction!(capture_active_sessions, m)?)?;
    m.add_function(wrap_pyfunction!(enhance, m)?)?;
    m.add_function(wrap_pyfunction!(list_devices, m)?)?;
    m.add_function(wrap_pyfunction!(capture_samples, m)?)?;
    m.add_function(wrap_pyfunction!(timer_jitter, m)?)?;
    m.add_function(wrap_pyfunction!(spin_start, m)?)?;
    m.add_function(wrap_pyfunction!(spin_stop, m)?)?;
    m.add_class::<PyEngine>()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    #[test]
    fn sum_squares_works() {
        assert_eq!(super::sum_squares(vec![1.0, 2.0, 3.0]), 14.0);
    }
}
