//! Engine: ring_in -> resample (drift-adaptive) -> enhancer -> ring_out -> IAudioClient3 render.
//!
//! R2 scope: input comes from `inject()` or the built-in paced test source (silent latency tests);
//! mic capture arrives in R3. No Python thread is involved in the audio path.

use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, AtomicU8, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle, Thread};
use std::time::{Duration, Instant};

use crate::capture::{CaptureInfo, Capturer};
use crate::drift::DriftController;
use crate::dsp::{EnhancerBank, Mode};
use crate::gate::{Decim3, GateSmoother, GATE_RATE};
use crate::render::{RenderSource, Renderer};
use crate::resample::{StreamResampler, FRAME, MODEL_RATE};
use crate::tap::Tap;
use crate::ring::Ring;
use crate::winutil::{prepare_audio_thread, qpc_seconds};

#[derive(Clone, Debug)]
pub struct EngineConfig {
    pub output: String,
    /// Initial enhancer mode. `Off` = plain passthrough, no enhancer loaded (latency 0, cannot be switched to a
    /// real mode later); the other modes share one bank with a constant 30 ms delay and can be switched at runtime.
    pub mode: Mode,
    /// Capture endpoint name (substring). `None`: input comes from `inject()` / the test source at `in_rate`.
    pub input: Option<String>,
    pub capture_period_frames: u32,
    pub in_rate: u32,
    pub target_ms: f64,
    pub period_frames: u32,
    pub queue_periods: u32,
    pub worker_boost: bool,
    pub render_boost: bool,
    pub record_intervals: bool,
    /// Opt the output session out of Windows' communications ducking (default on).
    pub ducking_optout: bool,
    /// Optional monitor: a second render stream (48 kHz float endpoint, e.g. the headphones) that plays the processed
    /// audio so the user can hear what the other side hears. Never the virtual cable (it would loop back).
    pub monitor: Option<String>,
    /// Attenuation limit of the `dfn3` mode in dB (100 = full, lower keeps the voice more natural).
    pub atten_db: f32,
}

impl Default for EngineConfig {
    fn default() -> Self {
        EngineConfig {
            output: "CABLE Input".into(),
            mode: Mode::Off,
            input: None,
            capture_period_frames: 128,
            in_rate: 16_000,
            target_ms: 20.0,
            period_frames: 128,
            queue_periods: 3,
            worker_boost: true,
            render_boost: true,
            record_intervals: false,
            ducking_optout: true,
            monitor: None,
            atten_db: 100.0,
        }
    }
}

/// Fill above `target + HIGH_WATER_SAMPLES` (40 ms) triggers dropping of incoming frames.
const HIGH_WATER_SAMPLES: f64 = 40.0 * 48.0;

#[derive(Default)]
pub struct Stats {
    pub dropped_frames: AtomicU64,
    pub out_underruns: AtomicU64,
    pub out_missing: AtomicU64,
    pub out_reads: AtomicU64,
    pub min_fill: AtomicU64, // samples; u64::MAX until first read
    pub in_overruns: AtomicU64,
    pub out_overruns: AtomicU64,
    pub skipped_samples: AtomicU64, // audio dropped after device starvation to stay in step with real time
    pub frames: AtomicU64,
    pub frame_ns_sum: AtomicU64,
    pub frame_ns_max: AtomicU64,
    pub ppm_bits: AtomicU64,
    pub trough_bits: AtomicU64,
    pub underrun_events: Mutex<Vec<(u64, u64)>>,
}

