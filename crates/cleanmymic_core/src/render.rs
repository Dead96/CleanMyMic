//! Low-latency WASAPI shared-mode render (IAudioClient3), event driven, in its own thread.
//!
//! All COM objects are created, used and dropped inside the render thread. The device buffer is topped up
//! to a fixed level (`queue_periods` periods) on every event: writing a fixed amount per event would
//! under-feed the device whenever an event is late or skipped (measured with the Python prototype).

use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::thread::JoinHandle;
use std::time::Instant;

#[derive(Default)]
pub struct RenderStats {
    pub cycles: AtomicU64,
    pub stalls: AtomicU64,  // 100 ms without a render event after start
    pub starved: AtomicU64, // events that found the device buffer empty after start (audible dropouts)
    pub gap_gt5: AtomicU64,
    pub gap_gt10: AtomicU64,
    pub gap_gt30: AtomicU64,
    pub gap_max_us: AtomicU64,
    pub mmcss: AtomicBool,
    /// The session opted out of Windows' communications ducking (so a call app opening a communications stream does not
    /// attenuate our output by 80%).
    pub ducking_optout: AtomicBool,
    /// Diagnostics: record every interval between render events (microseconds) when `record` is set.
    pub record: AtomicBool,
    pub intervals: Mutex<Vec<u32>>,
    /// QPC time (seconds) of each recorded event, parallel to `intervals`.
    pub event_times: Mutex<Vec<f64>>,
}

#[derive(Clone, Debug, Default)]
pub struct RenderInfo {
    pub endpoint: String,
    pub rate: u32,
    pub channels: u16,
    pub period_frames: u32,
    pub min_period_frames: u32,
    pub buffer_frames: u32,
}

pub trait RenderSource: Send {
    /// True once enough audio is queued to start rendering (priming).
    fn can_start(&mut self) -> bool;
    /// Fill `out` (mono) with up to `out.len()` samples; return how many were provided.
    fn read(&mut self, out: &mut [f32]) -> usize;
    /// The device ran dry and played silence for about `lost_frames` frames (48 kHz): the source should drop that much
    /// audio to stay aligned with real time instead of keeping it as added latency.
    fn on_starved(&mut self, _lost_frames: usize) {}
}

pub struct Renderer {
    stop: Arc<AtomicBool>,
    join: Option<JoinHandle<()>>,
    pub stats: Arc<RenderStats>,
    pub info: RenderInfo,
}

impl Renderer {
    pub fn start(
        device: &str,
        period_frames: u32,
        queue_periods: u32,
        boost: bool,
        record_intervals: bool,
        duck_optout: bool,
        source: Box<dyn RenderSource>,
    ) -> Result<Renderer, String> {
        let stop = Arc::new(AtomicBool::new(false));
        let stats = Arc::new(RenderStats::default());
        stats.record.store(record_intervals, Ordering::Relaxed);
        let (tx, rx) = mpsc::channel::<Result<RenderInfo, String>>();
        let (stop2, stats2, dev) = (stop.clone(), stats.clone(), device.to_string());
        let join = std::thread::Builder::new()
            .name("cmm-render".into())
            .spawn(move || {
                #[cfg(windows)]
                imp::run(&dev, period_frames, queue_periods, boost, duck_optout, source, stop2, stats2, tx);
                #[cfg(not(windows))]
                {
                    let _ = (dev, period_frames, queue_periods, boost, duck_optout, source, stop2, stats2);
                    let _ = tx.send(Err("WASAPI is only available on Windows".into()));
                }
            })
            .map_err(|e| format!("spawn render thread: {e}"))?;
        match rx.recv_timeout(std::time::Duration::from_secs(5)) {
            Ok(Ok(info)) => Ok(Renderer { stop, join: Some(join), stats, info }),
            Ok(Err(e)) => {
                let _ = join.join();
                Err(e)
            }
            Err(_) => {
                stop.store(true, Ordering::Release);
                Err("render thread did not report ready within 5 s".into())
            }
        }
    }

    pub fn stop(&mut self) {
        self.stop.store(true, Ordering::Release);
        if let Some(j) = self.join.take() {
            let _ = j.join();
        }
    }
}

impl Drop for Renderer {
    fn drop(&mut self) {
        self.stop();
    }
}

