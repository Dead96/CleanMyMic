# Test plan for the intensive session (needs the user at the PC)

Everything that could be checked remotely and silently is already in `docs/results.md`. This list is what needs a person,
real audio devices and a real call app. Commands are PowerShell from the repository root.

## 0. Before starting (5 min)
- [ ] PC on **AC** for the first runs, then **battery** (the earlier jitter findings differ between the two).
- [ ] Zone Vibe 100 connected; the laptop microphone array **un-muted** (it delivered digital silence yesterday: check the
      microphone-mute key/LED) so it can be the independent reference for Bluetooth latency.
- [ ] `uv run --with comtypes --with pycaw python -W ignore tools/default_devices.py`: the **default communications playback
      device was `CABLE Input`**. Decide whether to change it to the headphones (the app now warns about it). If it stays,
      Teams/Meet/Zoom set to "Default communications device" send the other participants' voices into your microphone.
- [ ] `uv run --with psutil python -W ignore tools/who_uses_cable_output.py`: know who reads CABLE Output.

## 1. Soak with a real call (60 min) - the main acceptance test
Start a real call (Meet/Teams/Discord with a colleague or a second device) with **CABLE Output** as the microphone and the
call app's own noise suppression off, then:
```powershell
uv run python tools/soak.py --minutes 60 --input "Zone Vibe" --mode dfn3 --monitor
```
Pass criteria (proposed, adjust after the first run): underruns <= 2/hour; render starvations <= 3/min; skipped audio <= 1% of
the time; dropped frames 0; capture stalls 0; CPU median <= 8% of one core (the logger itself adds some: also check the tray
app alone in Task Manager); memory growth < 5 MB/hour; and **the level on CABLE Output must not drop > 3 dB when the call starts**
(that would be Windows ducking: the engine opts out, but this is the real-world check; a synthetic communications stream did
not duck it).
- [ ] AC, DeepFilterNet3, 60 min   - [ ] battery, DeepFilterNet3, 30-60 min   - [ ] AC, `--cycle` (mode switches every minute)
- [ ] ask the colleague: did they hear dropouts, a robotic voice, echo of their own voice, level changes?

## 2. Listening tests on real voice (30 min)
Record a session (opt-in: it writes your voice to disk, only in the directory you give):
```powershell
uv run python -c "import cleanmymic_core as c, time; e=c.PyEngine(input='Zone Vibe', mode='bypass'); e.start(); print(e.tap_start('data/tap', 240)); time.sleep(240); e.tap_stop(); e.stop()"
```
Talk normally for 4 minutes with typical noises (keyboard, fan, TV, someone talking in the background). Then compare:
```powershell
uv run python tools/abx.py data/tap/tap_<n>_raw.wav data/tap/tap_<n>_out.wav --trials 10 --prefer --output "Zone Vibe"
```
(the `_out` file of a `bypass` session equals the raw one: to judge DeepFilterNet3 or RNNoise use a session recorded with
`mode='dfn3'` / `'rnnoise'`; in that case `_out` is the processed audio). Look for: artefacts on your own voice (the offline
test showed SI-SDR 8.7 dB on clean synthetic speech), loudness drop, keyboard clicks (RNNoise handled them better), the
other person's voice (neither removes it).
- [ ] DFN3 vs raw  - [ ] RNNoise vs raw  - [ ] decide the default mode; decide whether to add an attenuation limit / dry-wet slider.

## 3. Latency work (30 min)
- [ ] Trough target sweep with 10-minute soaks at `--target-ms 10`, `12`, `20`: take the lowest value with starvations
      <= 3/min and no dropped frames. (Expected gain 8-10 ms; the skip-ahead after starvation makes it safer than before.)
- [ ] Bluetooth transport latency: laptop mic as reference timeline (clicks from the speakers, `cleanmymic latency` style test
      comparing the laptop-mic timestamp with the headset-mic timestamp).
- [ ] Re-measure mic timestamp -> CABLE Output in modes `off` and `bypass` (yesterday: ~99 ms and ~124-145 ms).

## 4. Installer (45 min)
- [ ] Install Inno Setup 6 (`winget install JRSoftware.InnoSetup`), build: PyInstaller, then `ISCC packaging\installer.iss`.
- [ ] Install on a clean Windows (Windows Sandbox or a VM) **without VB-Cable**: the missing-driver message appears; install
      VB-Cable; the app connects by itself.
- [ ] SmartScreen warning (unsigned), "Start with Windows" task, uninstall (settings kept in `%APPDATA%\CleanMyMic`).
- [ ] Look at the tray icon and menu (nobody has seen them yet): glyph orientation, colours, menu items, warning line, hotkey.

## 5. Decisions after the session
- [ ] Default mode and defaults for target_ms / attenuation limit.
- [ ] Phase 2 start: speaker-verification gate on CPU (enrolment 30 s, needs the second voice with consent).
- [ ] First public release: name check ("CleanMyMac"), GitHub workflow run, code signing options.