pub struct Shared {
    pub cfg: EngineConfig,
    pub chunk_in: usize,
    pub ring_in: Ring,
    pub ring_out: Ring,
    pub ring_mon: Option<Ring>,
    pub monitor_error: Mutex<String>,
    pub stop: AtomicBool,
    pub mode: AtomicU8,
    pub atten_bits: AtomicU32, // DFN3 attenuation limit (dB, f32 bits)
    pub ring_gate: Ring,       // 16 kHz analysis audio for the speaker gate (enhanced, before the gate gain)
    pub gate_tap_on: AtomicBool,
    pub gate_gain_bits: AtomicU32, // target gain of the outgoing audio (f32 bits, 1.0 = open)
    pub primed: AtomicBool,
    pub prime: usize,
    pub target_samples: f64,
    pub stats: Stats,
    pub proc_thread: Mutex<Option<Thread>>,
    pub tap: Arc<Tap>,
    pub click_level_bits: AtomicU32,
    pub click_times: Mutex<Vec<f64>>,
    pub mic_armed: AtomicBool,
    pub mic_click_times: Mutex<Vec<f64>>,
    pub latency_samples: AtomicU64, // resampler + enhancer
}

impl Shared {
    fn wake(&self) {
        if let Some(t) = self.proc_thread.lock().unwrap().as_ref() {
            t.unpark();
        }
    }

    pub fn inject(&self, x: &[f32]) -> usize {
        let w = self.ring_in.write(x);
        if w < x.len() {
            self.stats.in_overruns.fetch_add((x.len() - w) as u64, Ordering::Relaxed);
        }
        self.wake();
        w
    }
}

struct EngineSource(Arc<Shared>);

impl RenderSource for EngineSource {
    fn can_start(&mut self) -> bool {
        let sh = &self.0;
        if !sh.primed.load(Ordering::Acquire) && sh.ring_out.available() >= sh.prime {
            sh.primed.store(true, Ordering::Release);
        }
        sh.primed.load(Ordering::Acquire)
    }

    fn on_starved(&mut self, lost: usize) {
        let sh = &self.0;
        if sh.stop.load(Ordering::Acquire) || !sh.primed.load(Ordering::Acquire) {
            return;
        }
        // Drop what was lost, but never below one frame of reserve (an empty ring would just underrun next).
        let keep = FRAME;
        let avail = sh.ring_out.available();
        let n = lost.min(avail.saturating_sub(keep));
        if n > 0 {
            let mut sink = vec![0f32; n.min(4800)];
            let mut left = n;
            while left > 0 {
                let k = sink.len().min(left);
                if sh.ring_out.read(&mut sink[..k]) == 0 {
                    break;
                }
                left -= k;
            }
            sh.stats.skipped_samples.fetch_add((n - left) as u64, Ordering::Relaxed);
        }
    }

    fn read(&mut self, out: &mut [f32]) -> usize {
        let sh = &self.0;
        if sh.stop.load(Ordering::Acquire) {
            return 0;
        }
        let fill = sh.ring_out.available() as u64;
        let reads = sh.stats.out_reads.fetch_add(1, Ordering::Relaxed) + 1;
        sh.stats.min_fill.fetch_min(fill, Ordering::Relaxed);
        let got = sh.ring_out.read(out);
        if got < out.len() {
            sh.stats.out_underruns.fetch_add(1, Ordering::Relaxed);
            sh.stats.out_missing.fetch_add((out.len() - got) as u64, Ordering::Relaxed);
            let mut ev = sh.stats.underrun_events.lock().unwrap();
            if ev.len() < 20 {
                ev.push((reads, fill));
            }
        }
        got
    }
}

/// Monitor playback: starts with 40 ms queued; if the headphones' clock lets it grow past 100 ms the oldest audio is
/// dropped (a monitor is for listening, so a rare skip is better than a growing delay).
const MON_START: usize = 40 * 48;
const MON_MAX: usize = 100 * 48;

struct MonitorSource(Arc<Shared>);

impl RenderSource for MonitorSource {
    fn can_start(&mut self) -> bool {
        self.0.ring_mon.as_ref().is_some_and(|r| r.available() >= MON_START)
    }

