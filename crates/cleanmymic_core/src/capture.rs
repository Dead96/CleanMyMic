//! WASAPI shared-mode capture, event driven, in its own MMCSS thread.
//!
//! The endpoint is opened with IAudioClient3 low-latency shared mode when the driver allows it; if that fails (Bluetooth
//! hands-free endpoints, some USB devices) it falls back to the default engine period and says so in `CaptureInfo::note`.
//! Samples are delivered as mono f32 (channels averaged) at the endpoint's own sample rate (16 kHz for HFP, 48 kHz for
//! USB/laptop mics): resampling happens downstream.

use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering};
use std::sync::{mpsc, Arc};
use std::thread::JoinHandle;
use std::time::Instant;

#[derive(Clone, Debug, Default)]
pub struct CaptureInfo {
    pub endpoint: String,
    pub rate: u32,
    pub channels: u16,
    pub bits: u16,
    pub default_period_frames: u32,
    pub min_period_frames: u32,
    pub period_frames: u32,
    pub buffer_frames: u32,
    pub low_latency: bool,
    pub note: String,
}

#[derive(Default)]
pub struct CaptureStats {
    pub cycles: AtomicU64,
    pub packets: AtomicU64,
    pub frames: AtomicU64,
    pub discontinuities: AtomicU64,
    pub silent_packets: AtomicU64,
    pub stalls: AtomicU64, // 100 ms without a capture event
    pub gap_gt5: AtomicU64,
    pub gap_gt10: AtomicU64,
    pub gap_gt30: AtomicU64,
    pub gap_max_us: AtomicU64,
    pub age_sum_us: AtomicU64, // age of the newest sample of each packet when we received it
    pub age_max_us: AtomicU64,
    pub age_n: AtomicU64,
    pub peak_bits: AtomicU32,
    pub mmcss: AtomicBool,
}

#[derive(Clone, Debug, Default)]
pub struct DeviceEntry {
    pub name: String,
    pub rate: u32,
    pub channels: u16,
    pub bits: u16,
    pub default_period_frames: u32,
    pub min_period_frames: u32,
    pub error: String,
}

/// Receives mono samples and the QPC time (seconds, perf_counter-compatible) of the first one; 0.0 if unknown.
pub type Sink = Box<dyn FnMut(&[f32], f64) + Send>;

pub struct Capturer {
    stop: Arc<AtomicBool>,
    join: Option<JoinHandle<()>>,
    pub stats: Arc<CaptureStats>,
    pub info: CaptureInfo,
}

