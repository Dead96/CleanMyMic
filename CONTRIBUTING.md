# Contributing to CleanMyMic

Thanks for looking. CleanMyMic is a personal, MIT-licensed project: real-time microphone cleanup for Windows 11, CPU only, local only.
Small, focused changes with a test (or a measurement) are the easiest to review.

## Set up
You need Windows 11, Python 3.11+, [uv](https://docs.astral.sh/uv/) and a stable Rust toolchain with the MSVC build tools.
```powershell
uv sync --extra phase2        # --extra phase2 adds onnxruntime, needed by the voice filter and its tests
uv run maturin develop --uv -m crates/cleanmymic_core/Cargo.toml --release   # builds the native engine into the venv
```
Close the running app before rebuilding the engine: the `.pyd` is locked while it is loaded.

## Check before you push
```powershell
uv run ruff check src tools tests
uv run pytest -q
cargo test --release --manifest-path crates/cleanmymic_core/Cargo.toml
```
CI runs the same on a GitHub Windows runner, which has **no audio devices and no signed-in desktop**: tests must not need a
microphone, VB-Cable or a tray. Use fakes (see `tests/test_app.py`); anything that needs real audio belongs in `tools/` as a manual
measurement and in `docs/results.md`.

## Where things are
| Path | What |
|---|---|
| `crates/cleanmymic_core` | the native engine (Rust, PyO3): WASAPI capture/render, resampling and drift control, DeepFilterNet3 / RNNoise, speaker-gate smoother |
| `src/cleanmymic` | the Python application: tray, settings, languages, voice-filter logic and enrolment, launcher |
| `tools/` | measurement tools, model fetch, icon and installer build |
| `packaging/` | PyInstaller spec and the Inno Setup installer |
| `docs/` | design notes and measured results (`results.md`) |
| `driver/` | experimental virtual-microphone driver, **MS-PL**, runs only in a test VM (see `driver/README.md`) |

## Rules that matter here
- **No personal audio or voiceprints in the repository, ever.** Recordings, `*.wav`, `*.npz` and the downloaded model are git-ignored.
  A voiceprint is biometric data: it stays on the user's disk and is never sent anywhere. There is no telemetry and there must not be.
- **Licences.** The project is MIT. `driver/` is MS-PL (derived from Microsoft's Simple Audio Sample): keep its headers. Do not add
  VB-Cable or any model weights to the repository or the installer; list every new dependency with its licence in
  `THIRD_PARTY_NOTICES.md`. The only download the app ever makes is the optional voice-filter model, on request, checksum-verified.
- **Languages.** Everything the user sees goes through `t(key)` in `src/cleanmymic/i18n.py` (English, Italian, German, French,
  Spanish). A new string needs all five. A new language is one more column there plus its installer messages in
  `packaging/installer.iss`. A test checks that placeholders match in every language.
- **Claims need numbers.** Latency, CPU and quality statements belong in `docs/results.md` with how they were measured, on what
  hardware. Say what was *not* verified.
- **CI actions are pinned to commit SHAs** in `.github/workflows/build.yml`; when you update one, check the new release's commit.

## Reporting a problem
Say the Windows version, the microphone (a Bluetooth headset in call mode behaves very differently from a USB microphone), the app
version, and attach `%APPDATA%\CleanMyMic\cleanmymic.log`. Do not attach audio of other people.