    fn read(&mut self, out: &mut [f32]) -> usize {
        let Some(ring) = self.0.ring_mon.as_ref() else { return 0 };
        if self.0.stop.load(Ordering::Acquire) {
            return 0;
        }
        let avail = ring.available();
        if avail > MON_MAX {
            let mut left = avail - MON_START;
            let mut sink = [0f32; 1024];
            while left > 0 {
                let k = sink.len().min(left);
                if ring.read(&mut sink[..k]) == 0 {
                    break;
                }
                left -= k;
            }
        }
        ring.read(out)
    }
}

pub struct Engine {
    pub shared: Arc<Shared>,
    process: Option<JoinHandle<()>>,
    source: Option<JoinHandle<()>>,
    renderer: Option<Renderer>,
    monitor: Option<Renderer>,
    capturer: Option<Capturer>,
    pub capture_info: Option<CaptureInfo>,
}

pub struct CaptureSnapshot {
    pub info: CaptureInfo,
    pub cycles: u64,
    pub packets: u64,
    pub frames: u64,
    pub discontinuities: u64,
    pub silent_packets: u64,
    pub stalls: u64,
    pub gap_gt5: u64,
    pub gap_gt10: u64,
    pub gap_gt30: u64,
    pub gap_max_ms: f64,
    pub age_avg_ms: f64,
    pub age_max_ms: f64,
    pub peak: f32,
    pub mmcss: bool,
}

pub struct Snapshot {
    pub fill_ms: f64,
    pub trough_ms: f64,
    pub ppm: f64,
    pub underruns: u64,
    pub missing: u64,
    pub reads: u64,
    pub min_fill_ms: f64,
    pub in_overruns: u64,
    pub out_overruns: u64,
    pub frames: u64,
    pub dropped_frames: u64,
    pub skipped_ms: f64,
    pub avg_frame_us: f64,
    pub max_frame_us: f64,
    pub underrun_events: Vec<(u64, u64)>,
    pub latency_ms_internal: f64,
    pub render: Option<RenderSnapshot>,
    pub capture: Option<CaptureSnapshot>,
    pub monitor: Option<String>,
    pub monitor_error: String,
    pub monitor_starved: u64,
}

pub struct RenderSnapshot {
    pub endpoint: String,
    pub period_frames: u32,
    pub min_period_frames: u32,
    pub buffer_frames: u32,
    pub cycles: u64,
    pub stalls: u64,
    pub starved: u64,
    pub gap_gt5: u64,
    pub gap_gt10: u64,
    pub gap_gt30: u64,
    pub gap_max_ms: f64,
    pub mmcss: bool,
    pub ducking_optout: bool,
}

impl Engine {
    pub fn new(mut cfg: EngineConfig) -> Result<Self, String> {
        let mut capture_info = None;
        if let Some(dev) = cfg.input.clone() {
            // The capture rate is the endpoint's own (16 kHz for Bluetooth HFP, 48 kHz for USB/laptop mics).
            let info = crate::capture::probe(&dev)?;
            cfg.in_rate = info.rate;
            capture_info = Some(info);
        }
        let chunk_in = (cfg.in_rate as usize / 100).max(1);
        let target = (cfg.target_ms / 1000.0 * MODEL_RATE as f64) as usize;
        let stats = Stats::default();
        stats.min_fill.store(u64::MAX, Ordering::Relaxed);
        let shared = Arc::new(Shared {
            chunk_in,
            ring_in: Ring::new(cfg.in_rate as usize),
            ring_out: Ring::new(MODEL_RATE as usize),
            ring_mon: cfg.monitor.is_some().then(|| Ring::new(MODEL_RATE as usize)),
            monitor_error: Mutex::new(String::new()),
            stop: AtomicBool::new(false),
            mode: AtomicU8::new(cfg.mode as u8),
            atten_bits: AtomicU32::new(cfg.atten_db.to_bits()),
            ring_gate: Ring::new(GATE_RATE as usize * 8),
            gate_tap_on: AtomicBool::new(false),
            gate_gain_bits: AtomicU32::new(1.0f32.to_bits()),
            primed: AtomicBool::new(false),
            // The trough is the fill just before the next frame arrives, one frame after priming:
            // to land on `target` the ring must hold target + one frame when rendering starts.
            prime: target + FRAME,
            target_samples: target as f64,
            stats,
            proc_thread: Mutex::new(None),
            tap: Arc::new(Tap::default()),
            click_level_bits: AtomicU32::new(0),
            click_times: Mutex::new(Vec::new()),
            mic_armed: AtomicBool::new(false),
            mic_click_times: Mutex::new(Vec::new()),
            latency_samples: AtomicU64::new(0),
            cfg,
        });
        Ok(Engine { shared, process: None, source: None, renderer: None, monitor: None, capturer: None, capture_info })
    }

