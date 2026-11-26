//! Diagnostics for the render-gap investigation: a bare timer thread and CPU load generators.

use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::{Duration, Instant};

use crate::winutil::prepare_audio_thread;

static SPIN: AtomicBool = AtomicBool::new(false);

/// Wake a (optionally MMCSS-boosted) thread every `period_us` with `sleep` and return the measured intervals (us).
pub fn timer_jitter(seconds: f64, period_us: u64, boost: bool) -> Vec<u32> {
    thread::spawn(move || {
        if boost {
            prepare_audio_thread();
        }
        let period = Duration::from_micros(period_us);
        let end = Instant::now() + Duration::from_secs_f64(seconds);
        let mut out = Vec::with_capacity((seconds * 1e6 / period_us as f64) as usize + 16);
        let mut last = Instant::now();
        while Instant::now() < end {
            thread::sleep(period);
            let now = Instant::now();
            out.push(now.duration_since(last).as_micros() as u32);
            last = now;
        }
        out
    })
    .join()
    .unwrap_or_default()
}

/// Start `n` threads that burn CPU until `spin_stop` (keeps cores out of deep idle states).
pub fn spin_start(n: usize) {
    SPIN.store(true, Ordering::Release);
    for _ in 0..n {
        thread::spawn(|| {
            while SPIN.load(Ordering::Relaxed) {
                std::hint::spin_loop();
            }
        });
    }
}

pub fn spin_stop() {
    SPIN.store(false, Ordering::Release);
}

/// Opens a render stream with the *Communications* category and keeps it active for `seconds`: this is what a call app does,
/// and it triggers Windows' communications ducking. `device`: render endpoint name substring (default: the default
/// communications device). `level` > 0 plays a very quiet 1 kHz tone instead of silence. Returns the endpoint name.
#[cfg(windows)]
pub fn comm_stream(seconds: f64, device: Option<&str>, level: f32) -> Result<String, String> {
    use windows::Win32::Devices::FunctionDiscovery::PKEY_Device_FriendlyName;
    use windows::Win32::Media::Audio::{
        eCommunications, eRender, AudioCategory_Communications, AudioClientProperties, IAudioClient2, IAudioRenderClient,
        IMMDevice, IMMDeviceEnumerator, MMDeviceEnumerator, AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMOPTIONS_NONE,
        DEVICE_STATE_ACTIVE,
    };
    use windows::Win32::System::Com::{CoCreateInstance, CoInitializeEx, CoUninitialize, CLSCTX_ALL, COINIT_MULTITHREADED, STGM_READ};

    unsafe fn name_of(dev: &IMMDevice) -> String {
        dev.OpenPropertyStore(STGM_READ)
            .ok()
            .and_then(|s| s.GetValue(&PKEY_Device_FriendlyName).ok())
            .map(|v| v.to_string())
            .unwrap_or_default()
    }

    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
        let result = (|| -> Result<String, String> {
            let en: IMMDeviceEnumerator = CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL).map_err(|e| e.to_string())?;
            let dev = match device {
                None => en.GetDefaultAudioEndpoint(eRender, eCommunications).map_err(|e| format!("default comm device: {e}"))?,
                Some(needle) => {
                    let coll = en.EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE).map_err(|e| e.to_string())?;
                    let needle = needle.to_lowercase();
                    let mut found = None;
                    for i in 0..coll.GetCount().map_err(|e| e.to_string())? {
                        if let Ok(d) = coll.Item(i) {
                            if name_of(&d).to_lowercase().contains(&needle) {
                                found = Some(d);
                                break;
                            }
                        }
                    }
                    found.ok_or_else(|| format!("no active render endpoint matches {needle:?}"))?
                }
            };
            let name = name_of(&dev);
            let client: IAudioClient2 = dev.Activate(CLSCTX_ALL, None).map_err(|e| format!("activate: {e}"))?;
            let props = AudioClientProperties {
                cbSize: std::mem::size_of::<AudioClientProperties>() as u32,
                bIsOffload: false.into(),
                eCategory: AudioCategory_Communications,
                Options: AUDCLNT_STREAMOPTIONS_NONE,
            };
            client.SetClientProperties(&props).map_err(|e| format!("SetClientProperties: {e}"))?;
            let fmt = client.GetMixFormat().map_err(|e| format!("GetMixFormat: {e}"))?;
            let (rate, chans) = ((*fmt).nSamplesPerSec as f32, (*fmt).nChannels as usize);
            client
                .Initialize(AUDCLNT_SHAREMODE_SHARED, 0, 2_000_000, 0, fmt, None)
                .map_err(|e| format!("Initialize: {e}"))?;
            let render: IAudioRenderClient = client.GetService().map_err(|e| format!("IAudioRenderClient: {e}"))?;
            let buf_frames = client.GetBufferSize().map_err(|e| e.to_string())? as usize;
            client.Start().map_err(|e| format!("Start: {e}"))?;
            let end = Instant::now() + Duration::from_secs_f64(seconds);
            let mut phase = 0f32;
            while Instant::now() < end {
                let padding = client.GetCurrentPadding().unwrap_or(0) as usize;
                let n = buf_frames.saturating_sub(padding);
                if n > 0 {
                    if let Ok(p) = render.GetBuffer(n as u32) {
                        let out = std::slice::from_raw_parts_mut(p as *mut f32, n * chans);
                        for i in 0..n {
                            let v = if level > 0.0 { level * phase.sin() } else { 0.0 };
                            phase += 2.0 * std::f32::consts::PI * 1000.0 / rate;
                            for c in 0..chans {
                                out[i * chans + c] = v;
                            }
                        }
                        let _ = render.ReleaseBuffer(n as u32, 0);
                    }
                }
                thread::sleep(Duration::from_millis(10));
            }
            let _ = client.Stop();
            Ok(name)
        })();
        CoUninitialize();
        result
    }
}

