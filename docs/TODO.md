# TODO

## Next (decided 2026-11-25)
- [ ] **Rust real-time core** (`crates/cleanmymic_core`, PyO3 + maturin): see `docs/rust-core-design.md`.
  Reason: with the Python render/worker threads, 27-55 ms stalls appeared on a laptop running on battery
  (silent tests), so the real-time path has to leave Python.

## Backlog
- [ ] **Custom virtual microphone driver "CleanMyMic Microphone"** to replace VB-Cable (decided: later).
  What we know (see also `docs/results.md`):
  - Why: no third-party donationware dependency; a friendly device name; one-click install; the VB-Cable capture
    endpoint is fixed at a 10 ms engine period (`tools/spike_engine_period.py`), a driver could expose less
    (and apps that open the capture side in low-latency shared mode would benefit).
  - Gain is **not proven**: the measured floor was PortAudio's buffer, not VB-Cable (render side already offers 2.7 ms).
  - Blocker: kernel drivers must be signed through the Hardware Dev Center (attestation signing needs an EV
    certificate; not usable via Windows Update; Microsoft tightened kernel trust policy for 24H2/25H2 in April 2026).
    No budget today. Test-signing (Secure Boot off) is fine for the author's own PC only.
  - Starting point: Microsoft SysVAD sample (WaveRT virtual audio driver). Its licence is **unverified**: check the
    repo LICENSE before reusing code.
  - Alternative without a kernel driver: a user-mode APO attached to the physical mic endpoint (no virtual device,
    no routing). Needs C++/Rust COM DLL in audiodg; signing/behaviour on Bluetooth HFP unknown.
  - Decision gate: first finish the Rust core and re-measure; only then decide whether the driver is worth the
    signing cost.
- [x] ~~Identify the sporadic 8-54 ms render-event gaps~~: ETW trace done. Not our thread (ready->run p99 267 us), not driver DPC/ISR
  (only ACPI.sys > 1 ms); `audiodg.exe` is woken late by a timer DPC (3 of 7 late wake-ups = one 15.6 ms tick, 4 coincide
  with ACPI.sys DPC bursts). See `docs/results.md`.
- [x] ~~Repeat the gap_probe on AC power~~: done (see results.md). Optional: repeat the ETW trace on AC (needs an elevated shell).
- [ ] Add a "stable" buffer option (period 240-480 f) next to low-latency (device buffer 280 f cannot absorb 8-15 ms engine hiccups).
- [ ] Note for the custom-driver item (revised twice): the late wake-ups come from a kernel timer that paces audiodg for these
  endpoints; a second virtual endpoint (Steam) also slips, and the hardware one is cleaner but is paced differently. Evidence for
  "VB-Cable-specific" is weak, so a custom driver is **not** a justified next step on timing grounds alone. A new ETW trace
  (kernel timer + stacks, elevated) could still identify the timer's owner.
- [ ] Keep every real-time thread (capture, process, render, helpers) on MMCSS "Pro Audio": normal priority showed up to 88 ms pauses.
- [x] ~~Fix `IAudioClient3` activation on the Zone Vibe (HFP) endpoints~~: it works when the headset is connected (min period 160 f = 10 ms).
- [ ] Drift controller convergence for Bluetooth: the HFP clock offset is large and varies (-1000...-4300 ppm); the ring trough stays 10-20 ms above target. Consider faster/adaptive gains.
- [ ] Measure the Bluetooth transport latency (needs the laptop mic array un-muted as an independent reference, or a loopback trick).
- [ ] Laptop mic array delivers digital silence (hardware mute?): check the mic-mute key.
- [ ] Probe the USB mic (Insta360 Wave) when connected; document its format.
- [ ] M1 soak: 60 min, zero underruns (needs the Rust core to be meaningful on a loaded CPU).
- [x] ~~M3: DeepFilterNet~~: done natively in Rust (R4). Optional: compare against `deep-filter-rt` (tract) for quality parity.
- [ ] Listening tests on REAL recordings (the evaluation so far uses synthetic SAPI speech): add a tap to record raw/processed WAVs and an ABX script.
- [ ] Bypass keeps the 30 ms bank delay (constant-latency design); consider a true zero-latency bypass when the user turns the filter off for good.
- [x] ~~First-frame warm-up of DFN3~~: pre-warmed at start (max frame 3.7 -> 0.7-1.4 ms, no underruns at mode switches).
- [ ] Run the intensive session in `docs/test-plan.md` (soak with a real call, listening tests, latency sweep, installer on a clean machine).
- [ ] Adaptive trough target (auto-tune from observed starvation) and a faster drift controller for Bluetooth; zero-latency bypass option.
- [ ] If the real-call test shows ducking or echo problems with the default communications device, add a guided fix in the app.
- [x] ~~M5: tray app (enable/disable, mic selection)~~: done (ctypes tray, hotkey, settings). A person still has to look at the icon and menu.
- [~] M6: PyInstaller package, launcher, autostart, VB-Cable detection, installer script and CI workflow are written; still to do: build the installer with Inno Setup, install it on a clean machine/VM, run the GitHub workflow.
- [ ] Code signing for the installer (SmartScreen warning otherwise): check SignPath Foundation for open-source projects.
- [ ] 60-minute soak with the Rust engine and a real call app reading CABLE Output (underruns, skipped audio, CPU).
- [ ] Tray UI: Italian/English strings, first-run guide (pick the mic, point the call app at CABLE Output), crash/log viewer.
- [ ] Phase 2: speaker-verification gate on CPU (no GPU budget); test the single public WeSep checkpoint offline.
- [ ] Project name: "CleanMyMic" is close to "CleanMyMac" (MacPaw); revisit before the first public release.
- [ ] Public repo hygiene: English README, THIRD_PARTY_NOTICES, CONTRIBUTING, CI on `windows-latest`.