    pub fn start(&mut self) -> Result<(), String> {
        let sh = self.shared.clone();
        sh.stop.store(false, Ordering::Release);
        crate::winutil::boost_process_once();
        // Process thread first so ring_in is consumed from the start.
        let sh2 = sh.clone();
        let (tx, rx) = std::sync::mpsc::channel::<Result<(), String>>();
        let handle = thread::Builder::new()
            .name("cmm-process".into())
            .spawn(move || process_loop(sh2, tx))
            .map_err(|e| format!("spawn process thread: {e}"))?;
        rx.recv_timeout(Duration::from_secs(5)).map_err(|_| "process thread did not start".to_string())??;
        self.process = Some(handle);
        let renderer = Renderer::start(
            &sh.cfg.output,
            sh.cfg.period_frames,
            sh.cfg.queue_periods,
            sh.cfg.render_boost,
            sh.cfg.record_intervals,
            sh.cfg.ducking_optout,
            Box::new(EngineSource(sh.clone())),
        )?;
        self.renderer = Some(renderer);
        if let Some(dev) = sh.cfg.monitor.clone() {
            // A monitor problem must never take the call path down: it is only reported.
            let err = if dev.to_lowercase().contains("cable") {
                Some("the monitor cannot be the virtual cable (it would loop back into the microphone)".to_string())
            } else {
                match Renderer::start(&dev, sh.cfg.period_frames, 4, sh.cfg.render_boost, false, false, Box::new(MonitorSource(sh.clone()))) {
                    Ok(r) => {
                        self.monitor = Some(r);
                        None
                    }
                    Err(e) => Some(e),
                }
            };
            if let Some(e) = err {
                *sh.monitor_error.lock().unwrap() = e;
            }
        }
        if let Some(dev) = sh.cfg.input.clone() {
            let sh_sink = sh.clone();
            let rate = self.capture_info.as_ref().map(|i| i.rate as f64).unwrap_or(sh.cfg.in_rate as f64);
            // Click detector (acoustic latency tests). It works on the first difference of the signal: voices and room
            // noise are low-frequency, so their sample-to-sample jumps are small, while the 4 ms broadband click makes
            // a huge one. Noise floor = largest jump in the last 2 s before arming (a rolling window, so neither the
            // capture start-up transient nor background conversation poisons the threshold).
            let mut recent: std::collections::VecDeque<(f64, f32)> = std::collections::VecDeque::new();
            let mut calib = 0f32;
            let mut prev = 0f32;
            let mut last_click = 0f64;
            let capturer = Capturer::start(
                &dev,
                sh.cfg.capture_period_frames,
                sh.cfg.render_boost,
                Box::new(move |mono: &[f32], t_first: f64| {
                    let armed = sh_sink.mic_armed.load(Ordering::Acquire);
                    let thr = if armed { (6.0 * calib).max(0.01) } else { f32::MAX };
                    let (mut dpeak, mut hit, mut p) = (0f32, None, prev);
                    for (i, v) in mono.iter().enumerate() {
                        let d = (v - p).abs();
                        if d > dpeak {
                            dpeak = d;
                        }
                        if hit.is_none() && d > thr {
                            hit = Some(i);
                        }
                        p = *v;
                    }
                    prev = p;
                    if !armed {
                        let now = qpc_seconds();
                        recent.push_back((now, dpeak));
                        while recent.front().is_some_and(|(t, _)| now - *t > 2.0) {
                            recent.pop_front();
                        }
                        calib = recent.iter().fold(0f32, |m, (_, d)| m.max(*d));
                    } else if let Some(idx) = hit {
                        let base = if t_first > 0.0 { t_first } else { qpc_seconds() - mono.len() as f64 / rate };
                        let t = base + idx as f64 / rate;
                        if t - last_click > 0.15 {
                            last_click = t;
                            sh_sink.mic_click_times.lock().unwrap().push(t);
                        }
                    }
                    sh_sink.inject(mono);
                }),
            )?;
            self.capture_info = Some(capturer.info.clone());
            self.capturer = Some(capturer);
        }
        Ok(())
    }

