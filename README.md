# CleanMyMic

Real-time, local microphone cleanup for Windows 11: removes background noise (DeepFilterNet3 or RNNoise) before your voice
reaches Meet / Teams / Discord. Removing other people's voices is planned (Phase 2).

How it works: physical mic → CleanMyMic (native Rust engine) → VB-Audio Virtual Cable → your call app uses
**CABLE Output** as its microphone. Everything runs locally on the CPU (about 1% of one core); no telemetry.

> Status: working prototype (command line + tray icon) with an installer that builds locally (the CI job that publishes it on a tag
> has not run yet; release notes draft: `docs/release-notes-0.1.0.md`; how to contribute: `CONTRIBUTING.md`). Measured on one Windows 11 laptop with a
> Bluetooth headset: about 100 ms from the microphone's capture timestamp to an app reading CABLE Output with the filter
> off, +30 ms with a filter mode on (the Bluetooth transport before the PC is not included). See `docs/results.md`.

## Requirements
- Windows 11, Python 3.11+, [uv](https://docs.astral.sh/uv/), a Rust toolchain (stable) with the MSVC build tools
- [VB-Audio Virtual Cable](https://vb-audio.com/Cable/) (donationware: free for personal use, a license is required for
  professional/company use). It is **not** bundled with this project.

## Build and run
```powershell
uv sync
uv run maturin develop --uv -m crates/cleanmymic_core/Cargo.toml --release

uv run cleanmymic devices --native                         # endpoints with formats and engine periods
uv run cleanmymic run --engine rust --tray                 # the application: tray icon + global hotkey
uv run cleanmymic run --engine rust --input "Zone Vibe"    # console mode, prints a status line every 5 s
```
Then pick **CABLE Output** as the microphone in your call app and switch the app's own noise suppression off.

**Tray menu**: noise cancellation on/off (left click toggles too; DeepFilterNet3 at full strength), microphone
(listed live, switching restarts the engine), hear myself in headphones, restart, open settings folder, quit.
RNNoise stays available for experiments (`--mode rnnoise`) but is not in the menu.
The menu follows the Windows light/dark theme, has an icon next to each item (switched-on items are drawn in the accent colour with
a frame), shows the state on top (a coloured dot, the device on a second line) and the hotkey next to *Noise cancellation*. The tray
icon shows the state by colour and shape: green = on, grey with a slash = off, blue = microphone released, red with "!" = problem.
**Microphone only when needed**: the program does not keep your microphone open. It watches whether any app is using **CABLE Output** as
its microphone; while none is, the microphone stays free (a Bluetooth headset can stay in its high-quality profile) and the tray icon is
blue. When an app opens CABLE Output the engine starts within about a second, and it releases the microphone 10 s after the last app
closes it. "Hear myself" and recording your voiceprint keep it open while you use them. `release_mic_when_idle` in `settings.json` turns
this off (always open). Bluetooth headsets switch to their call profile when the microphone opens, which can take a few seconds.
**Settings** are saved to `%APPDATA%\CleanMyMic\settings.json` whenever you change something in the menu, and options given on the
command line are remembered too.
**Language**: the interface (menu, status, warnings, dialogs) is available in English, Italian, German, French and Spanish. It follows the
Windows display language by default (English if that is not one of the five); the tray menu *Language* switches it at once and
*System default* goes back to following Windows (`language` in `settings.json`: `""`, `en`, `it`, `de`, `fr`, `es`). Logs,
the command line and the docs stay in English. Translations live in `src/cleanmymic/i18n.py`; a test checks that every string exists
in all five languages with the same placeholders, so a new language is one more column there.
**Hotkey**: `Ctrl+Alt+M` toggles the cancellation (change it with `--hotkey` or in `settings.json`).

**Hear yourself (self-test)**: `cleanmymic run --engine rust --monitor` (or the tray item *Hear myself in headphones*) also
plays the processed voice in your headphones, so you can judge the filter alone. `--monitor "Headphones (Zone Vibe"` picks
a device by name. Use headphones only (speakers would feed back into the microphone); the virtual cable is refused. A
Bluetooth headset adds its own delay, so you will hear yourself late: it is for judging quality, not for talking.
When off, audio still goes through the same chain without processing, so switching has no timing jump and no click.
Settings and the log live in `%APPDATA%\CleanMyMic\`. If the microphone disappears (for example a headset switched off)
the engine restarts by itself when it comes back.

**Filter other voices (experimental, off by default)**: lowers your outgoing audio by 25 dB while someone else is talking and you are
not, so a person next to you does not come through. It compares the speaker with a voiceprint of **your** voice, recorded once from
the tray menu (*Record my voice...*, about 30 s of reading aloud, through the same headset you use for calls). It decides about
four times a second on the last second of speech, so it cannot separate two voices talking at the same time (those pass as before),
and the first second or so of someone else's sentence still comes through (it is deliberately cautious: it closes only after about a second
and a quarter of "not you", so as not to cut your own voice). Setup: `uv sync --extra phase2`,
`uv run python tools/fetch_speaker_model.py`, then the tray menu. The voiceprint is a biometric: it is stored only in
`%APPDATA%\CleanMyMic\voiceprint.npz`, never sent anywhere, and *Delete my voiceprint* removes it. The model weights are not
part of this repository (licence unsettled). Offline numbers and limits: `docs/results.md`, Phase 2.

**Test recording (opt-in)**: the tray item *Record test audio...* saves, on this PC only, the raw microphone, the processed output and a
log of the voice filter's decisions into `%APPDATA%\CleanMyMic\recordings\`, so a real situation can be replayed and the filter tuned
on it. It asks for confirmation first (it records everyone near the microphone), stops by itself after 10 minutes, and *Delete test
recordings* removes the files. Details and a 5-minute protocol: `docs/test-recording.md`.

## Packaging (maintainers)
```powershell
uv sync --extra phase2                                       # PyInstaller (dev group) + onnxruntime for the voice filter
uv run maturin develop --uv -m crates/cleanmymic_core/Cargo.toml --release
winget install JRSoftware.InnoSetup                          # once; the installer compiler
uv run python tools/build_installer.py                       # -> build\installer\CleanMyMic-Setup-<version>.exe
uv run python tools/build_installer.py --app-only            # only the PyInstaller folder build\dist\CleanMyMic
```
The installer (about 32 MB) is per-user (no administrator rights), available in English, Italian, German, French and Spanish
(it follows the Windows language), offers "start with Windows" and a desktop shortcut, and uninstalls cleanly. Your data in
`%APPDATA%\CleanMyMic` (settings, log, voiceprint, downloaded speaker model) is kept by default so a reinstall finds it; an
interactive uninstall asks whether to delete it too, and a silent one deletes it only with the flag:
`unins000.exe /VERYSILENT /DELETEUSERDATA`. It is unsigned, so SmartScreen may warn; it does not include VB-Cable (the first run
guides the user to it) nor the voice-filter model (downloaded on request from the tray menu, checksum-verified).

## Privacy
Everything runs locally. Audio from the microphone goes only into the virtual cable; nothing is recorded or sent anywhere.
The only network access is the optional download of the voice-filter model (tray menu, after a confirmation, checksum-verified).
Personal recordings used for testing live in `data/` (git-ignored) and must never be committed.

## Development
```powershell
uv run pytest -q ; uv run ruff check src tools tests
cd crates/cleanmymic_core ; cargo test --release
```
Design notes, measurements and the TODO list are in `docs/`. Third-party licenses: `THIRD_PARTY_NOTICES.md`.

## License
MIT. See `LICENSE`.