impl Capturer {
    pub fn start(device: &str, period_frames: u32, boost: bool, sink: Sink) -> Result<Capturer, String> {
        let stop = Arc::new(AtomicBool::new(false));
        let stats = Arc::new(CaptureStats::default());
        let (tx, rx) = mpsc::channel::<Result<CaptureInfo, String>>();
        let (stop2, stats2, dev) = (stop.clone(), stats.clone(), device.to_string());
        let join = std::thread::Builder::new()
            .name("cmm-capture".into())
            .spawn(move || {
                #[cfg(windows)]
                imp::run(&dev, period_frames, boost, sink, stop2, stats2, tx);
                #[cfg(not(windows))]
                {
                    let _ = (dev, period_frames, boost, sink, stop2, stats2);
                    let _ = tx.send(Err("WASAPI is only available on Windows".into()));
                }
            })
            .map_err(|e| format!("spawn capture thread: {e}"))?;
        match rx.recv_timeout(std::time::Duration::from_secs(5)) {
            Ok(Ok(info)) => Ok(Capturer { stop, join: Some(join), stats, info }),
            Ok(Err(e)) => {
                let _ = join.join();
                Err(e)
            }
            Err(_) => {
                stop.store(true, Ordering::Release);
                Err("capture thread did not report ready within 5 s".into())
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

impl Drop for Capturer {
    fn drop(&mut self) {
        self.stop();
    }
}

/// Open the endpoint (and close it again) to learn its format and periods.
pub fn probe(device: &str) -> Result<CaptureInfo, String> {
    #[cfg(windows)]
    {
        imp::probe(device)
    }
    #[cfg(not(windows))]
    {
        let _ = device;
        Err("WASAPI is only available on Windows".into())
    }
}

/// Active endpoints (capture or render) with their mix format and engine periods.
pub fn list_devices(capture: bool) -> Vec<DeviceEntry> {
    #[cfg(windows)]
    {
        imp::list_devices(capture)
    }
    #[cfg(not(windows))]
    {
        let _ = capture;
        Vec::new()
    }
}

/// Number of other processes with an *active* capture session on the endpoint whose name contains `device` (for example
/// "CABLE Output": the apps that use the virtual cable as their microphone). Opening a session ourselves is not needed:
/// the audio session manager of the endpoint lists the sessions of whoever has it open.
pub fn active_capture_sessions(device: &str) -> Result<u32, String> {
    #[cfg(windows)]
    {
        imp::active_capture_sessions(device)
    }
    #[cfg(not(windows))]
    {
        let _ = device;
        Err("WASAPI is only available on Windows".into())
    }
}

fn note_gap(stats: &CaptureStats, gap_us: u64) {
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
    use windows::core::{Interface, PCWSTR};
    use windows::Win32::Devices::FunctionDiscovery::PKEY_Device_FriendlyName;
    use windows::Win32::Foundation::{CloseHandle, HANDLE, WAIT_OBJECT_0};
    use windows::Win32::Media::Audio::{
        eCapture, eRender, AudioSessionStateActive, EDataFlow, IAudioCaptureClient, IAudioClient3, IAudioSessionControl2,
        IAudioSessionManager2, IMMDevice, IMMDeviceEnumerator, MMDeviceEnumerator, AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY, AUDCLNT_BUFFERFLAGS_SILENT,
        AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR, AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_EVENTCALLBACK,
        DEVICE_STATE_ACTIVE,
    };
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CoTaskMemFree, CoUninitialize, CLSCTX_ALL, COINIT_MULTITHREADED, STGM_READ,
    };
    use windows::Win32::System::Threading::{CreateEventW, WaitForSingleObject};

    unsafe fn friendly_name(dev: &IMMDevice) -> String {
        (|| {
            let store = dev.OpenPropertyStore(STGM_READ).ok()?;
            let pv = store.GetValue(&PKEY_Device_FriendlyName).ok()?;
            Some(pv.to_string())
        })()
        .unwrap_or_default()
    }

    unsafe fn endpoints(flow: EDataFlow) -> Result<Vec<(String, IMMDevice)>, String> {
        let enumerator: IMMDeviceEnumerator =
            CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL).map_err(|e| format!("enumerator: {e}"))?;
        let coll = enumerator
            .EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE)
            .map_err(|e| format!("enum endpoints: {e}"))?;
        let mut out = Vec::new();
        for i in 0..coll.GetCount().map_err(|e| e.to_string())? {
            if let Ok(dev) = coll.Item(i) {
                out.push((friendly_name(&dev), dev));
            }
        }
        Ok(out)
    }

    unsafe fn count_active_sessions(device: &str) -> Result<u32, String> {
        let needle = device.to_lowercase();
        let own_pid = std::process::id();
        for (name, dev) in endpoints(eCapture)? {
            if !name.to_lowercase().contains(&needle) {
                continue;
            }
            let mgr: IAudioSessionManager2 =
                dev.Activate(CLSCTX_ALL, None).map_err(|e| format!("activate session manager: {e}"))?;
            let sessions = mgr.GetSessionEnumerator().map_err(|e| format!("GetSessionEnumerator: {e}"))?;
            let mut active = 0;
            for i in 0..sessions.GetCount().map_err(|e| e.to_string())? {
                let Ok(ctl) = sessions.GetSession(i) else { continue };
                if ctl.GetState().map_err(|e| e.to_string())? != AudioSessionStateActive {
                    continue;
                }
                let pid = ctl.cast::<IAudioSessionControl2>().ok().and_then(|c| c.GetProcessId().ok()).unwrap_or(0);
                if pid != own_pid {
                    active += 1;
                }
            }
            return Ok(active);
        }
        Err(format!("no active capture endpoint matches {device:?}"))
    }

    pub fn active_capture_sessions(device: &str) -> Result<u32, String> {
        unsafe {
            let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
            let r = count_active_sessions(device); // every COM object is dropped inside, before CoUninitialize
            CoUninitialize();
            r
        }
    }

    pub fn list_devices(capture: bool) -> Vec<DeviceEntry> {
        unsafe {
            let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
            let flow = if capture { eCapture } else { eRender };
            let mut out = Vec::new();
            if let Ok(list) = endpoints(flow) {
                for (name, dev) in list {
                    let mut e = DeviceEntry { name, ..Default::default() };
                    match describe(&dev) {
                        Ok((rate, ch, bits, def, min)) => {
                            e.rate = rate;
                            e.channels = ch;
                            e.bits = bits;
                            e.default_period_frames = def;
                            e.min_period_frames = min;
                        }
                        Err(err) => e.error = err,
                    }
                    out.push(e);
                }
            }
            CoUninitialize();
            out
        }
    }

    unsafe fn describe(dev: &IMMDevice) -> Result<(u32, u16, u16, u32, u32), String> {
        let client: IAudioClient3 = dev.Activate(CLSCTX_ALL, None).map_err(|e| format!("activate IAudioClient3: {e}"))?;
        let fmt = client.GetMixFormat().map_err(|e| format!("GetMixFormat: {e}"))?;
        let (rate, ch, bits) = ((*fmt).nSamplesPerSec, (*fmt).nChannels, (*fmt).wBitsPerSample);
        let (mut def, mut fund, mut min, mut max) = (0u32, 0u32, 0u32, 0u32);
        let r = client.GetSharedModeEnginePeriod(fmt, &mut def, &mut fund, &mut min, &mut max);
        CoTaskMemFree(Some(fmt as *const _));
        r.map_err(|e| format!("GetSharedModeEnginePeriod: {e}"))?;
        Ok((rate, ch, bits, def, min))
    }

    struct Opened {
        client: IAudioClient3,
        capture: IAudioCaptureClient,
        event: HANDLE,
        info: CaptureInfo,
    }

    unsafe fn open(device: &str, period_frames: u32) -> Result<Opened, String> {
        let needle = device.to_lowercase();
        let mut last_err = format!("no active capture endpoint matches {device:?}");
        for (name, dev) in endpoints(eCapture)? {
            if !name.to_lowercase().contains(&needle) {
                continue;
            }
            match open_one(&name, &dev, period_frames) {
                Ok(o) => return Ok(o),
                Err(e) => last_err = format!("{name}: {e}"),
            }
        }
        Err(last_err)
    }

    unsafe fn open_one(name: &str, dev: &IMMDevice, period_frames: u32) -> Result<Opened, String> {
        let client: IAudioClient3 = dev.Activate(CLSCTX_ALL, None).map_err(|e| format!("activate IAudioClient3: {e}"))?;
        let fmt = client.GetMixFormat().map_err(|e| format!("GetMixFormat: {e}"))?;
        let (rate, channels, bits) = ((*fmt).nSamplesPerSec, (*fmt).nChannels, (*fmt).wBitsPerSample);
        if bits != 32 {
            CoTaskMemFree(Some(fmt as *const _));
            return Err(format!("mix format {rate} Hz / {bits} bit (need float32)"));
        }
        let (mut def, mut fund, mut min, mut max) = (0u32, 0u32, 0u32, 0u32);
        let have_periods = client.GetSharedModeEnginePeriod(fmt, &mut def, &mut fund, &mut min, &mut max).is_ok();
        let event = CreateEventW(None, false, false, PCWSTR::null()).map_err(|e| format!("event: {e}"))?;

        let mut note = String::new();
        let mut low_latency = false;
        let mut period = def;
        let mut active = client;
        if have_periods {
            let want = period_frames.clamp(min, max);
            let want = if fund > 1 { want - want % fund } else { want };
            match active.InitializeSharedAudioStream(AUDCLNT_STREAMFLAGS_EVENTCALLBACK, want, fmt, None) {
                Ok(()) => {
                    low_latency = true;
                    period = want;
                }
                Err(e) => note = format!("low-latency init failed ({e}); using the default period"),
            }
        } else {
            note = "GetSharedModeEnginePeriod not supported; using the default period".into();
        }
        if !low_latency {
            // The failed client may be in an undefined state: use a fresh one for the classic path.
            active = dev.Activate(CLSCTX_ALL, None).map_err(|e| format!("re-activate: {e}"))?;
            active
                .Initialize(AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, 0, 0, fmt, None)
                .map_err(|e| {
                    CoTaskMemFree(Some(fmt as *const _));
                    format!("Initialize (default period): {e}; {note}")
                })?;
            let mut def_hns = 0i64;
            let _ = active.GetDevicePeriod(Some(&mut def_hns), None);
            period = (def_hns as f64 / 1e7 * rate as f64).round() as u32;
        }
        CoTaskMemFree(Some(fmt as *const _));
        active.SetEventHandle(event).map_err(|e| format!("SetEventHandle: {e}"))?;
        let buffer_frames = active.GetBufferSize().map_err(|e| format!("GetBufferSize: {e}"))?;
        let capture: IAudioCaptureClient = active.GetService().map_err(|e| format!("IAudioCaptureClient: {e}"))?;
        Ok(Opened {
            client: active,
            capture,
            event,
            info: CaptureInfo {
                endpoint: name.to_string(),
                rate,
                channels,
                bits,
                default_period_frames: def,
                min_period_frames: min,
                period_frames: period,
                buffer_frames,
                low_latency,
                note,
            },
        })
    }

    pub fn probe(device: &str) -> Result<CaptureInfo, String> {
        unsafe {
            let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
            let r = open(device, 128).map(|o| {
                let info = o.info.clone();
                let _ = CloseHandle(o.event);
                info
            });
            CoUninitialize();
            r
        }
    }

    pub fn run(
        device: &str,
        period_frames: u32,
        boost: bool,
        mut sink: Sink,
        stop: Arc<AtomicBool>,
        stats: Arc<CaptureStats>,
        tx: mpsc::Sender<Result<CaptureInfo, String>>,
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
            let Opened { client, capture, event, info } = opened;
            if boost {
                let (mmcss, _prio) = crate::winutil::prepare_audio_thread();
                stats.mmcss.store(mmcss, Ordering::Relaxed);
            }
            let _ = tx.send(Ok(info.clone()));

            let ch = info.channels as usize;
            let rate = info.rate as f64;
            let mut scratch = vec![0f32; (info.buffer_frames as usize).max(4096) * 2];
            let _ = client.Start();
            let mut last: Option<Instant> = None;
            while !stop.load(Ordering::Acquire) {
                if WaitForSingleObject(event, 100) != WAIT_OBJECT_0 {
                    stats.stalls.fetch_add(1, Ordering::Relaxed);
                    continue;
                }
                stats.cycles.fetch_add(1, Ordering::Relaxed);
                let now = Instant::now();
                if let Some(prev) = last {
                    note_gap(&stats, now.duration_since(prev).as_micros() as u64);
                }
                last = Some(now);
                loop {
                    match capture.GetNextPacketSize() {
                        Ok(0) | Err(_) => break,
                        Ok(_) => {}
                    }
                    let (mut data, mut frames, mut flags) = (std::ptr::null_mut::<u8>(), 0u32, 0u32);
                    let (mut devpos, mut qpcpos) = (0u64, 0u64);
                    if capture.GetBuffer(&mut data, &mut frames, &mut flags, Some(&mut devpos), Some(&mut qpcpos)).is_err() {
                        break;
                    }
                    let n = frames as usize;
                    if n > scratch.len() {
                        scratch.resize(n, 0.0);
                    }
                    if flags & AUDCLNT_BUFFERFLAGS_SILENT.0 as u32 != 0 {
                        scratch[..n].fill(0.0);
                        stats.silent_packets.fetch_add(1, Ordering::Relaxed);
                    } else {
                        let src = std::slice::from_raw_parts(data as *const f32, n * ch);
                        if ch == 1 {
                            scratch[..n].copy_from_slice(src);
                        } else {
                            let inv = 1.0 / ch as f32;
                            for i in 0..n {
                                let mut a = 0.0f32;
                                for c in 0..ch {
                                    a += src[i * ch + c];
                                }
                                scratch[i] = a * inv;
                            }
                        }
                    }
                    if flags & AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY.0 as u32 != 0 {
                        stats.discontinuities.fetch_add(1, Ordering::Relaxed);
                    }
                    if flags & AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR.0 as u32 == 0 && qpcpos != 0 {
                        // age of the newest sample when delivered = now - (packet start + packet duration)
                        let newest = qpcpos as f64 + n as f64 / rate * 1e7;
                        let age_us = ((crate::winutil::qpc_seconds() * 1e7 - newest) / 10.0).max(0.0) as u64;
                        stats.age_sum_us.fetch_add(age_us, Ordering::Relaxed);
                        stats.age_max_us.fetch_max(age_us, Ordering::Relaxed);
                        stats.age_n.fetch_add(1, Ordering::Relaxed);
                    }
                    let t_first = if flags & AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR.0 as u32 == 0 && qpcpos != 0 {
                        qpcpos as f64 / 1e7
                    } else {
                        0.0
                    };
                    let peak = scratch[..n].iter().fold(0f32, |m, v| m.max(v.abs()));
                    if peak > f32::from_bits(stats.peak_bits.load(Ordering::Relaxed)) {
                        stats.peak_bits.store(peak.to_bits(), Ordering::Relaxed);
                    }
                    sink(&scratch[..n], t_first);
                    stats.packets.fetch_add(1, Ordering::Relaxed);
                    stats.frames.fetch_add(n as u64, Ordering::Relaxed);
                    let _ = capture.ReleaseBuffer(frames);
                }
            }
            let _ = client.Stop();
            let _ = CloseHandle(event);
            drop(capture);
            drop(client);
            CoUninitialize();
        }
    }
}