    /// Start the paced test source: one chunk every 10 ms (silence, plus clicks on request).
    pub fn start_test_source(&mut self) {
        let sh = self.shared.clone();
        self.source = Some(
            thread::Builder::new()
                .name("cmm-testsrc".into())
                .spawn(move || test_source_loop(sh))
                .expect("spawn test source"),
        );
    }

    pub fn fire_click(&self, level: f32) {
        self.shared.click_level_bits.store(level.to_bits(), Ordering::Release);
    }

    pub fn render_intervals(&self) -> Vec<u32> {
        self.renderer.as_ref().map(|r| r.stats.intervals.lock().unwrap().clone()).unwrap_or_default()
    }

    pub fn render_event_times(&self) -> Vec<f64> {
        self.renderer.as_ref().map(|r| r.stats.event_times.lock().unwrap().clone()).unwrap_or_default()
    }

    /// Switch the enhancer mode at runtime (cross-faded, no timing change). Not possible if the engine was started `Off`.
    pub fn set_mode(&self, m: Mode) -> Result<(), String> {
        if self.shared.cfg.mode == Mode::Off && m != Mode::Off {
            return Err("engine started in 'off' mode: no enhancer is loaded (create it with mode='bypass', 'rnnoise' or 'dfn3')".into());
        }
        self.shared.mode.store(m as u8, Ordering::Relaxed);
        Ok(())
    }

    pub fn set_atten(&self, db: f32) {
        self.shared.atten_bits.store(db.clamp(0.0, 100.0).to_bits(), Ordering::Relaxed);
    }

    pub fn atten(&self) -> f32 {
        f32::from_bits(self.shared.atten_bits.load(Ordering::Relaxed))
    }

    pub fn gate_tap(&self, on: bool) {
        self.shared.gate_tap_on.store(on, Ordering::Release);
    }

    /// Drains the analysis ring (consumer side: one thread only).
    pub fn read_gate_audio(&self) -> Vec<f32> {
        let n = self.shared.ring_gate.available();
        let mut out = vec![0f32; n];
        let got = self.shared.ring_gate.read(&mut out);
        out.truncate(got);
        out
    }

    pub fn set_gate_gain(&self, gain: f32) {
        let g = if gain.is_finite() { gain.clamp(0.0, 1.0) } else { 1.0 };
        self.shared.gate_gain_bits.store(g.to_bits(), Ordering::Relaxed);
    }

    pub fn gate_gain(&self) -> f32 {
        f32::from_bits(self.shared.gate_gain_bits.load(Ordering::Relaxed))
    }

    pub fn mode(&self) -> Mode {
        Mode::from_u8(self.shared.mode.load(Ordering::Relaxed))
    }

    /// Start recording raw/processed audio to WAV files in `dir` (explicit opt-in; returns the two paths).
    pub fn tap_start(&self, dir: &str, max_seconds: f64) -> Result<(String, String), String> {
        self.shared.tap.start(dir, max_seconds)
    }

    pub fn tap_stop(&self) {
        self.shared.tap.stop();
    }

    pub fn arm_mic_clicks(&self) {
        self.shared.mic_armed.store(true, Ordering::Release);
    }

