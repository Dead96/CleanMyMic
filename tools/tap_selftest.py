"""Self-test of the tap recorder with synthetic speech (no microphone, nothing personal is recorded).

    uv run python tools/tap_selftest.py

Needs data/test/speech_*.wav (tools/make_test_speech.ps1). Injects 10 s of speech + noise into the engine in DeepFilterNet3
mode, records raw/processed WAVs to data/tap_selftest/, then checks the files: valid headers, lengths, and that the processed
file equals the raw one delayed by the bank latency when the mode is `bypass`.
"""

from __future__ import annotations

import time
from pathlib import Path

import cleanmymic_core as core
import numpy as np
from scipy.io import wavfile

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    files = sorted((ROOT / "data" / "test").glob("speech_*.wav"))
    if not files:
        print("run tools/make_test_speech.ps1 first")
        return 1
    _sr, x = wavfile.read(files[0])
    x = x.astype(np.float32) / 32768.0
    x = x[: 48_000 * 10]
    rng = np.random.default_rng(3)
    x = (x + 0.02 * rng.standard_normal(len(x))).astype(np.float32)

    out_dir = ROOT / "data" / "tap_selftest"
    for mode in ("bypass", "dfn3"):
        eng = core.PyEngine(in_rate=48_000, mode=mode, target_ms=20.0)
        eng.start()
        raw_p, out_p = eng.tap_start(str(out_dir), 30.0)
        t0 = time.perf_counter()
        for i in range(0, len(x), 480):
            eng.inject(x[i:i + 480].tolist())
            time.sleep(max(0.0, t0 + (i + 480) / 48_000 - time.perf_counter()))
        time.sleep(0.5)
        eng.tap_stop()
        st = eng.stats()
        eng.stop()
        sr1, raw = wavfile.read(raw_p)
        sr2, out = wavfile.read(out_p)
        raw, out = raw.astype(np.float32) / 32768.0, out.astype(np.float32) / 32768.0
        print(f"mode={mode:<7} raw {len(raw) / sr1:5.2f} s, processed {len(out) / sr2:5.2f} s, rates {sr1}/{sr2}, "
              f"frames processed {st['frames']}")
        if mode == "bypass":
            n = min(len(raw), len(out)) - 1440
            err = float(np.max(np.abs(out[1440:1440 + n] - raw[:n])))
            print(f"   bypass output == raw delayed by 1440 samples, max error {err:.5f} (16-bit rounding)")
            assert err < 2e-4
        else:
            # Level change in the quietest 20% of the frames (pauses): the enhancer should reduce the noise there.
            def frames(v):
                m = len(v) // 960
                return np.sqrt((v[: m * 960].reshape(m, 960) ** 2).mean(axis=1))
            fr, fo = frames(raw[: len(out) - 1440]), frames(out[1440:1440 + len(raw) - 1440])
            m = min(len(fr), len(fo))
            quiet = np.argsort(fr[:m])[: max(1, m // 5)]
            print(f"   pauses: level change {20 * np.log10(fo[quiet].mean() / fr[quiet].mean()):.1f} dB")
    print(f"files in {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
