"""Blind ABX listening test between the raw and the processed recording of a tap session.

    uv run python tools/abx.py data/tap/tap_<n>_raw.wav data/tap/tap_<n>_out.wav [--trials 10] [--output "Zone Vibe"]

Record the session first with `PyEngine.tap_start(dir)` (explicit opt-in: it writes your voice to disk, only in `dir`).
The processed file is delayed by the enhancer latency (1440 samples), which this script removes. For each trial it plays A, B
and a hidden X (= A or B), 6 s clips containing speech, and asks which one X was. Use headphones. The result is a binomial
test: p < 0.05 means you can tell the processed audio from the original (that is the point for noise: you should hear a
difference, then judge which you prefer with `--prefer`).
"""

from __future__ import annotations

import argparse
import math
import random
import time

import numpy as np
import sounddevice as sd
from scipy.io import wavfile

DELAY = 1440


def load(path: str) -> np.ndarray:
    sr, x = wavfile.read(path)
    assert sr == 48_000, f"expected 48 kHz, got {sr}"
    return x.astype(np.float32) / 32768.0 if x.dtype == np.int16 else x.astype(np.float32)


def pick_output(name: str | None) -> int | None:
    if not name:
        return None
    hostapi = next(i for i, h in enumerate(sd.query_hostapis()) if h["name"] == "Windows WASAPI")
    for i, d in enumerate(sd.query_devices()):
        if d["hostapi"] == hostapi and d["max_output_channels"] > 0 and name.lower() in d["name"].lower():
            return i
    raise SystemExit(f"no WASAPI output device matches {name!r}")


def binom_p(k: int, n: int) -> float:
    """One-sided p-value of getting at least k right out of n by guessing."""
    return sum(math.comb(n, i) for i in range(k, n + 1)) / 2**n


def play(x: np.ndarray, dev: int | None) -> None:
    sd.play(x, 48_000, device=dev, extra_settings=sd.WasapiSettings(auto_convert=True) if dev is not None else None)
    sd.wait()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("raw")
    ap.add_argument("processed")
    ap.add_argument("--trials", type=int, default=10)
    ap.add_argument("--clip", type=float, default=6.0)
    ap.add_argument("--output", default=None, help="WASAPI output device name substring")
    ap.add_argument("--prefer", action="store_true", help="after each trial also ask which clip you prefer")
    ap.add_argument("--delay", type=int, default=DELAY, help="enhancer delay to remove from the processed file (samples)")
    a = ap.parse_args()

    raw, out = load(a.raw), load(a.processed)
    out = out[a.delay:]
    n = min(len(raw), len(out))
    raw, out = raw[:n], out[:n]
    clip = int(a.clip * 48_000)
    env = np.sqrt(np.convolve(raw**2, np.ones(4800) / 4800, mode="same"))
    starts = [s for s in range(0, n - clip, 24_000) if env[s: s + clip].mean() > 0.3 * env.mean()]
    if len(starts) < a.trials:
        starts = list(range(0, n - clip, 24_000))
    random.shuffle(starts)
    dev = pick_output(a.output)
    right, prefer_processed, trials = 0, 0, 0
    print(f"{n / 48000:.0f} s recorded, {len(starts)} usable clips. Use headphones. Answer a / b.\n")
    for i, s in enumerate(starts[: a.trials], 1):
        a_is_raw = random.random() < 0.5
        A, B = (raw, out) if a_is_raw else (out, raw)
        x_is_a = random.random() < 0.5
        X = A if x_is_a else B
        seg = slice(s, s + clip)
        for label, sig in (("A", A), ("B", B), ("X", X)):
            print(f"  trial {i}: playing {label} ...")
            play(sig[seg], dev)
            time.sleep(0.3)
        ans = input("  Is X the same as A or B? [a/b] ").strip().lower()
        ok = (ans == "a") == x_is_a
        right += int(ok)
        trials += 1
        if a.prefer:
            p = input("  Which do you prefer? [a/b] ").strip().lower()
            prefer_processed += int((p == "a") != a_is_raw)
        print("  ->", "correct" if ok else "wrong")
    print(f"\n{right}/{trials} correct, p = {binom_p(right, trials):.3f} (guessing gives 0.5)")
    if a.prefer and trials:
        print(f"processed preferred in {prefer_processed}/{trials} trials")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