    pub fn mic_click_times(&self) -> Vec<f64> {
        self.shared.mic_click_times.lock().unwrap().clone()
    }

    pub fn click_times(&self) -> Vec<f64> {
        self.shared.click_times.lock().unwrap().clone()
    }

    pub fn stop(&mut self) {
        self.shared.stop.store(true, Ordering::Release);
        self.shared.wake();
        if let Some(c) = self.capturer.as_mut() {
            c.stop();
        }
        if let Some(r) = self.renderer.as_mut() {
            r.stop();
        }
        if let Some(m) = self.monitor.as_mut() {
            m.stop();
        }
        for h in [self.source.take(), self.process.take()].into_iter().flatten() {
            let _ = h.join();
        }
        self.renderer = None;
        self.monitor = None;
    }

    pub fn snapshot(&self) -> Snapshot {
        let sh = &self.shared;
        let s = &sh.stats;
        let frames = s.frames.load(Ordering::Relaxed).max(1);
        let min_fill = s.min_fill.load(Ordering::Relaxed);
        let render = self.renderer.as_ref().map(|r| RenderSnapshot {
            endpoint: r.info.endpoint.clone(),
            period_frames: r.info.period_frames,
            min_period_frames: r.info.min_period_frames,
            buffer_frames: r.info.buffer_frames,
            cycles: r.stats.cycles.load(Ordering::Relaxed),
            stalls: r.stats.stalls.load(Ordering::Relaxed),
            starved: r.stats.starved.load(Ordering::Relaxed),
            gap_gt5: r.stats.gap_gt5.load(Ordering::Relaxed),
            gap_gt10: r.stats.gap_gt10.load(Ordering::Relaxed),
            gap_gt30: r.stats.gap_gt30.load(Ordering::Relaxed),
            gap_max_ms: r.stats.gap_max_us.load(Ordering::Relaxed) as f64 / 1000.0,
            mmcss: r.stats.mmcss.load(Ordering::Relaxed),
            ducking_optout: r.stats.ducking_optout.load(Ordering::Relaxed),
        });
        let capture = self.capturer.as_ref().map(|c| {
            let st = &c.stats;
            let n = st.age_n.load(Ordering::Relaxed).max(1);
            CaptureSnapshot {
                info: c.info.clone(),
                cycles: st.cycles.load(Ordering::Relaxed),
                packets: st.packets.load(Ordering::Relaxed),
                frames: st.frames.load(Ordering::Relaxed),
                discontinuities: st.discontinuities.load(Ordering::Relaxed),
                silent_packets: st.silent_packets.load(Ordering::Relaxed),
                stalls: st.stalls.load(Ordering::Relaxed),
                gap_gt5: st.gap_gt5.load(Ordering::Relaxed),
                gap_gt10: st.gap_gt10.load(Ordering::Relaxed),
                gap_gt30: st.gap_gt30.load(Ordering::Relaxed),
                gap_max_ms: st.gap_max_us.load(Ordering::Relaxed) as f64 / 1000.0,
                age_avg_ms: st.age_sum_us.load(Ordering::Relaxed) as f64 / n as f64 / 1000.0,
                age_max_ms: st.age_max_us.load(Ordering::Relaxed) as f64 / 1000.0,
                peak: f32::from_bits(st.peak_bits.load(Ordering::Relaxed)),
                mmcss: st.mmcss.load(Ordering::Relaxed),
            }
        });
        Snapshot {
            fill_ms: sh.ring_out.available() as f64 / 48.0,
            trough_ms: f64::from_bits(s.trough_bits.load(Ordering::Relaxed)) / 48.0,
            ppm: f64::from_bits(s.ppm_bits.load(Ordering::Relaxed)),
            underruns: s.out_underruns.load(Ordering::Relaxed),
            missing: s.out_missing.load(Ordering::Relaxed),
            reads: s.out_reads.load(Ordering::Relaxed),
            min_fill_ms: if min_fill == u64::MAX { f64::NAN } else { min_fill as f64 / 48.0 },
            in_overruns: s.in_overruns.load(Ordering::Relaxed),
            out_overruns: s.out_overruns.load(Ordering::Relaxed),
            frames: s.frames.load(Ordering::Relaxed),
            dropped_frames: s.dropped_frames.load(Ordering::Relaxed),
            skipped_ms: s.skipped_samples.load(Ordering::Relaxed) as f64 / 48.0,
            avg_frame_us: s.frame_ns_sum.load(Ordering::Relaxed) as f64 / frames as f64 / 1000.0,
            max_frame_us: s.frame_ns_max.load(Ordering::Relaxed) as f64 / 1000.0,
            underrun_events: s.underrun_events.lock().unwrap().clone(),
            latency_ms_internal: sh.latency_samples.load(Ordering::Relaxed) as f64 / 48.0,
            render,
            capture,
            monitor: self.monitor.as_ref().map(|m| m.info.endpoint.clone()),
            monitor_error: sh.monitor_error.lock().unwrap().clone(),
            monitor_starved: self.monitor.as_ref().map_or(0, |m| m.stats.starved.load(Ordering::Relaxed)),
        }
    }
}

