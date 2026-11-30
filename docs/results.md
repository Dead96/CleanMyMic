# Results log

## M1 – passthrough (in progress, 2026-11-25)

Pipeline: mic -> ring -> `samplerate` resampler (PI drift control) -> passthrough -> ring -> CABLE Input (WASAPI shared).
Unit tests: ring wrap-around/overflow, 16k->48k resampler frequency/length, drift controller converging on a
300 ppm clock mismatch (4/4 pass).

| Run | Config | Result |
|---|---|---|
| 30 s, laptop mic array | latency=high, target 30 ms | 0 underruns/overruns, signal seen on CABLE Output, drift ppm within about +-40, CPU about 5% of one core |
| 60 s, laptop mic array | latency=low, target 20 ms | **1 underrun** (target too tight), ppm transient to -660 at start |

PortAudio-reported WASAPI shared stream latency is **22 ms per stream even with latency="low"** (30 ms at 20 ms
requested), so the *estimated* passthrough software latency is 74-84 ms before any model. This is an estimate,
not a measurement: `cleanmymic latency` (acoustic click, REF mic vs CABLE Output) was written but the first run
heard no clicks (speakers muted/inaudible), so the real figure is still open. Process boost (high priority,
EcoQoS opt-out) and MMCSS "Pro Audio" registration both succeed.

### M1 latency measurements (measured, not estimated)

Tool: `cleanmymic latency` (acoustic click: REF = mic opened directly, MON = capture of CABLE Output) and a
digital baseline (click written to CABLE Input, read from CABLE Output, no mic, no pipeline).