fn note_gap(stats: &RenderStats, gap_us: u64) {
    stats.gap_max_us.fetch_max(gap_us, Ordering::Relaxed);
    if gap_us > 5_000 {
        stats.gap_gt5.fetch_add(1, Ordering::Relaxed);
    }
    if gap_us > 10_000 {
        stats.gap_gt10.fetch_add(1, Ordering::Relaxed);
    }
    if gap_us > 30_000 {
        stats.gap_gt30.fetch_add(1, Ordering::Relaxed);
    }
}

#[cfg(windows)]
mod imp {
    use super::*;
    use windows::core::PCWSTR;
    use windows::Win32::Devices::FunctionDiscovery::PKEY_Device_FriendlyName;
    use windows::Win32::Foundation::{CloseHandle, HANDLE, WAIT_OBJECT_0};
    use windows::Win32::Media::Audio::{
        eRender, IAudioClient3, IAudioRenderClient, IAudioSessionControl, IAudioSessionControl2, IMMDevice, IMMDeviceEnumerator, MMDeviceEnumerator,
        AUDCLNT_BUFFERFLAGS_SILENT, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, DEVICE_STATE_ACTIVE,
    };
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CoUninitialize, CLSCTX_ALL, COINIT_MULTITHREADED, STGM_READ,
    };
    use windows::Win32::System::Threading::{CreateEventW, WaitForSingleObject};

    unsafe fn friendly_name(dev: &IMMDevice) -> Option<String> {
        let store = dev.OpenPropertyStore(STGM_READ).ok()?;
        let pv = store.GetValue(&PKEY_Device_FriendlyName).ok()?;
        Some(pv.to_string())
    }

    /// Opt this render session out of the default "reduce other sounds by 80%" communications ducking.
    unsafe fn set_ducking_optout(client: &IAudioClient3) -> bool {
        use windows::core::Interface;
        let Ok(ctl) = client.GetService::<IAudioSessionControl>() else { return false };
        let Ok(ctl2) = ctl.cast::<IAudioSessionControl2>() else { return false };
        ctl2.SetDuckingPreference(true).is_ok()
    }

    struct Opened {
        client: IAudioClient3,
        render: IAudioRenderClient,
        event: HANDLE,
        info: RenderInfo,
    }

    unsafe fn open(device: &str, period_frames: u32) -> Result<Opened, String> {
        let enumerator: IMMDeviceEnumerator =
            CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL).map_err(|e| format!("enumerator: {e}"))?;
        let coll = enumerator
            .EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE)
            .map_err(|e| format!("enum endpoints: {e}"))?;
        let needle = device.to_lowercase();
        let mut last_err = format!("no active render endpoint matches {device:?}");
        for i in 0..coll.GetCount().map_err(|e| e.to_string())? {
            let dev = coll.Item(i).map_err(|e| e.to_string())?;
            let name = friendly_name(&dev).unwrap_or_default();
            if !name.to_lowercase().contains(&needle) {
                continue;
            }
            let client: IAudioClient3 = match dev.Activate(CLSCTX_ALL, None) {
                Ok(c) => c,
                Err(e) => {
                    last_err = format!("{name}: activate IAudioClient3: {e}");
                    continue;
                }
            };
            let fmt = client.GetMixFormat().map_err(|e| format!("{name}: GetMixFormat: {e}"))?;
            let (rate, channels, bits) = ((*fmt).nSamplesPerSec, (*fmt).nChannels, (*fmt).wBitsPerSample);
            if rate != 48_000 || bits != 32 {
                last_err = format!("{name}: mix format {rate} Hz / {bits} bit (need 48000 Hz float32)");
                windows::Win32::System::Com::CoTaskMemFree(Some(fmt as *const _));
                continue;
            }
            let (mut def, mut fund, mut min, mut max) = (0u32, 0u32, 0u32, 0u32);
            client
                .GetSharedModeEnginePeriod(fmt, &mut def, &mut fund, &mut min, &mut max)
                .map_err(|e| format!("{name}: GetSharedModeEnginePeriod: {e}"))?;
            let mut period = period_frames.clamp(min, max);
            if fund > 1 {
                period -= period % fund;
            }
            let event = CreateEventW(None, false, false, PCWSTR::null()).map_err(|e| format!("event: {e}"))?;
            client
                .InitializeSharedAudioStream(AUDCLNT_STREAMFLAGS_EVENTCALLBACK, period, fmt, None)
                .map_err(|e| format!("{name}: InitializeSharedAudioStream({period}): {e}"))?;
            client.SetEventHandle(event).map_err(|e| format!("SetEventHandle: {e}"))?;
            let buffer_frames = client.GetBufferSize().map_err(|e| format!("GetBufferSize: {e}"))?;
            let render: IAudioRenderClient =
                client.GetService().map_err(|e| format!("{name}: IAudioRenderClient: {e}"))?;
            windows::Win32::System::Com::CoTaskMemFree(Some(fmt as *const _));
            return Ok(Opened {
                client,
                render,
                event,
                info: RenderInfo {
                    endpoint: name,
                    rate,
                    channels,
                    period_frames: period,
                    min_period_frames: min,
                    buffer_frames,
                },
            });
        }
        Err(last_err)
    }

    #[allow(clippy::too_many_arguments)]
    pub fn run(
        device: &str,
        period_frames: u32,
        queue_periods: u32,
        boost: bool,
        duck_optout: bool,
        mut source: Box<dyn RenderSource>,
        stop: Arc<AtomicBool>,
        stats: Arc<RenderStats>,
        tx: mpsc::Sender<Result<RenderInfo, String>>,
    ) {
        unsafe {
            let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
            let opened = match open(device, period_frames) {
                Ok(o) => o,
                Err(e) => {
                    let _ = tx.send(Err(e));
                    CoUninitialize();
                    return;
                }
            };
            let Opened { client, render, event, info } = opened;
            if duck_optout {
                stats.ducking_optout.store(set_ducking_optout(&client), Ordering::Relaxed);
            }
            if boost {
                let (mmcss, _prio) = crate::winutil::prepare_audio_thread();
                stats.mmcss.store(mmcss, Ordering::Relaxed);
            }
            let _ = tx.send(Ok(info.clone()));

            let chans = info.channels as usize;
            let buf_frames = info.buffer_frames as usize;
            let fill_target = (queue_periods * info.period_frames).min(info.buffer_frames) as usize;
            let mut mono = vec![0f32; buf_frames];

            // Pre-fill only `fill_target` frames of silence: whatever sits in the device buffer is latency.
            if let Ok(_p) = render.GetBuffer(fill_target as u32) {
                let _ = render.ReleaseBuffer(fill_target as u32, AUDCLNT_BUFFERFLAGS_SILENT.0 as u32);
            }
            let _ = client.Start();
            let mut started = false;
            let mut last = Instant::now();
            while !stop.load(Ordering::Acquire) {
                if WaitForSingleObject(event, 100) != WAIT_OBJECT_0 {
                    if started {
                        stats.stalls.fetch_add(1, Ordering::Relaxed);
                    }
                    continue;
                }
                stats.cycles.fetch_add(1, Ordering::Relaxed);
                let now = Instant::now();
                let since_last = now.duration_since(last).as_micros() as u64;
                if started {
                    note_gap(&stats, since_last);
                }
                if stats.record.load(Ordering::Relaxed) && stats.cycles.load(Ordering::Relaxed) > 1 {
                    let mut v = stats.intervals.lock().unwrap();
                    if v.len() < 400_000 {
                        v.push(since_last as u32);
                        stats.event_times.lock().unwrap().push(crate::winutil::qpc_seconds());
                    }
                }
                last = now;
                let padding = client.GetCurrentPadding().unwrap_or(0) as usize;
                if started && padding == 0 {
                    stats.starved.fetch_add(1, Ordering::Relaxed);
                    // The queue held `fill_target` frames at the last event; whatever real time passed beyond that was
                    // played as silence.
                    let played = (since_last as f64 * 1e-6 * info.rate as f64) as usize;
                    if played > fill_target {
                        source.on_starved(played - fill_target);
                    }
                }
                let n = buf_frames.saturating_sub(padding).min(fill_target.saturating_sub(padding));
                if n == 0 {
                    continue;
                }
                let Ok(p) = render.GetBuffer(n as u32) else { continue };
                if !started && source.can_start() {
                    started = true;
                }
                if started {
                    let got = source.read(&mut mono[..n]);
                    let out = std::slice::from_raw_parts_mut(p as *mut f32, n * chans);
                    for i in 0..n {
                        let v = if i < got { mono[i] } else { 0.0 };
                        for c in 0..chans {
                            out[i * chans + c] = v;
                        }
                    }
                    let _ = render.ReleaseBuffer(n as u32, 0);
                } else {
                    let _ = render.ReleaseBuffer(n as u32, AUDCLNT_BUFFERFLAGS_SILENT.0 as u32);
                }
            }
            let _ = client.Stop();
            let _ = CloseHandle(event);
            drop(render);
            drop(client);
            CoUninitialize();
        }
    }
}
