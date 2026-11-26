# Rust real-time core: design (draft)

## Goal
Move everything that must run on time out of Python: capture, resample, enhance, render. Python keeps the CLI,
measurement tools, (later) the tray app, and model research. Targets, measured on this PC (always note battery vs AC):
render-event gaps <= 5 ms, no underruns with a 10 ms trough, pipeline input -> CABLE Output <= ~80 ms.

## Layout
```
crates/cleanmymic_core/     # cdylib, PyO3 module `cleanmymic_core`, built with maturin
  src/lib.rs                # PyO3 API: Engine, devices(), probe()
  src/ring.rs               # SPSC float ring (lock-free)
  src/drift.rs              # PI controller on ring trough (port of drift.py, same tests)
  src/resample.rs           # rubato async sinc, per-call ratio change (set_resample_ratio_relative)
  src/wasapi/{capture,render,devices}.rs   # `windows` crate, IAudioClient3 low-latency, event driven
  src/dsp/{mod,passthrough,rnnoise,dfn}.rs # native enhancers (nnnoiseless, deep_filter/tract later)
  src/engine.rs             # threads, MMCSS "Pro Audio", priorities, stats, bypass crossfade
src/cleanmymic/             # Python package: cli.py, devices.py, measure.py ... call into cleanmymic_core
```

## Threads (all native, no GIL)
1. **capture**: event-driven WASAPI capture (mic) -> ring_in. Low-latency shared mode where the endpoint allows it,
   default period otherwise (Bluetooth HFP endpoints).
2. **process**: wakes per 10 ms chunk, resamples to 48 kHz (adaptive ratio), runs the enhancer, writes ring_out.
   MMCSS "Pro Audio", `THREAD_PRIORITY_TIME_CRITICAL`-class only if measurement shows a gain (Python lesson:
   boosting the DSP thread *and* the render thread made them fight).
3. **render**: event-driven IAudioClient3 render to "CABLE Input", pulls ring_out, tops the device buffer up to a fixed
   level (not a fixed amount per event), counts starvation.
Python never sits in this loop. Enhancers are native; an experimental "Python enhancer" would need a GIL hop
and is only for offline evaluation (`eval_offline.py`), not for the live path.

## Python API (PyO3)
`Engine(input="Zone Vibe", output="CABLE Input", target_ms=10, mode="bypass|ns")`,
`.start()`, `.stop()`, `.set_mode()`, `.stats()` (underruns, starved, gaps, fill, ppm, per-frame ms),
`.inject(chunk)` for silent tests, `devices()`, `probe(name, seconds)`. The existing CLI commands keep their
names and gain a `--engine rust|python` switch until parity is proven; the Python pipeline stays as the reference.

## Crates (all MIT/Apache-2.0; versions pinned at R0)
`windows` (Microsoft bindings: Audio, Foundation, Threading, MMCSS), `rubato`, `pyo3`, `crossbeam`/atomics for the ring,
later `nnnoiseless` (RNNoise port, BSD-3) and `deep_filter` + `tract` (DeepFilterNet).

## Milestones
- **R0** toolchain (rustup; VS 18 Professional + Windows SDK 10.0.26100 already installed), maturin, `hello` PyO3 module,
  CI job. *Accept:* `uv run python -c "import cleanmymic_core"` works.
- **R1** ring + drift + resampler in Rust with unit tests mirroring `tests/test_core.py` (16->48 kHz tone, 300 ppm
  mismatch convergence, lookahead measured not assumed).
- **R2** render (IAudioClient3) + `inject` -> silent latency test. *Accept:* same measurement as Python run 2
  (99 ms) or better, gaps <= 5 ms, under the same CPU load.
- **R3** capture + device selection + format probe (incl. Zone Vibe HFP; fix the IAudioClient3 activation failure).
  *Status 2026-11-25:* **done**: verified on the laptop mic (128 f low-latency, 0.9 ms capture age) and on the Zone Vibe HFP mic (160 f, 0.2 ms capture age); acoustic latency 113-132 ms mic timestamp -> CABLE Output (Bluetooth transport excluded).
- **R4** enhancers: passthrough, RNNoise, DeepFilterNet; bypass crossfade; per-frame timing stats.
  *Status 2026-11-25:* **done** (`dfn3_rs` + `nnnoiseless`, constant 30 ms latency, click-free switching, RTF ~0.012); see `docs/results.md`.
- **R5** CLI switch, tools (`latency --silent`, soak), results in `docs/results.md`; tray (M6) later reuses `Engine`.
  *Status 2026-11-25:* **done** for the application part (CLI `run --engine rust`, tray, hotkey, settings, health check); the 60-minute soak and the installer remain.

## Risks
- COM/WASAPI details in Rust (unsafe, apartment rules): keep every COM object in the thread that created it (as in
  `wasapi.py`).
- `rubato` latency/quality for 16 -> 48 kHz must be measured like libsamplerate (lookahead, SNR at 6 kHz).
- Bluetooth HFP endpoints may not support IAudioClient3 or small periods: fall back to the default period.
- GitHub-hosted CI cannot test audio devices: unit tests on synthetic data only; device tests stay local.