| Measurement | Median | Notes |
|---|---|---|
| Pipeline, Zone Vibe (BT) mic -> CABLE Output, passthrough, target 30 ms, latency=low | **159 ms** (157-161, 11/12 clicks) | includes one capture stream on CABLE Output (the app's own) |
| Digital baseline: out stream -> VB-Cable -> capture stream, WASAPI **shared** | **95-107 ms** | independent of requested latency (low/high/blocksize 0/480) |
| Same, WASAPI **exclusive** output | 49-74 ms, **but only 5-6 of 10 clicks arrived** | unreliable: do not use until the loss is understood |

Reading: roughly 95-100 ms of the 159 ms is the shared-mode PortAudio + VB-Cable path, about 60 ms is the pipeline
itself (10 ms chunk + 30 ms output-ring target + resampler + stage). Adding DeepFilterNet (~30-40 ms) puts the
software mic -> app delay near 190 ms, i.e. above both the 80 ms target and the 120 ms hard-fail set in the plan,
before Bluetooth transport (30-100 ms) and the network. The laptop mic array does not pick up the speaker clicks
(muted or heavily processed), so only the Zone Vibe mic could be used for the acoustic test.
Known nit: the "PortAudio estimate" printed after the test is taken after the pipeline stopped (ring empty).

### M1 internal optimizations (2026-11-25)

* **Resampler:** `sinc_medium` -> `sinc_fastest` (lookahead 2.9 -> 1.25 ms at 16->48 kHz; SNR at 6 kHz still 95.6 dB).
  The 480-sample frame stage was also holding a permanent ~420 samples (~8.8 ms) behind the stream; it is now
  pre-filled with the measured lookahead (+16 samples cushion), so a frame is ready right after each push.
  Estimated saving about 8-10 ms (not yet re-measured end to end: the click test was interrupted, see below).
* **Shutdown artifact:** the single "underrun" seen at the end of every run was the input stopping before the
  output; it is no longer counted.
* **Output ring target sweep (laptop mic, 60 s each, PortAudio output):**

| target | min fill before read | underruns |
|---|---|---|
| 30 ms | 20 ms | 0 |
| 20 ms | 0 ms | 1 |
| 15 ms | 0 ms | 6 |
| 10 ms | 0 ms | 201 |

  PortAudio's 1056-frame output buffer makes the output callback fire in bursts, so ~2 blocks of reserve are needed:
  **30 ms stays the default**. Going lower requires replacing the PortAudio output (IAudioClient3, 128-frame events).
  The drift controller also hunts up to its +-1000 ppm clamp when the target is below that floor.
* The acoustic latency test (`cleanmymic latency`) plays audible clicks; it was stopped when the user said they were
  in a meeting. Re-measure when convenient (or switch to a silent method).

### Silent latency measurement (`cleanmymic latency --silent`, 2026-11-25)

A digital click is injected at the pipeline input (no mic, no speakers; it only reaches CABLE Output; checked with
`tools/who_uses_cable_output.py` that no app was actively capturing from the cable) and detected by a capture
stream on CABLE Output. Measures: ring_in -> resampler -> ring_out -> PortAudio output -> VB-Cable -> capture
callback. Excludes the mic's own capture stream (~22 ms with PortAudio shared) and any Bluetooth/USB transport.

| Run | ring_out fill start/end | underruns | median (ms) |
|---|---|---|---|
| 16 kHz input #1 | 30/30 | 0 | 139.5 |
| 16 kHz input #2 | 20/30 | 0 | 141.2 |
| 16 kHz input #3 | 20/30 | 1 | 123.6 |
| 48 kHz input #1 | 10/30 | 2 | 118.1 |
| 48 kHz input #2 | 20/80 | 5 | 135.1 |
| (first, 2 s pre-roll) | n/a | n/a | 123-126, one outlier at 270 |

Reading: **about 120-140 ms from pipeline input to the cable's capture side**, moving with the ring fill (10-30 ms).
It matches the model: PortAudio output + VB-Cable + capture baseline (95-107 ms) + ring_out (20-30 ms) + resampler
(about 2.5 ms). Adding the mic capture stream (~22 ms) gives roughly 145-160 ms mic -> app for passthrough, before
Bluetooth transport and before DeepFilterNet. The earlier acoustic figure (159 ms) is the same quantity measured
differently, so the optimizations bought about 20-30 ms at most. The injector (a Python pacing thread) has its own clock,
so these runs also show the drift controller hitting its +-1000 ppm clamp and 1-5 underruns: the controller needs to
regulate the *minimum* fill rather than the mean (planned together with the IAudioClient3 output).

### Rust core R3: native capture (`capture.rs`, 2026-11-25)

Event-driven WASAPI capture in an MMCSS thread; IAudioClient3 low-latency shared mode with automatic fallback to the
default period (for Bluetooth HFP and other endpoints that refuse it; reported in `capture_note`). Samples are delivered as
mono f32 (channels averaged) at the endpoint's own rate; the engine takes its input rate from the device. Each packet is
timestamped with the driver's QPC clock, which gives (a) the **age of the newest sample when it is delivered** and (b) a
click detector that stamps the sound at the capture time. New tools: `cleanmymic devices --native` (formats and engine
periods of every active endpoint), `tools/rust_capture_check.py`, `cleanmymic latency --engine rust` (acoustic, audible
clicks), `tools/click_debug.py`, `tools/speaker_state.py` (read-only volume/mute), `tools/speaker_to_mic_check.py`.

Native endpoint list (this PC): Microphone Array 48 kHz x2, engine period default 480 f / **min 96 f**; CABLE Output
480 f fixed; Realtek and Steam speakers 480 f fixed; CABLE Input 480 / **128 f**. The Zone Vibe 100 endpoints were not
active at the time (headset not connected), so **Bluetooth HFP capture and the IAudioClient3 fallback path are still untested**.

Laptop mic -> Rust engine -> CABLE Input, 20 s: low-latency capture at **128 f**, ~375 packets/s, 0 stalls, capture
event gaps max 8.3 ms (none above 10 ms), **capture age avg 0.9 ms (max 7.1 ms)**; render trough 16-21 ms.

Acoustic test (speaker click -> mic capture timestamp -> CABLE Output callback), laptop mic, first run: 8 paired
clicks, **median 104.4 ms (min 96.3, max 356.6)**; 196 and 356 ms are almost certainly false triggers (background voices
at that moment). Capture side of that figure is about 1 ms, so the rest is process thread + 20 ms ring trough + render
+ cable + the PortAudio monitor that stands in for the app.

Problems met, in order:
* The detector's noise floor included the capture start-up transient (peak 0.99): fixed with a rolling 2 s window.
* Background conversation (the user and a friend talking in the room) inflated the thresholds of both detectors:
  switched to a first-difference detector (voices are low-frequency, the click is broadband) and accept events only
  inside a window after each played click.
* Later runs detected nothing: **the laptop microphone array delivered digital silence** (peak -81 dBFS in both the
  PortAudio and the native probe, even with people talking), while Windows reports mute=False, volume 76.5% and microphone
  privacy "Allow". Most likely a hardware mic-mute (HP key/shutter). The first-difference detector therefore has not
  been exercised yet.

### Evening hardening (2026-11-25, done remotely and silently)

* **Process priority and power throttling**: the engine now calls `boost_process_once()` (above-normal priority class + explicit
  opt-out from EcoQoS/efficiency mode) when it starts, so the packaged tray app gets it too (before, only the Python reference
  engine did). Verified by reading the setting back: throttling state `(ControlMask, StateMask)` went from `(0, 0)` to `(1, 0)`.
  Not measured: whether it changes anything on battery (all earlier Rust measurements ran without it) -> A/B in the intensive session.
* **Ducking opt-out**: the output session calls `IAudioSessionControl2::SetDuckingPreference(true)` (reported as
  `render_ducking_optout`, True). Windows' ducking preference on this PC is the default (reduce other sounds by 80%). A silent test
  (`tools/ducking_test.py`: 440 Hz tone into the cable, a Communications-category stream opened on the Realtek speakers or on the
  headphones, silent or -54 dBFS tone, opt-out on and off: 8 runs) showed **no ducking at all, not even in the control without
  opt-out**; so the opt-out is a precaution and the real check is a real call (`tools/soak.py --monitor`). A Communications-category
  *output* stream for our own session was deliberately NOT used: it would duck the user's other audio.
* **Pre-warm of DeepFilterNet3 and RNNoise** (16 quiet frames through both paths at start): max per-frame time after a mode
  switch fell from **3.7 ms to 0.7-1.4 ms** and the underruns at mode switches from 3 to **0** in the same 32 s mode-cycle test
  with the headset (trough 19-25 ms, starvations 1, skipped 2 ms).
* **Windows default devices (finding)**: here the *default communications playback device is `CABLE Input`* (default playback:
  the headphones; default recording and communications recording: `CABLE Output`). A call app using "Default communications
  device" for its speaker would send the other participants into the microphone feed. `core.default_devices()` reads them and the app
  now **warns** (tray menu line, tooltip, one balloon, log; test added); it does not change the user's settings.
* **Opt-in tap recorder** (`PyEngine.tap_start(dir, max_seconds)` / `tap_stop()`): raw and processed 48 kHz mono 16-bit WAVs written by a
  writer thread from lock-free rings (never blocks the audio thread). Self-test with synthetic speech (no microphone): in bypass
  the processed file equals the raw one delayed by 1440 samples (max error 0.00000); in dfn3 the pauses drop by 33.6 dB.
* **Tools for the intensive session**: `tools/soak.py` (CSV every 5 s: counters, trough, drift, capture age, render gaps, frame
  time, CPU, working set, battery/AC, level on CABLE Output; summary with rates; 90 s validation run: 0 underruns, 1 starvation
  (8 ms skipped), CPU 6% of one core including the logger and its PortAudio monitor, memory 52 MB, +0.4 MB), `tools/abx.py`
  (blind ABX on tap recordings), `tools/default_devices.py`, `tools/speaker_state.py`, and the checklist `docs/test-plan.md`.
* Tests: 16 Python and 15 Rust tests pass; the PyInstaller package was rebuilt (57 MB) and its smoke test (minimal PATH,
  headset, tray icon) repeated: started, icon added, the new device warning logged, stopped cleanly.

### M6: packaging (2026-11-25) - installer script ready, installer itself not built yet

* `cleanmymic.launcher` is the single entry point (packaged exe and `cleanmymic run --engine rust`): first-run guide
  (message box once: choose CABLE Output in the call app, tray icon, hotkey), **missing VB-Cable detection** (message box with
  the download page and the donationware note; the engine keeps retrying, so it connects by itself after the driver is
  installed), single instance, log in `%APPDATA%\CleanMyMic`. `autostart.py` = "Start with Windows" (HKCU Run value, a tray
  menu item in the packaged app, also a task in the installer). Version 0.1.0 everywhere.
* PyInstaller one-folder build (`packaging/cleanmymic.spec`, entry `packaging/entry.py`, icon generated by
  `tools/make_icon.py`): **57 MB**, `CleanMyMic.exe` + `_internal` (native core 7.1 MB, numpy). scipy, PortAudio, libsamplerate
  and the diagnostic tools are excluded (they belong to the Python reference engine).
* **Packaged exe test** (this PC, Zone Vibe, minimal PATH `C:\Windows\System32;C:\Windows`, i.e. no Python): started the engine
  in DeepFilterNet3 mode, added the tray icon, ran 10 s, stopped cleanly, exit code 0 (from the log).
* `packaging/installer.iss` (Inno Setup 6: per-user install, no admin needed by default, Start Menu shortcut, optional desktop
  shortcut and "start when I sign in", info page about VB-Cable/privacy/SmartScreen, uninstall keeps `%APPDATA%` settings, setup
  refuses to run while the app holds its mutex) and `.github/workflows/build.yml` (tests on push/PR, installer on tags): **both
  written but not executed**: Inno Setup is not installed here and GitHub Actions cannot be run from this machine.
* 15 Python tests pass (new: autostart registry round trip with a throw-away value name, launcher options, VB-Cable detection).

Not done: running the installer (needs Inno Setup), SmartScreen/code signing (unsigned, no budget; SignPath Foundation for
open source is still to be checked), a clean-machine install test, localisation of the UI strings.

### R5: application, tray and hotkey (2026-11-25)

`cleanmymic run --engine rust [--tray]` is now the real application. New modules: `settings.py` (JSON in `%APPDATA%\CleanMyMic`),
`app.py` (`FilterApp`: engine lifecycle, enable/disable, mode, microphone choice, health check), `tray.py` (Win32 tray icon,
context menu, global hotkey, single-instance mutex, 1 s refresh timer). **No new dependencies**: the tray is plain ctypes (the
usual `pystray` is LGPL and needs Pillow; this keeps the project MIT and the installer simpler).

Behaviour: "off" means bypass through the same chain (30 ms, no processing) so toggling is click free; the engine restarts by
itself when the capture device stops delivering (3 stalled checks) or was not available at start (retry every 3 s); microphone
list is read live from the native endpoints and hides virtual devices (CABLE, Krisp, Steam).

Verification (all with the Zone Vibe mic, silent; the user was not touching the keyboard):
* 13 Python tests pass (8 new: settings round trip, device filtering and auto choice, toggle/mode/microphone changes,
  start failure + retry, stalled capture restart, hotkey parsing, **WM_HOTKEY and tray-click messages posted to the real hidden
  window toggle the app**, menu built from state and its actions work).
* Real run, 26 s: started on `Headset (Zone Vibe 100)` in DeepFilterNet3 mode; a posted `WM_HOTKEY` switched it to OFF (bypass);
  a posted tray click switched it back to ON; status lines showed latency 32.7 ms, 0 underruns, 2 starvations (42 ms skipped).
* Tray icon: `Shell_NotifyIconW` succeeded (logged "tray icon added") and the hotkey registered without a warning; a second
  instance is refused ("already running"). The icon artwork and the popup menu **were not looked at by a person**: only the
  API results and the message handling were tested.

Not done / known gaps: no "start with Windows" and no installer (M6); the menu is English only; a hotkey that another
program already owns only produces a log line and a balloon; real keystrokes were not injected (messages were posted instead).

### Rust core R4: enhancers (`dsp.rs`, 2026-11-25)

**Choice of crates** (the crates.io `deep_filter` 0.2.5 is the *training/dataset* crate: no inference): `dfn3_rs` 0.1.2
(MIT OR Apache-2.0; allocation-free processing, only `realfft` as a dependency, AVX2/F16C kernels, embedded DFN3 weights,
smooth attenuation limit) is the primary DeepFilterNet3 backend; `nnnoiseless` 0.5.2 (BSD-3-Clause) is RNNoise. Considered
and not used: `deep-filter-rt` 0.2.0 (tract-based port, heavier), `hush-vani` 0.1.2 (own weights, unknown provenance).
`dfn3_rs` is a young third-party crate: pinned, listed in `THIRD_PARTY_NOTICES.md`, and `deep-filter-rt` is the fallback.

**Design**: one switchable bank with **constant 30 ms latency in every mode** (DFN3's algorithmic delay), so toggling never
shifts timing and A/B tests are fair. `bypass` = DFN3 at 0 dB attenuation limit (exactly the delayed input, no neural work);
`dfn3` = limit 100 dB; the limit is ramped over 20 ms by `dfn3_rs` (click free). `rnnoise` is a separate path aligned by a
delay line and blended with a 20 ms cross-fade; it only runs while selected or fading. `off` = no bank, latency 0.
API: `PyEngine(mode=...)`, `set_mode()`, `mode()`, offline `core.enhance(samples, mode)` (same code, delay-compensated).

Unit tests (14 Rust tests pass): bypass is the input delayed by exactly 1440 samples; RNNoise's own delay measured by
cross-correlation = 479 samples (constant 480) and the aligned path 1439 (target 1440); all modes stay finite and switching
modes has no sample-to-sample jump above 1.0; DFN3 removes stationary noise.

**Offline evaluation** (`tools/eval_enhancers.py`; 12 s of synthetic Windows-SAPI speech + synthetic noises; SI-SDR in dB
against the clean target; pause = level change in the pauses of the speech). Synthetic material: a sanity check, not a listening test.

| noise (SNR) | bypass | RNNoise | DFN3 | pause dB RNNoise / DFN3 |
|---|---|---|---|---|
| white 0 / 5 / 10 | -1.3 / 3.7 / 8.7 | 7.6 / 9.9 / 10.9 | **12.2 / 13.4 / 15.4** | -11.5 / **-45.0** (0 dB) |
| pink 0 / 5 / 10 | -1.3 / 3.7 / 8.7 | 5.5 / 8.3 / 10.0 | **9.1 / 10.7 / 12.1** | -21 / -33 (0 dB) |
| keyboard clicks 0 / 5 / 10 | -1.3 / 3.7 / 8.7 | **5.6 / 8.5 / 10.3** | 3.8 / 6.0 / 6.8 | -9.6 / -7.4 |
| second voice 0 / 5 / 10 | -0.7 / 4.0 / 8.9 | -1.4 / 3.2 / 7.1 | -3.9 / 1.6 / 5.6 | -0.5 / -2.8 |

* DFN3 wins on stationary noise; RNNoise wins on keyboard clicks (and both do little on them: -6...-10 dB in the pauses).
* **Neither removes an interfering voice, and DFN3 slightly worsens SI-SDR there at every SNR**: this is the Phase 2 baseline.
* Distortion of **clean** synthetic speech: SI-SDR 11.8 dB (RNNoise), 8.7 dB (DFN3), i.e. noticeable change; the SAPI voice is
  not representative, to be checked on real recordings.
* **Cost**: RNNoise 0.055 ms, DFN3 0.124 ms per 10 ms frame (RTF 0.0055 / 0.0124, ~1.2% of one core), init about 1 ms.

**Live engine, Zone Vibe mic, mode cycle bypass -> dfn3 -> rnnoise -> dfn3 every 5 s (32 s)**: internal latency 32.7 ms
(resampler 2.7 + bank 30) in every mode; per-frame time ~4 us in bypass, 100-190 us average with an enhancer (max 3.7 ms: the
first DFN3 frame after a switch); 3 underruns in 32 s, all at mode switches.

**Bug found while testing (engine, not enhancers): device starvation turned into latency.** Whenever the device buffer ran
dry it played silence while the ring kept filling, so the effective consumption fell below nominal (15 starvations in 22 s
~ 0.7%), the drift controller saturated at -5000 ppm, the ring trough climbed to 49 ms and frames were dropped. Fix: the
renderer now reports how much real time passed unplayed and the engine **skips that much audio** (`on_starved`, never below
one frame of reserve; `starve_skipped_ms` in the stats). Same test afterwards: drift +40...+1500 ppm, trough 5-25 ms,
**0 dropped frames**, 232 ms skipped in 32 s (0.7%).

**Acoustic latency afterwards** (Zone Vibe mic, laptop-speaker clicks, mic capture timestamp -> CABLE Output callback,
12/12 paired in each run): `off` **99.0 / 99.3 ms** (min 91-96, max 102-103); `bypass` (= every enhancer mode) **145.1 /
123.6 ms**, about +35 ms on average (30 ms bank + trough variation). Excludes the Bluetooth transport; the PortAudio monitor
standing in for the app accounts for ~20 ms. Clicks are noise to rnnoise/dfn3, so latency is measured in bypass (same delay).

### R3 on the Bluetooth headset (Zone Vibe 100 mic + laptop speakers, Rust engine; 2026-11-25, AC power)

The headset was connected for this part (the laptop mic array stayed silent, probably a hardware mute).
* **Native endpoint**: `Headset (Zone Vibe 100)`, 16 kHz mono float32, engine period default **160 f / min 160 f** (10 ms).
  IAudioClient3 low-latency initialisation **works** on the HFP endpoint (the earlier activation errors came from
  endpoints that were not connected), but its minimum period is the 10 ms default: no sub-10 ms capture over Bluetooth.
  The fallback-to-default-period path was therefore not exercised.
* **Capture**: ~100 packets/s, 0 stalls, 1-5 discontinuities per run, **capture age avg 0.2-0.3 ms** (max 3.7-40 ms).
* **Drift**: the HFP microphone clock is far from CABLE's and **varies**: -194...-1098 ppm in one run, -4347 / -2422 /
  -1040 ppm in the acoustic runs. The original +-1000 ppm clamp saturated (ring trough 38 -> 51 ms, frames dropped); the
  range is now +-5000 ppm (0.5%, about 9 cents), with a new unit test for 1800 ppm. The controller is slow on such a
  large and moving offset: the ring trough sat at 30-43 ms instead of the 20 ms target in the acoustic runs.
* **Acoustic latency** (laptop speaker click -> mic capture timestamp -> `CABLE Output` callback), 12 clicks per run,
  **12/12 paired in each run**:

| Run | median | min..max | ring trough | drift | render starved | dropped |
|---|---|---|---|---|---|---|
| 1 | 131.6 ms | 97.8..145.4 | 43.2 ms | -4347 ppm | 7 | 4 |
| 2 | 123.2 ms | 113.0..130.6 | 34.2 ms | -2422 ppm | 7 | 0 |
| 3 | 112.8 ms | 97.1..138.1 | 30.8 ms | -1040 ppm | 3 | 0 |

  So about **113-132 ms (mean of medians ~123 ms)** from the sound at the mic (driver timestamp) to an app capturing
  CABLE Output (a PortAudio stream stands in for the app, ~20 ms of that). It follows the ring trough. **It does not include
  the Bluetooth transport before the PC** (radio + codec, typically tens of ms; the driver timestamp is not known to
  include it), so mouth-to-app is higher. For comparison the Python/PortAudio engine measured 159 ms with REF-mic
  differencing (not the same definition, so only indicative).
* Detector notes: voices around the PC broke the first thresholds; the first-difference detector with a rolling noise
  floor and a window after each played click works. The monitor floor had to be lowered because 16->48 kHz upsampling
  shrinks sample-to-sample jumps by ~3.
* Remaining: drift convergence for Bluetooth, laptop mic as an independent reference to measure the Bluetooth transport.

### Render-gap investigation (`tools/gap_probe.py`, 2026-11-25; silent, on battery, Best power efficiency)

Question: where do the residual 7-54 ms pauses between render events come from? Interval distributions (20-30 s each):

| Scenario | p50 | p99 | p99.9 | max | late by >5/>10/>20 ms |
|---|---|---|---|---|---|
| bare timer thread 2 ms, **normal priority** | 2.45 | 5.22 | 11.6 | **87.6** | 24/6/2 |
| bare timer thread 2 ms, **MMCSS** | 2.50 | 3.64 | 5.8 | 10.7 | 2/0/0 |
| bare timer + 2 busy cores, MMCSS | 2.52 | 3.28 | 5.3 | 10.2 | 2/0/0 |
| render CABLE Input (128 f), MMCSS (3 runs) | 1.8 | 3.6 | 4.0-4.1 | 9.5-17.3 | 1-5 / 0-2 / 0 |
| render CABLE Input, **no** MMCSS | 1.80 | 3.70 | 5.1 | 17.0 | 7/4/0 |
| render only + PortAudio monitor | 1.84 | 3.85 | 11.3 | 17.7 | 17/8/0 |
| full engine + source (+/- worker MMCSS, +/- monitor) | 1.8 | 3.6-3.7 | 4.4-10 | 12-24 | 4-15 / 1-6 / 0-2 |
| Realtek speakers (silence), 480 f period | 10.0 | 10.9 | 18.2 | 36.5 | n/a (different endpoint) |
| period 128 f / 240 f / 480 f, 30 s, 2 reps | | | | 26.3, 14.9 / 11.6, 25.7 / 21.8, 54.1 | starved 1,1 / 0,2 / 0,1 |

Findings:
* **MMCSS is essential**: a normal-priority thread on this laptop has pauses up to 88 ms, an MMCSS one at most ~11 ms.
  Every real-time thread (capture, process, render, and any helper) must be MMCSS-boosted.
* **Not CPU idle states** (two busy cores change nothing), **not the monitor stream, not the worker boost, not the render
  period** (128/240/480 f all show ~0-2 device starvations per 30 s).
* What remains is a **sporadic OS-level tail**: p99.9 of 4-11 ms and an outlier of 12-54 ms roughly once per 20-30 s in every
  configuration, including a bare MMCSS timer thread with no audio. The device buffer at 128 f (280 frames = 5.8 ms)
  cannot absorb the outliers, so about one micro-dropout per 30 s remains. Period 128 f stays the choice (lowest latency;
  larger periods did not reduce starvation measurably).
* Unidentified source. Candidates to isolate next: DPC/ISR latency of some driver (Krisp and other virtual audio devices,
  Intel audio/Bluetooth), background services, battery-mode scheduling. A Windows Performance Recorder trace or
  LatencyMon-style DPC analysis would tell; added to the TODO.

### ETW trace of the render gaps (WPR GeneralProfile + Audio, 80 s, 986 MB; 2026-11-25)

Recorded by the user from an elevated shell with `tools/etw_audio_trace.ps1` while the silent workload ran (30 s,
`eng_p128`; outliers in that run: 8.6, 12.0, 11.8, 15.3, 14.5, 9.1, 8.5 ms). The `.etl` and extracts stay in `data/trace/`
(git-ignored: a system-wide trace lists process names, command lines and paths).

`xperf -a dpcisr` over the whole trace: of 23 682 DPCs, **the longest bucket is 2-4 ms with a single DPC; the only module with DPCs
above 1 ms is `ACPI.sys`** (10 in 1-2 ms, 1 in 2-4 ms). No long ISRs. Conclusion: **driver DPC/ISR latency does not explain the
8-15 ms pauses** (Krisp, Intel audio, Bluetooth, graphics drivers all stay below 1 ms).
**Scheduling analysis** (`tools/analyze_etw_sched.py`; 11 226 `GetBuffer` calls of the render thread, 8 gaps above 8 ms):
* **Our render thread is not the problem.** Ready -> running: p50 46 us, p99 267 us, p99.9 0.93 ms, max 2.05 ms, never
  above 5 ms. The MMCSS boost works.
* **The long gaps are the wait for the engine's signal**: in 7 of 8 outliers the render thread was readied by `audiodg.exe`
  (thread 42692) 8.4-15.2 ms after its previous `ReleaseBuffer`, and ran immediately. (The 8th: our thread ran 9.5 ms before
  calling `GetBuffer`, a real stall, 1 case.)
* **audiodg itself is woken late.** It is readied from a DPC on an idle CPU (timer driven), and once readied it runs in
  p50 68 us, p99 208 us, max 3.3 ms. Of 7 audiodg wake-up intervals above 8 ms, **3 are 15.5-16.4 ms (about one
  15.625 ms system tick)** and 4 are 8.8-12.9 ms, the ones at ~8.07 s coinciding with **bursts of `ACPI.sys` DPCs of
  1-2 ms** (9 DPCs >= 150 us in one window; this laptop's embedded-controller/battery polling).
* So there are two mechanisms: timer expirations that slip to the slow tick (coalescing/efficiency on battery), and ACPI
  DPC bursts. Neither is in our process.

**Mitigation test (silent, 3 x 30 s per arm)**: requesting a 0.5 ms timer resolution for our process
(`NtSetTimerResolution`; the system stayed at 1.00 ms) gave max gap 8.9 / 8.7 / 16.6 ms against 17.6 / 21.8 / 17.2 ms
without it: better in 2 of 3 repetitions, worse in the third. **Inconclusive**, not adopted.

Consequences for the project:
* The residual ~1 micro-dropout per 30 s is caused upstream of our process (audio engine timer), at least on this
  battery-powered HP laptop. The Realtek endpoint (hardware, 10 ms period) showed an outlier of 36 ms in the earlier
  probe, so it is **not specific to VB-Cable**: this weakens the argument that a custom driver would fix it.
* Offer a "stable" setting (larger device buffer: period 240-480 f, +6-30 ms latency) next to the low-latency default.
* Still open: repeat on AC power to see whether the ACPI DPC bursts and the slow-tick slips disappear.

### Same silent checks on AC power (2026-11-25, 17:10; battery 27%, overlay Best performance, timer 1 ms)

`tools/power_state_gap_check.ps1`, 3 x 30 s per scenario; log in `data/trace/ac_gap_check.log` (git-ignored).

| Scenario (AC) | max gap | later than nominal +5/+10/+20 ms | device starvation |
|---|---|---|---|
| bare timer 2 ms, MMCSS (3 runs) | 3.2 / 5.3 / 5.4 ms | 0/0/0 in every run | n/a |
| render CABLE Input 128 f (first batch) | 23.3 / 9.8 / 17.1 ms | 5/4/1, 2/0/0, 5/4/0 | n/a |
| full engine + source + monitor | **25.8 / 31.5 / 29.4 ms** | 9/5/1, 7/4/1, 4/2/2 | **6 / 6 / 3**, dropped frames 2 / 0 / 1 |
| render Realtek speakers (10 ms period) | 16.9 / 11.4 / 12.6 ms, i.e. +6.9 / +1.4 / +2.6 over nominal | 2/0/0, 0/0/0, 0/0/0 | n/a |
| render CABLE Input 128 f (second batch) | 14.9 / 20.8 / 16.3 ms | 6/3/0, 15/9/0, 7/2/0 | n/a |

Reading:
* **AC fixes the OS timer/scheduler side**: the bare MMCSS timer thread went from max 10.7 ms (battery) to 3-5 ms.
* **It does not fix the audio path**: CABLE render gaps are as bad or worse (max 15-31 ms), and the full engine saw 3-6
  device starvations per 30 s.
* **The hardware endpoint is clean on AC** (delays at most +6.9 ms over its 10 ms period), while CABLE at 128 f keeps
  outliers of +7...+29 ms (batches of 3 runs: 2-15 events later than +5 ms per 30 s, run to run).
* **Second virtual endpoint (Steam Streaming Speakers, 10 ms period), 3 x 30 s on AC:** max 14.2 / 16.5 / 20.0 ms, i.e.
  +4.2 / +6.5 / +10 ms over nominal, 0 / 1 / 1 events later than +5 ms, alongside CABLE max 17.0 / 28.3 / 9.1 ms in the same
  session. So a different virtual device also shows rare slips; CABLE only gets more of them because at 128 f the engine
  runs five times more cycles (and a 15 ms slip is 7 periods long instead of 1.5).
* **Revised conclusion (the "VB-Cable-specific" reading I wrote first was too strong):** the evidence that the jitter is
  *specific to VB-Cable* is weak. What is supported: the pacing of these endpoints is a kernel timer (see below), it slips
  by 8-30 ms a few times per minute on this laptop, and the 128 f low-latency setting is the most exposed.

**Who wakes audiodg (kernel stacks of `ReadyThread` events, windows around the 3 longest outliers + one normal window):**
* Normal operation: the `audiodg.exe` thread that signals our event is woken about every 2 ms **in DPC context on an idle
  CPU with a stack that contains only `ntoskrnl.exe`**: a kernel timer expiration, not a hardware interrupt and not a
  callback inside the VB-Cable driver.
* In the outlier windows there is **no wake-up in between**: 2 wake-ups in a 17 ms window instead of ~8, so the periodic
  timer simply did not fire for ~15-16 ms (about one 15.625 ms tick).
* A second kind of wake-up comes from another `audiodg.exe` thread with the stack `ntoskrnl > portcls.sys > ks.sys >
  vbaudio_cable64_win10.sys`: the VB-Cable driver is part of the data path, but the pacing timer itself is not shown to be VB's.
* The trace has only plain `DPC` events (22 744, no `TimerDPC` records), so the owner of the timer is not identified.
  A new trace with explicit kernel flags and stack walking on timer events would be needed (needs an elevated shell).

### A/B power-mode test (2026-11-25, silent; laptop on battery both times)

A = current state (overlay Best power efficiency, `961cc777…`), B = Best performance (`ded574b5…`), switched with
`PowerSetActiveOverlayScheme` for the test and restored afterwards (verified: restored to `961cc777…`).
Same session, trough target 20 ms, 15 s settle, 12 clicks per run. Rust engine: 3 runs per mode; Python engine: 1 run per mode.

| | Rust A (efficiency) | Rust B (performance) | Python A | Python B |
|---|---|---|---|---|
| ring underruns | 0 / 0 / 0 | 0 / 0 / 0 | **15** | 0 |
| median engine/pipeline input -> CABLE Output | 110.2 / 105.2 / 103.0 ms | 97.2 / 97.2 / 93.4 ms | **139.0 ms** | 103.0 ms |
| render-event gaps >10 ms (max) | 2, 1, 3 (15.9, 11.5, 15.2 ms) | 1, 1, 0 (21.6, 17.6, 7.0 ms) | 4 (26.9 ms) | 1 (18.8 ms) |
| device starvation events | 1, 1, 6 | 2, 1, 2 | 4 | 1 |
| drift controller | up to -1000 ppm in 2 of 3 | one run at -966 | **-1000 ppm, fill 66 -> 90 ms** | -183 / -231 ppm, fill 19 -> 25 ms |

Reading (small sample, indicative):
* Power saving matters a lot for the **Python** engine (15 underruns and 139 ms on battery-efficiency, 0 and 103 ms on
  Best performance) and moderately for the **Rust** engine (about -10 ms median, never an underrun in either mode).
  So the Rust core is the one that stays robust in the situation users actually have (laptop on battery).
* It also means my earlier statement that Python "stalls on an idle machine" was really "stalls under battery
  power-saving"; with Best performance the Python pipeline looked acceptable in this single run.
* Render-event gaps of 7-22 ms and 1-6 device starvations per 25 s remain **in both modes**: not a power-saving effect.
  Likely the audio engine / driver stack (audiodg, Krisp and other virtual devices installed on this PC, Intel audio):
  to be isolated separately.
* The Rust drift controller still touches its +-1000 ppm clamp in some runs (test source clock vs CABLE clock).

### Power state of the test machine (read-only check, 2026-11-25)

On battery (49%, `BatteryStatus` 1). Power scheme `HP Optimized (Modern Standby)`; Windows power-mode overlay on DC =
`961cc777-2547-4f9d-8174-7d86181b8a7a` (Best power efficiency), on AC = `ded574b5-45a0-4f42-8737-46345c09c238` (Best
performance). Processor min state 5%, max 100%. System timer resolution 1 ms. Background load about 21% (chrome,
claude, Task Manager). **All Python/Rust latency and gap measurements above were taken in this state**, so the 14-55 ms
scheduling gaps are probably power-saving jitter (efficiency cores, timer coalescing), not meeting load: the meeting
was in person. Open: repeat on AC or with 'Best performance' and compare gap histograms.

### Rust core R1 + R2 (2026-11-25; silent tests only; laptop ON BATTERY in 'Best power efficiency' mode; the meeting was in person, so the CPU was not shared)

**R1** (`ring.rs`, `drift.rs`, `resample.rs`; 8 `cargo test`s pass): lock-free SPSC ring (also tested producer/consumer
on two threads over 200 000 samples), PI drift controller (converges on 300 ppm and on 540 ppm from a bad start: the
windup regression from the Python pipeline), `rubato` 5.1 sinc resampler 16 -> 48 kHz: delay + cushion 2.67 ms,
SNR at 6 kHz 63.4 dB (libsamplerate `sinc_fastest` had 95.6 dB; 63 dB is ample for speech).

**R2** (`render.rs`, `engine.rs`, `winutil.rs`, PyO3 `PyEngine`): IAudioClient3 event-driven render to CABLE Input in its
own thread (period 128 f, device buffer 280 f, MMCSS), process thread (resample + passthrough + drift on the ring
trough), built-in paced test source that fires clicks and timestamps them on the QPC clock (shared with Python's
`perf_counter`). Run with `cleanmymic latency --input "Microphone Array" --rate 16000 --silent --engine rust`.

Findings (silent, trough target 20 ms, settle 20 s, 12 clicks per run):

| Change | Effect |
|---|---|
| First version | ring underruns 2-18 per run, fill up to 322 ms after a producer stall, 117-163 ms |
| MMCSS on the **test source** thread (it stands in for the real capture thread) | removes most fake underruns |
| High-water mark (drop incoming frames above target + 40 ms) | no more persistent backlog: after a stall the backlog would stay as latency for minutes (drift limited to ~1 ms/s) |
| MMCSS on the **process** thread too (no GIL in Rust, unlike Python) | **0 ring underruns in 4/4 runs**, min fill 12-20 ms |
| Device queue 3/5/7 periods | no effect: the device buffer is only 280 frames, the queue is capped there |

Final configuration, 6 runs: **0 ring underruns, 0 dropped frames, no render gap above 30 ms (max 12-26 ms), engine
input -> CABLE Output median 97-113 ms** (best 90 ms). Device-side starvation (device buffer empty at an event) is still
1-5 per 25 s; it follows render-event gaps of 14-26 ms that most likely come from OS scheduling under battery power-saving (see 'Power state' below); not yet verified by an A/B test.
Per-frame processing: 0.1 us average (passthrough).

Honest comparison with the Python engine: **latency is about the same at equal ring target (Python best 99 ms, Rust
90-113 ms)**; the gain is robustness: Python showed 27-55 ms stalls and ring underruns, Rust shows none at a 20 ms trough.
Lower trough targets (10 ms) and all numbers on AC power / 'Best performance' still have to be measured.
The ~66 ms floor between "render hand-over" and the monitor callback (CABLE + PortAudio monitor capture) is outside the engine.

### Rust core R0 (2026-11-25)

Installed `Rustlang.Rustup` 1.29.3 through winget (per user, no admin): `rustc 1.100.0` stable, `x86_64-pc-windows-msvc`;
the existing Visual Studio 18 Professional + Windows SDK 10.0.26100 provide the MSVC linker.
`crates/cleanmymic_core` (PyO3 0.30, abi3-py311, release build 39 s) builds with
`maturin develop --uv -m crates/cleanmymic_core/Cargo.toml --release` and imports from the project venv:
`cleanmymic_core.version() == "0.0.1"`, `sum_squares([1,2,3]) == 14.0`. **R0 accepted.**
Build note: `maturin --uv` needs `uv.exe` on PATH; with the pip-installed uv it lives in
`%APPDATA%\Python\Python312\Scripts`, and cargo in `%USERPROFILE%\.cargo\bin` (new terminals pick the latter up).

### IAudioClient3 output integrated (`src/cleanmymic/wasapi.py`, 2026-11-25; silent tests only)

`Pipeline(output_api="wasapi3")` is now the default (PortAudio stays as automatic fallback). The render loop runs in
its own thread (event-driven, 128-frame period, device buffer topped up to 3 periods). The drift controller now
regulates the *trough* of `ring_out` (its fill just before the worker writes the next frame) instead of the mean.

Findings while integrating (all measured, silent injection tests only):

| Finding | Evidence |
|---|---|
| Raw renderer, no pipeline: correct real-time rate | 47 974 samples/s, 1-3 starvations per 10 s (queue 2-4 periods) |
| `sys.setswitchinterval(0.0005)` (my "optimization") **hurt badly**: GIL convoy | render-event gaps up to 66 ms, consumption 43-45 k/s; with the default 5 ms: gaps 7-15 ms, 47.7-47.9 k/s. Removed |
| MMCSS/priority boost on the **worker** thread too hurts | 3 runs each: with boost max gap 26-36 ms, 3-4 starvations; without 14-16 ms, 0-2. Boost kept only on the render thread |
| Writing a fixed 128 frames per event under-feeds the device | consumption 40.7 k/s; fixed by topping the device buffer up to a target level |
| Drift controller windup: parked at its +-1000 ppm clamp | conditional integration + integral limit 0.9 x range. The CABLE clock runs about 540 ppm slow vs QPC (47 974/48 000) |
| Priming must be target + 1 frame, otherwise the trough starts at ~0 | start-up underruns |

Silent latency, pipeline input -> CABLE Output capture callback, 16 kHz input, trough target 20 ms, 30 s settle:

| Run | ring_out fill start/end | ring underruns | render gaps (max) | median |
|---|---|---|---|---|
| 2 (clean) | 32/25 ms | 0 | 14.8 ms, 0 starved | **99.2 ms** |
| 3 | 21/49 ms | 10 (a 27 ms worker stall) | 14.1 ms | 117.4 ms |
| 1 | 133/166 ms | 6 | 55 ms, 7 starved | 252 ms (system under load) |

Best case about **99 ms** versus ~125 ms with PortAudio output (-25 ms, in line with the spike). But the runs were taken
with the laptop on battery in 'Best power efficiency' mode and show occasional **27-55 ms stalls of Python threads**
(worker or render): either the buffer has to absorb them (trough >= 50 ms, i.e. back to ~130 ms) or the real-time path
has to leave Python. Needs an A/B test on AC power / 'Best performance' before concluding.

### Spike: is VB-Cable the latency bottleneck? (IAudioClient3, 2026-11-25)

Tools: `tools/spike_engine_period.py` (reads GetSharedModeEnginePeriod per endpoint) and
`tools/spike_ac3_baseline.py` (digital click through a hand-written IAudioClient3 render loop into CABLE Input,
read back from CABLE Output). Both run with throw-away deps: `uv run --with comtypes --with pycaw ...`.

Shared-mode engine periods (48 kHz mix format):

| Endpoint | default | minimum |
|---|---|---|
| CABLE Input (render), CABLE In 16ch | 10 ms | **2.7 ms (128 frames)** |
| CABLE Output (capture) | 10 ms | **10 ms (fixed)** |
| Realtek speakers | 10 ms | 10 ms (fixed) |
| Laptop mic array | 10 ms | 2 ms |
| Zone Vibe 100 endpoints | activation failed (not probed) | - |

Digital click baseline (render hand-over -> capture callback on CABLE Output, 10/10 clicks heard in every row):

| Render path | median |
|---|---|
| PortAudio WASAPI shared (earlier measurement) | 95-107 ms |
| IAudioClient3, period 480 f (10 ms) | 106.8 ms (reproduces PortAudio: the code path is sound) |
| IAudioClient3, period 240 f (5 ms) | 78.1 ms |
| IAudioClient3, period **128 f (2.7 ms)** | **71.9 ms** (64-79) |

Conclusion: **VB-Cable's render side is not the bottleneck; PortAudio's fixed ~22 ms (1056-frame) shared buffer is.**
Writing our own IAudioClient3 output saves ~35 ms with no new driver. The capture side of the cable is fixed at 10 ms
by VB-Cable, so a custom driver could only recover a few ms there (Meet/Chrome would also have to ask for low-latency
capture, which they normally do not). A custom kernel driver is therefore not justified; the remaining ~70 ms is mostly
the capture stream used by the monitor (PortAudio, 22 ms buffer) + engine periods + cable internals.

## M0 – device probing (2026-11-25)

Machine: i7-1355U, Windows 11, Python 3.12.5, sounddevice 0.5.6 (PortAudio WASAPI, shared mode).

| Device | PortAudio default | Opened at | Notes |
|---|---|---|---|
| Headset (Zone Vibe 100) – Bluetooth HFP | 16000 Hz | **16000 Hz, 1 ch** (confirmed at stream open) | Wideband stream. Whether the *content* is real mSBC wideband or upsampled CVSD is **not yet decided**: the automated run captured no speech (peak -67 dBFS). |
| Microphone Array (Intel Smart Sound) | 48000 Hz | 48000 Hz, 1 ch | Registry hint: 48000 Hz x2 |

### Zone Vibe 100 with speech (user-run, 6 s)
Stream 16000 Hz mono, peak -8.5 dBFS, 4-8 kHz band at -24.9 dB re 0.1-4 kHz, 99% rolloff 3453 Hz.
**Conclusion: real wideband speech (mSBC-class), not upsampled 8 kHz CVSD.** Genuine 8 kHz content would
leave nothing above 4 kHz; here the 4-8 kHz band sits ~25 dB below the speech band, typical of fricatives,
and ~40 dB above the silent noise floor measured earlier (-67 dBFS peak). The Phase 1 design therefore
assumes 16 kHz mono input, upsampled to 48 kHz for the model (the rate is still read at runtime, never assumed).
Caveat: this is one run on this PC/headset pairing; Windows can renegotiate to 8 kHz (e.g. after interference).

Open: probe the USB mic (Insta360 Wave) once it is connected. Registry hint for the Zone Vibe endpoint is `n/a`
(PortAudio name does not map to the registry endpoint name), so the stream-open measurement is the source of truth.


## Soak with a real Meet call, first (short) run - 355 s, DFN3, Zone Vibe, AC, partial
Run stopped by the user after ~6 min (log: `data/soak/soak_1795679426.csv`). Subjective: a person talking next to the user was not
heard back in the headphones (good); switching Meet to the headset's own microphone let some of that voice through (so the
filter is effective); the remote participant heard the user's voice "a bit robotic" for about 1 s now and then.
- CPU 2-8% of a core, RSS 52 MB flat, frame avg ~0.2 ms (max 3 ms), skipped audio 3.5 ms, dropped frames 0.
- 100-260 s: drift controller swung between about -3200 and +1750 ppm and the ring trough between 52 ms and 2.4 ms
  (BT microphone delivering irregularly); underruns at t=125 s and 145 s match the "robotic" moments. Hypothesis (not proven):
  PI controller overshoot after an irregular capture burst. To check on the tap/CSV with a longer run.
- t=250 s: a ~1.3 s outage (12 stall waits, 3 discontinuities, +1291 underruns), then the level on CABLE Output fell to
  **exact digital zero (-180 dB) from t=260 s to the end (95 s)**. The capture thread kept running (the stall counter stops at
  14, so events kept arriving): the engine did not hang. Most likely the microphone then delivered silence (probably when Meet
  was switched to the headset's own microphone and the Bluetooth endpoint was taken over); the CSV had no silent-packet
  column, so this is **unconfirmed**. (An earlier version of this note called it a capture stall that never recovered: wrong.)
  The app's health check only looked at the packet counter, so it would not have caught this. Fix: it now also counts
  silence-flagged packets and reopens the microphone after 8 s of silence (30 s backoff, warning in the tray). `soak.py`
  now logs `cap_packets` / `cap_silent`; `soak.py` itself still has no auto-restart.- Ducking: monitor level stayed -45..-32 dB RMS during the call (no step down seen); not a controlled comparison.
- Pass criteria inconclusive: only 6 min of 60 were run; underruns were 3 outside the 1.3 s outage.


### Drift controller damping (found from the Meet soak above)
Analysis of the 100-260 s swings: the PI loop (plant = integrator) had natural frequency 0.098 rad/s and **damping 0.25**
(kp 1e-6, ki 2e-9): a burst of late Bluetooth audio (trough 52 ms) wound up the integral and the fill then undershot to
2.4 ms with a ~60 s period, which is where the underruns / one-second "robotic" voice came from. Retuned to kp 3.5e-6,
ki 1.5e-9 (damping ~1, settle ~50 s). Simulation (1800 ppm clock offset, +30 ms burst): lowest fill relative to target
-16.4 ms with the old gains vs **-2.6 ms** with the new ones, final error 0 in both
(`drift::tests::a_burst_of_late_audio_does_not_make_the_fill_undershoot`, which also asserts that the old gains still fail).
`drift.py` (Python reference engine) has the same constants. **Not yet verified on the real headset**: repeat the soak.

## Second soak (09:04-09:22, 1075 s, DFN3, Zone Vibe, AC), with the retuned drift controller
- Controller fixed: trough stayed 16-27 ms, **0 underruns**, ppm mostly within +-200 (excursions to -1500 for a few seconds).
  Capture healthy: 1 discontinuity, 0 stalls, 0 silence-flagged packets, 100 packets/s throughout.
- But **17 render starvation events in 18 min (about 1 per minute)**, 98.7 ms skipped in total (3-18 ms each): the device
  buffer (3 x 128 frames = 8 ms) ran empty because audiodg woke the render thread late (the known ~15 ms kernel-timer /
  ACPI DPC delays). Each is a 10-20 ms dropout followed by a skip-ahead: matches the "robotic, a scatti" reports at 09:19-09:20
  (starved 15 -> 16 at 09:19:20 and 16 -> 17 at 09:19:55). Candidate fix to test: deeper device queue
  (`queue_periods` 5-6, +5-8 ms latency) and/or a larger trough target.
- 09:21: the level on CABLE Output was exactly 0 (below the 16-bit floor of the monitor) from 09:21:15 on, with packets
  flowing and none flagged silent. Unknown whether the user was speaking (the mic idle level measured at 09:22 was -82 dBFS).
  Needs the new self-monitor + tap to tell "DFN3 gated the voice" from "nobody was speaking".
- New: `--monitor` / tray item "Hear myself in headphones" (second render stream on a 48 kHz headphone endpoint, never the cable).

## First listening test with the self-monitor (headphones, Zone Vibe mic 16 kHz, call in progress)
- DFN3 (limit 100 dB): voice slightly "crackly"; keyboard and noises not audible; pauses empty; the partner's voice in the room
  is still audible (expected: no voice removal yet) and a residual hiss while silent (most likely the Bluetooth link; the engine
  output in pauses was exactly zero in the soak, so it is not ours: unverified).
- RNNoise: voice "much better", but keyboard clicks and the partner's voice remain audible.
- So DFN3's artefacts, not the resampler or the monitor, are the likely cause of the crackle (RNNoise shares the 16->48 kHz
  resampler). Offline the same was seen: SI-SDR on clean synthetic speech 8.7 dB (DFN3) vs 11.8 dB (RNNoise).
- Response: DFN3 attenuation limit made adjustable live (`PyEngine.set_atten`, `atten_db` setting, tray menu "DeepFilterNet3
  strength": Full 100 / Strong 40 / Medium 25 / Light 12 dB). White noise through DFN3: 100 dB -> digital silence (-inf dB, a
  hard gate), 30 dB -> -30 dB, 12 dB -> -12 dB (cargo test). Hypothesis to check by ear: 25-40 dB keeps most of the noise
  removal with a more natural voice.

### Decision after the strength test (user, by ear)
With a limit below Full (100 dB) keyboard noise and the partner's voice come back, and the voice actually sounded better at
Full. So the tray strength menu and the mode menu were removed: the app is DeepFilterNet3 at Full only. RNNoise and the
attenuation limit stay in the core (`PyEngine(mode=...)`, `set_atten`, `--mode rnnoise`) for experiments and the offline
evaluation, but are not exposed in the UI. (The earlier "crackle" report was heard with the first build of the monitor; not
reproduced at Full: possibly the monitor path or a transient; unresolved.)

### The residual hiss was the headset's own sidetone (user finding, Logi Tune)
Zone Vibe 100 "Sidetone" was at 50%: the headset itself mixes its microphone into the earpiece (hardware path, nothing to do
with the PC, CleanMyMic or the virtual cable). Setting it to 0% removed the hiss. Consequence for the earlier listening
tests with "Hear myself in headphones": the user heard the **raw, unprocessed microphone at 50% on top of the processed
monitor**, so keyboard noise, the partner's voice and part of the "crackle" (two copies of the voice with different delays)
may have come from the sidetone, not from the filter. Those subjective results (strength levels, RNNoise vs DFN3, "voice
slightly different") must be repeated with sidetone at 0%. What the other party hears on Meet is unaffected by sidetone.

## Output stream sweep (silent test source into CABLE Input, 60 s per configuration, app running in parallel)
`tools/queue_sweep.py`. The device buffer is about 2.2 periods (128 -> 280 frames, 256 -> 562, 384 -> 844, 480 -> 1056), so
`queue_periods` above that only gets clamped (128 x 3 queued 5.8 ms, not 8).
| period x queue | queued ms | starved/min | skipped ms/min | events > 10 ms |
|---|---|---|---|---|
| 128 x 3 | 5.8 | 0 | 0 | 2 |
| 192 x 3 | 8.8 | 0 | 0 | 0 |
| 256 x 2 | 10.7 | 8 | 26.4 | 13 |
| 256 x 3 | 11.7 | 0 | 0 | 14 |
| 320 x 2 | 13.3 | 1 | 7.1 | 8 |
| 384 x 2 | 16.0 | 84 | 0 | 11 |
| 480 x 2 | 20.0 | 9 | 3.3 | n/a (period = 10 ms) |
The `starved` counter at 384 x 2 is high even in silence, with no microphone and no monitor (so it is not caused by the
self-monitor), while skipped (really lost) audio stays 0: the counter is not reliable for that configuration. A one-minute run
cannot rank configurations (real dropouts happen about once a minute): 10 minutes each would be needed.
Live in the app (DFN3, Zone Vibe, user in a test call): 128 x 3 about 1.5 starvations/min and ~7 ms/min skipped; 384 x 2
about 1.5 ms/min skipped and the user hears fewer glitches ("meno scatti, mi pare"). **Decision (user): keep 384 x 2**
(+10 ms of latency). Alternative if a readable counter is wanted: 256 x 3.

### Re-test with sidetone at 0% (user, ~10:05)
DFN3 at Full + self-monitor on + sidetone 0%, the partner in a call in the same room, the user not in a call: the user hears
**neither the partner nor the keyboard** in the monitor. So the earlier "keyboard and partner's voice still audible" reports
were the headset's sidetone (raw microphone at 50%). Caveats: subjective, one session, partner at a distance and speaking in
a normal voice; the offline test with a synthetic interferer still showed DFN3 does not remove a voice of similar level
close to the microphone, so Phase 2 stays relevant for loud or nearby voices.

### Self-monitor interference test (`tools/monitor_interference.py`, 384 x 2, silent source, 75 s per run, alternating)
| monitor | starved/min | skipped ms/min | events > 10 ms |
|---|---|---|---|
| off | 108 | 2.7 | 30 |
| on (headphones) | 96 | 6.3 | 25 |
| off | 111 | 4.5 | 24 |
| on (headphones) | 111 | 1.4 | 24 |
No difference between on and off: the self-monitor does not make the main output run dry more often. The high `starved` counter
at 384 x 2 is independent of it (it is also there without a monitor and without a microphone).

## Real call on Google Meet (feedback relayed over Discord chat), 10:30-11:00, DFN3 Full, Zone Vibe, 384 x 2 (log `%APPDATA%\CleanMyMic\cleanmymic.log`)
Colleague's feedback: the partner's voice is strongly attenuated but still audible; **when the user and the partner talk at
the same time the user's voice comes through "a scatti" ("it sounds like it is trying to mask hers")**; while only the user
talks it was fine.
Counters over the call (10:31 -> 11:02): ring underruns 0, capture stalls 0, silence packets 0, audio skipped 56 ms in total
(three events: 9, 10 and 37 ms), trough 19-22 ms, drift within +-360 ppm. So the stutter is **not** a buffer/dropout problem.
Two things to note:
- Call start (10:29:00 engine restart, 10:30 call start): about 90 s of unstable capture (64 capture stalls, 1130 underruns,
  drift 2700 ppm, trough down to 8.5 ms) - the Bluetooth headset switching to the hands-free profile when the call app opens
  the microphone. Same at the end (11:02: +13 stalls, +223 underruns). Not yet analysed or mitigated.
- The `starved` counter was ~0 for 10 minutes (10:30-10:40) and then ~80/min until the end with unchanged settings: it tracks
  system state, not audio quality (skipped audio stayed ~0).
Likely causes of the "a scatti with two voices": DFN3 switching between passing and suppressing as the two voices overlap
(expected: it is a noise model, not a speaker filter) and/or Meet's own processing (its noise cancellation setting, automatic gain control, echo cancellation) acting on top of ours
(Krisp was not active; the call was on Meet, not Discord). To check: Meet > Settings > Audio > noise cancellation Off, and repeat; then Phase 2 (speaker-aware gate) is the real fix for overlapping speech.


### Meet noise cancellation off (user test, call with the partner talking at the same time)
With Meet's own noise cancellation disabled the colleague still hears the user's voice "a scatti" when both talk. So Meet is not the
cause: the stutter comes from DFN3 on overlapping speech (a noise model, not a speaker filter). Not yet confirmed by an A/B
with the filter in bypass (would show clean voice with both talking, but also the partner's full voice).

## Phase 2 research (sub-agent, web pages only, nothing downloaded)
Goal: speaker-verification gate, CPU, enrolment by each user at first run, evaluation on public data.
- Best fits under 30 MB with official ONNX: **WeSpeaker CAM++** (voxceleb_CAM++.onnx, 29.3 MB, 512-d, 1.15 GFLOPs, EER 0.80% on
  VoxCeleb1-O) and ECAPA512 (24.9 MB, 192-d, EER 1.07%); ResNet34 (26.5 MB) costs 4x the FLOPs. SpeechBrain ECAPA (83 MB) and
  TitaNet-small (40 MB) are too big.
- **Weights licence unresolved**: HF card says Apache-2.0, the WeSpeaker docs say weights follow the training data's licence
  (VoxCeleb, CC BY 4.0 per the project, not confirmed). Do not redistribute the weights until settled; local evaluation is fine.
- The ONNX takes Kaldi fbank (80 mel, 25/10 ms, hamming, no dither, x32768, mean normalisation): to be reimplemented natively.
- No latency figure for 0.5-1 s windows: benchmark on the target CPU. No EER for short windows either.
- Data: LibriSpeech dev-clean 337 MB (CC BY 4.0, openslr.org/12); DEMAND 16 kHz zips ~80 MB each (licence conflict CC BY 4.0 vs
  CC BY-SA 3.0 on Zenodo, only used locally); Common Voice Italian access not verified.

## Phase 2, step 1: speaker embedding on short windows (WeSpeaker CAM++, LibriSpeech dev-clean, `tools/spk_eval.py`)
Downloaded (local only, `data/`): `voxceleb_CAM++.onnx` 29.3 MB, LibriSpeech dev-clean 337 MB (2703 utterances, 40 speakers),
DEMAND DLIVING 16 kHz 80 MB; optional deps `onnxruntime` 1.32 and `soundfile` (extra `phase2`). The Kaldi fbank front-end was
re-implemented in numpy (`src/cleanmymic/speaker.py`) and validated by the result itself: EER 0.7% with 4 s windows, in line
with the published 0.8% (VoxCeleb1-O). 40 speakers, enrolment 20 s of clean speech, 15 target + 15 non-target windows each.
| test window | clean EER | + DEMAND living-room noise 10 dB | 0 dB |
|---|---|---|---|
| 0.5 s | 8.0% | - | - |
| 1 s | **1.3%** | 2.5% | 5.6% |
| 2 s | 0.8% | 0.6% | 2.1% |
| 4 s | 0.7% | - | - |
Cost per embedding (fbank + model, 1 thread, app running in parallel): 0.5 s 18 ms, **1 s 29 ms**, 2 s 56 ms, 4 s 107 ms. A gate
that re-evaluates a 1 s window every 250 ms would use about 12% of one core.
Two-voice mixtures (1 s window, user louder than the other voice, accept rate of the mixture at the EER threshold): other voice
-0 dB 43%, -6 dB 80%, -12 dB 94%, -20 dB 95% (2 s windows: 36 / 90 / 97 / 100%).
Meaning: a gate can tell "the enrolled user is speaking" from "someone else is speaking" with ~1-2% error on 1 s windows in
clean conditions and ~3-6% in noise, at a CPU cost that is acceptable. **But it decides per window, it does not separate
voices**: when both talk it keeps (or mutes) the whole mix. It would therefore stop the partner's voice leaking while the user
is silent, but it would NOT remove the stutter heard when both talk (that is DFN3 modulating its suppression on a two-voice
signal). Caveats: LibriSpeech is read, close-talk, studio-ish speech; far-field Bluetooth and real rooms will be worse;
enrolment on the real chain not tested.

## Attenuation-limit test for the choppy voice when two people talk (setup, 2026-11-26)

Hypothesis (not yet measured): at the full 100 dB limit DeepFilterNet3 gates hard and its gain pumps on a two-voice signal, which the
colleague hears as "a scatti". A lower limit (25-40 dB) still pushes the second voice and the noise far down but modulates less.
The knob is back as an advanced option: `python -m cleanmymic.launcher --atten-db 30` (or `atten_db` in settings.json, 0-100, default
100). Sidetone of the headset is now 0%, so the earlier contamination no longer applies.
Procedure: same call (Meet, colleague listening, partner talking nearby), alternate 100 / 40 / 25 dB for a few minutes each and ask the
colleague which one is least choppy while both talk and how much of the partner's voice is audible. Result: pending.

### Decision: attenuation limit 60 dB (2026-11-26)

Tried in real Meet calls with the colleague listening: 30 dB (call 16:02-16:07; the log shows one capture hiccup at 16:04, no audio skipped
on output), 45 dB, 60 dB. At 30 dB the partner's voice came through (expected: a lower limit leaves more of it). The user chose 60 dB as
the default (`atten_db` in settings, `--atten-db` on the launcher). The colleague's per-value impressions were not recorded in numbers,
so "less choppy at 60 than at 100" is the user's judgement, not a measurement. Re-check in a longer call; the earlier 100 dB setting is
still available with `--atten-db 100`.

## Phase 2, step 2: speaker gate built and tested offline (2026-11-26)

What was built: `src/cleanmymic/gate.py` + two hooks in the Rust engine (`crates/cleanmymic_core/src/gate.rs`): a 16 kHz analysis ring fed with
the enhanced audio *before* the gate gain (the embedder never hears its own gate) and a smoothed gain on the outgoing audio (80 ms closing,
15 ms opening, bit-exact passthrough when open). A Python thread embeds the last 1 s of *voiced* audio every 250 ms (about 30-60 ms of CPU
per decision, one thread) and a state machine (`GateLogic`) sets the gain: open by default; closes after 3 consecutive "not you" decisions
(0.75 s); reopens on a "you" score, on a level jump of 8 dB over the other voice, or after 0.8 s of silence; closed = -25 dB, not muted.
A low score on a window as loud as the user's usual level (enrolment level, tracked) does not count: the boom microphone makes the user much
louder than anybody else, and a mixed window of both talking must not close the gate. Fails open on any error. Off by default; needs
`onnxruntime` (`uv sync --extra phase2`), the model (`tools/fetch_speaker_model.py`) and a voiceprint recorded from the tray menu (30 s
of speech through the real chain; thresholds are calibrated from the user's own windows against the voiceprint; stored in
`%APPDATA%\CleanMyMic\voiceprint.npz`, deletable from the menu).

Offline evaluation, `tools/gate_eval.py` (LibriSpeech, 12 users, scenario user / other / user / other / both / user, pauses at digital zero,
other voice 12 dB below the user, clean). The smoother is not simulated. Effect of the level rule: false attenuation of the user 7.3% -> 2.2%.

| setting | user-only frames attenuated > 6 dB | of which within 1 s after the other voice | other-only attenuated >= 10 dB | mean attenuation of the other voice |
|---|---|---|---|---|
| ceiling 0.45, no level rule | 7.3% | 1.2% | 71% | 17.7 dB |
| ceiling 0.35, level rule, 3 hops (default) | 2.2% | 0.7% | 63% | 15.7 dB |
| ... 4 hops | 1.8% | 0.6% | 58% | 14.5 dB |
| ... quiet margin 8 dB | 1.9% | 0.6% | 56% | 14.0 dB |

Reading: the plan's G3 (at most 1% of the user's speech attenuated by more than 6 dB) is **not met** on this synthetic test (about 2%); G5
(median attenuation of the other voice >= 15 dB) is met only marginally (mean 15.7 dB). Overlapped speech is attenuated by about 1 dB on
average: as designed, the gate does not touch the moments when both talk. Not measured: far-field Bluetooth, a real room, DeepFilterNet3
in front of the embedder, a user who changes level or position. The real test is a call with the voiceprint recorded on the real chain.
Cost of the smoother check: native hooks verified (analysis ring is 16 kHz, same amplitude, ungated after the gain was lowered).

Two more settings of the same test (default gate, ceiling 0.35, 3 hops, quiet margin 5 dB):

| scenario | user-only frames attenuated > 6 dB | other-only attenuated >= 10 dB | mean attenuation of the other voice |
|---|---|---|---|
| other voice 6 dB below the user (closer to the microphone) | 1.8% | 38% | 9.5 dB |
| other voice 12 dB below, DEMAND living-room noise at 10 dB SNR (noise not removed first) | 4.0% | 89% | 22.2 dB |

Reading: a closer other voice is attenuated much less (9.5 dB), because the level rule refuses to close on a voice that is nearly as loud as the
user. With raw noise at 10 dB the gate acts more (both ways); that case is pessimistic for the user, since in the app the embedder sees the
DeepFilterNet3 output, not noise. Real-chain numbers are still needed.

### Gate in a real call: it closed on the user's own voice (2026-11-30, Meet, ~11:54-12:10, DFN3 + gate, quiet room)
The colleague heard the user "much quieter" around 12:00. Nobody else was in the room, so every one of the 40 closures in 16 minutes was a
false one (0.2-1.5 s each, in groups such as 11:57:48-11:58:26: closed with scores 0.26-0.29, reopened 1 s later with 0.44-0.46). Meet's own
noise cancellation was also on, a second possible cause that was not separated from this one. The stored voiceprint had close 0.35 /
open 0.42 (the ceiling), calibrated on a read-aloud enrolment; in conversation the user's own windows scored 0.13-0.33.
Change (cautious on purpose): ceiling 0.35 -> **0.22** (also applied at run time to a voiceprint recorded earlier, so no new enrolment is
needed; open = close + 0.07), **5** consecutive "not you" decisions to close instead of 3 (1.25 s), a voice must be **8 dB** below the user's
usual level instead of 5. The log now also prints, every 30 s, how many scores the gate saw, their median and 10th percentile and how many
times it closed, so the next call shows the real distribution of the user's own scores.
Offline (`tools/gate_eval.py`, LibriSpeech, 8 users, other voice 12 dB below the user, clean):

| setting | user-only frames attenuated > 6 dB | other-only attenuated >= 10 dB | mean attenuation of the other voice |
|---|---|---|---|
| ceiling 0.35, 3 hops, margin 5 dB (before) | 2.9% | 66% | 16.5 dB |
| ceiling 0.20, 6 hops, margin 5 dB | 2.7% | 47% | 11.9 dB |
| ceiling 0.22, 5 hops, margin 8 dB (now) | 2.7% | 50% | 12.4 dB |

Reading: the synthetic test cannot show the live problem (its user speaks like the enrolment, so false closures are the same before and
after); it only shows the price: another voice is attenuated by about 12 dB on average instead of 16.5 dB, and later (1.25 s). Whether the
user is no longer cut in real calls is not verified yet.