impl Drop for Engine {
    fn drop(&mut self) {
        self.stop();
    }
}

fn process_loop(sh: Arc<Shared>, ready: std::sync::mpsc::Sender<Result<(), String>>) {
    if sh.cfg.worker_boost {
        prepare_audio_thread();
    }
    let mut rs = match StreamResampler::new(sh.cfg.in_rate, sh.chunk_in) {
        Ok(r) => r,
        Err(e) => {
            let _ = ready.send(Err(e));
            return;
        }
    };
    rs.prime();
    // The bank (DFN3 + RNNoise) is built here, outside the real-time loop; `Off` keeps a true passthrough.
    let mut bank: Option<EnhancerBank> =
        if sh.cfg.mode == Mode::Off { None } else { Some(EnhancerBank::new(sh.cfg.mode)) };
    let enh_delay = bank.as_ref().map_or(0, |b| b.latency_samples());
    sh.latency_samples.store((rs.latency_samples() + enh_delay) as u64, Ordering::Relaxed);
    *sh.proc_thread.lock().unwrap() = Some(thread::current());
    let _ = ready.send(Ok(()));

    let mut drift = DriftController::new(sh.target_samples);
    let mut chunk = vec![0f32; sh.chunk_in];
    let mut raw_copy = [0f32; FRAME];
    let mut frames: Vec<f32> = Vec::with_capacity(8 * FRAME);
    let mut decim = Decim3::new();
    let mut gate = GateSmoother::new();
    let mut gate_buf: Vec<f32> = Vec::with_capacity(FRAME / 3);
    while !sh.stop.load(Ordering::Acquire) {
        thread::park_timeout(Duration::from_millis(50));
        while sh.ring_in.available() >= sh.chunk_in {
            sh.ring_in.read(&mut chunk);
            frames.clear();
            if rs.push(&chunk, drift.factor, |f| frames.extend_from_slice(f)).is_err() {
                continue;
            }
            if frames.is_empty() {
                continue;
            }
            let trough = sh.ring_out.available(); // lowest point of the fill sawtooth
            // High-water mark: after a producer stall the backlog arrives as a burst, and the drift controller
            // (limited to ~1 ms/s) would keep that backlog as latency for minutes. Bounded latency beats a
            // one-off glitch in a call: drop incoming frames until the fill is back under the mark.
            if sh.primed.load(Ordering::Acquire) && trough as f64 > sh.target_samples + HIGH_WATER_SAMPLES {
                sh.stats.dropped_frames.fetch_add((frames.len() / FRAME) as u64, Ordering::Relaxed);
                continue;
            }
            for f in frames.chunks_exact_mut(FRAME) {
                let tapping = sh.tap.on.load(Ordering::Relaxed);
                if tapping {
                    raw_copy.copy_from_slice(f);
                }
                let t0 = Instant::now();
                if let Some(b) = bank.as_mut() {
                    let m = Mode::from_u8(sh.mode.load(Ordering::Relaxed));
                    if m != Mode::Off {
                        b.set_mode(m);
                        b.set_dfn_limit(f32::from_bits(sh.atten_bits.load(Ordering::Relaxed)));
                    }
                    b.process(f);
                }
                if sh.gate_tap_on.load(Ordering::Relaxed) {
                    // Analysis copy first, gain afterwards: the embedder must never hear its own gate.
                    gate_buf.clear();
                    decim.process(f, &mut gate_buf);
                    sh.ring_gate.write(&gate_buf); // best effort: a full ring only means Python is not reading
                }
                gate.apply(f32::from_bits(sh.gate_gain_bits.load(Ordering::Relaxed)), f);
                if tapping {
                    sh.tap.push(&raw_copy, f);
                }
                let ns = t0.elapsed().as_nanos() as u64;
                sh.stats.frame_ns_sum.fetch_add(ns, Ordering::Relaxed);
                sh.stats.frame_ns_max.fetch_max(ns, Ordering::Relaxed);
                sh.stats.frames.fetch_add(1, Ordering::Relaxed);
                let w = sh.ring_out.write(f);
                if w < f.len() {
                    sh.stats.out_overruns.fetch_add((f.len() - w) as u64, Ordering::Relaxed);
                }
                if let Some(m) = sh.ring_mon.as_ref() {
                    m.write(f); // best effort: a full monitor ring only means the monitor is not consuming
                }
            }
            if sh.primed.load(Ordering::Acquire) {
                drift.update(trough as f64);
                sh.stats.ppm_bits.store(drift.ppm().to_bits(), Ordering::Relaxed);
                sh.stats.trough_bits.store(drift.smoothed_fill().to_bits(), Ordering::Relaxed);
            }
        }
    }
}