#[cfg(not(windows))]
pub fn comm_stream(_seconds: f64, _device: Option<&str>, _level: f32) -> Result<String, String> {
    Err("Windows only".into())
}

/// Names of the Windows default audio endpoints: (label, device name). Used to warn about "CABLE Input" being a default
/// playback device (call apps would send the other participants' voices into the virtual microphone).
#[cfg(windows)]
pub fn default_devices() -> Vec<(String, String)> {
    use windows::Win32::Devices::FunctionDiscovery::PKEY_Device_FriendlyName;
    use windows::Win32::Media::Audio::{eCapture, eCommunications, eConsole, eRender, IMMDeviceEnumerator, MMDeviceEnumerator};
    use windows::Win32::System::Com::{CoCreateInstance, CoInitializeEx, CoUninitialize, CLSCTX_ALL, COINIT_MULTITHREADED, STGM_READ};

    let mut out = Vec::new();
    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
        if let Ok(en) = CoCreateInstance::<_, IMMDeviceEnumerator>(&MMDeviceEnumerator, None, CLSCTX_ALL) {
            for (label, flow, role) in [
                ("playback_default", eRender, eConsole),
                ("playback_communications", eRender, eCommunications),
                ("recording_default", eCapture, eConsole),
                ("recording_communications", eCapture, eCommunications),
            ] {
                let name = en
                    .GetDefaultAudioEndpoint(flow, role)
                    .ok()
                    .and_then(|d| d.OpenPropertyStore(STGM_READ).ok())
                    .and_then(|s| s.GetValue(&PKEY_Device_FriendlyName).ok())
                    .map(|v| v.to_string())
                    .unwrap_or_default();
                out.push((label.to_string(), name));
            }
        }
        CoUninitialize();
    }
    out
}

#[cfg(not(windows))]
pub fn default_devices() -> Vec<(String, String)> {
    Vec::new()
}
