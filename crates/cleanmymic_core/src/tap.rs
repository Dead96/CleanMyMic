//! Opt-in recorder of what the engine hears and what it outputs, for listening tests (ABX) on real voices.
//!
//! The process thread copies each 10 ms frame (before and after the enhancer) into two lock-free rings; a writer thread
//! turns them into two 48 kHz mono 16-bit WAV files. Nothing is recorded unless `start` is called explicitly, files are only
//! written where the caller says, and the output file is delayed by the bank latency (1440 samples) relative to the raw one
//! when an enhancer is active (`tools/abx.py` aligns them).

use std::fs::File;
use std::io::{BufWriter, Seek, SeekFrom, Write};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::Duration;

use crate::ring::Ring;

const RATE: u32 = 48_000;

pub struct Tap {
    pub on: AtomicBool,
    raw: Ring,
    out: Ring,
    stop: AtomicBool,
    handle: Mutex<Option<JoinHandle<()>>>,
    pub dropped: AtomicU64,
}

impl Default for Tap {
    fn default() -> Self {
        Tap {
            on: AtomicBool::new(false),
            raw: Ring::new(RATE as usize * 8),
            out: Ring::new(RATE as usize * 8),
            stop: AtomicBool::new(false),
            handle: Mutex::new(None),
            dropped: AtomicU64::new(0),
        }
    }
}

fn wav_header(data_bytes: u32) -> [u8; 44] {
    let mut h = [0u8; 44];
    h[0..4].copy_from_slice(b"RIFF");
    h[4..8].copy_from_slice(&(36 + data_bytes).to_le_bytes());
    h[8..16].copy_from_slice(b"WAVEfmt ");
    h[16..20].copy_from_slice(&16u32.to_le_bytes());
    h[20..22].copy_from_slice(&1u16.to_le_bytes()); // PCM
    h[22..24].copy_from_slice(&1u16.to_le_bytes()); // mono
    h[24..28].copy_from_slice(&RATE.to_le_bytes());
    h[28..32].copy_from_slice(&(RATE * 2).to_le_bytes());
    h[32..34].copy_from_slice(&2u16.to_le_bytes());
    h[34..36].copy_from_slice(&16u16.to_le_bytes());
    h[36..40].copy_from_slice(b"data");
    h[40..44].copy_from_slice(&data_bytes.to_le_bytes());
    h
}

fn drain(ring: &Ring, file: &mut BufWriter<File>, scratch: &mut [f32], bytes: &mut u64) -> std::io::Result<()> {
    loop {
        let n = ring.read(scratch);
        if n == 0 {
            return Ok(());
        }
        for v in &scratch[..n] {
            let s = (v.clamp(-1.0, 1.0) * 32767.0) as i16;
            file.write_all(&s.to_le_bytes())?;
        }
        *bytes += (n * 2) as u64;
    }
}

impl Tap {
    /// Called by the process thread for every frame while `on` is set (never blocks, drops if the writer lags).
    pub fn push(&self, raw: &[f32], out: &[f32]) {
        if self.raw.write(raw) < raw.len() || self.out.write(out) < out.len() {
            self.dropped.fetch_add(1, Ordering::Relaxed);
        }
    }

    pub fn start(self: &Arc<Self>, dir: &str, max_seconds: f64) -> Result<(String, String), String> {
        if self.on.load(Ordering::Acquire) {
            return Err("tap already running".into());
        }
        std::fs::create_dir_all(dir).map_err(|e| format!("create {dir}: {e}"))?;
        let stamp = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
        let raw_path: PathBuf = [dir, &format!("tap_{stamp}_raw.wav")].iter().collect();
        let out_path: PathBuf = [dir, &format!("tap_{stamp}_out.wav")].iter().collect();
        let mut raw_f = BufWriter::new(File::create(&raw_path).map_err(|e| format!("{raw_path:?}: {e}"))?);
        let mut out_f = BufWriter::new(File::create(&out_path).map_err(|e| format!("{out_path:?}: {e}"))?);
        raw_f.write_all(&wav_header(0)).map_err(|e| e.to_string())?;
        out_f.write_all(&wav_header(0)).map_err(|e| e.to_string())?;
        // start from empty rings
        let mut junk = vec![0f32; 4096];
        while self.raw.read(&mut junk) > 0 {}
        while self.out.read(&mut junk) > 0 {}
        self.dropped.store(0, Ordering::Relaxed);
        self.stop.store(false, Ordering::Release);
        let me = self.clone();
        let max_bytes = (max_seconds * RATE as f64 * 2.0) as u64;
        let handle = std::thread::Builder::new()
            .name("cmm-tap".into())
            .spawn(move || {
                let mut scratch = vec![0f32; 4800];
                let (mut raw_bytes, mut out_bytes) = (0u64, 0u64);
                loop {
                    let stopping = me.stop.load(Ordering::Acquire);
                    let _ = drain(&me.raw, &mut raw_f, &mut scratch, &mut raw_bytes);
                    let _ = drain(&me.out, &mut out_f, &mut scratch, &mut out_bytes);
                    if stopping || raw_bytes >= max_bytes {
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(20));
                }
                me.on.store(false, Ordering::Release);
                for (f, bytes) in [(&mut raw_f, raw_bytes), (&mut out_f, out_bytes)] {
                    let _ = f.flush();
                    let file = f.get_mut();
                    let _ = file.seek(SeekFrom::Start(0));
                    let _ = file.write_all(&wav_header(bytes as u32));
                    let _ = file.flush();
                }
            })
            .map_err(|e| format!("spawn tap thread: {e}"))?;
        *self.handle.lock().unwrap() = Some(handle);
        self.on.store(true, Ordering::Release);
        Ok((raw_path.to_string_lossy().into_owned(), out_path.to_string_lossy().into_owned()))
    }

    pub fn stop(&self) {
        self.stop.store(true, Ordering::Release);
        if let Some(h) = self.handle.lock().unwrap().take() {
            let _ = h.join();
        }
        self.on.store(false, Ordering::Release);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn writes_two_valid_wav_files() {
        let dir = std::env::temp_dir().join(format!("cmm_tap_test_{}", std::process::id()));
        let tap = Arc::new(Tap::default());
        let (rp, op) = tap.start(dir.to_str().unwrap(), 5.0).unwrap();
        let frame: Vec<f32> = (0..480).map(|i| (i as f32 / 480.0 * 6.28).sin() * 0.5).collect();
        for _ in 0..100 {
            tap.push(&frame, &frame);
            std::thread::sleep(Duration::from_millis(1));
        }
        tap.stop();
        for p in [rp, op] {
            let bytes = std::fs::read(&p).unwrap();
            assert_eq!(&bytes[0..4], b"RIFF");
            assert_eq!(&bytes[8..12], b"WAVE");
            let data = u32::from_le_bytes(bytes[40..44].try_into().unwrap()) as usize;
            assert_eq!(data, bytes.len() - 44, "header size matches the data");
            assert_eq!(data, 100 * 480 * 2, "all frames written");
        }
        let _ = std::fs::remove_dir_all(dir);
    }
}