fn test_source_loop(sh: Arc<Shared>) {
    // The real source is a WASAPI capture thread, which runs under MMCSS; the test source must too, otherwise
    // its own scheduling jitter shows up as fake underruns.
    if sh.cfg.render_boost {
        prepare_audio_thread();
    }
    let rate = sh.cfg.in_rate as f64;
    let n = sh.chunk_in;
    let burst_len = (0.004 * rate) as usize;
    // Deterministic noise burst (xorshift) shaped by a Hann window.
    let mut seed = 0x1234_5678u32;
    let burst: Vec<f32> = (0..burst_len)
        .map(|i| {
            seed ^= seed << 13;
            seed ^= seed >> 17;
            seed ^= seed << 5;
            let r = (seed as f32 / u32::MAX as f32) * 2.0 - 1.0;
            let w = 0.5 - 0.5 * (2.0 * std::f32::consts::PI * i as f32 / (burst_len.max(2) - 1) as f32).cos();
            r * w
        })
        .collect();
    let mut chunk = vec![0f32; n];
    let period = Duration::from_secs_f64(n as f64 / rate);
    let mut next = Instant::now();
    let mut pos: Option<usize> = None;
    let mut level = 0.0f32;
    while !sh.stop.load(Ordering::Acquire) {
        chunk.iter_mut().for_each(|v| *v = 0.0);
        if pos.is_none() {
            let bits = sh.click_level_bits.swap(0, Ordering::AcqRel);
            if bits != 0 {
                level = f32::from_bits(bits);
                pos = Some(0);
                sh.click_times.lock().unwrap().push(qpc_seconds());
            }
        }
        if let Some(p) = pos {
            let k = (burst_len - p).min(n);
            for i in 0..k {
                chunk[i] = burst[p + i] * level;
            }
            pos = if p + k >= burst_len { None } else { Some(p + k) };
        }
        sh.inject(&chunk);
        next += period;
        let now = Instant::now();
        if next > now {
            thread::sleep(next - now);
        }
    }
}
