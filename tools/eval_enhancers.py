"""Offline evaluation of the enhancer modes with the exact streaming code (`core.enhance`).

    uv run python tools/eval_enhancers.py [snr_list]        e.g.  0,5,10

Needs the local test speech (powershell -File tools/make_test_speech.ps1). Metrics per mode and noise type:
  * SI-SDR (dB) of the output against the clean target, and its improvement over the unprocessed mix ("bypass")
  * noise-only attenuation (dB): level change in the pauses of the target speech (where only noise is present)
  * speech distortion: SI-SDR of the *clean* speech after processing (no noise), higher is better
  * real-time factor (processing time / audio time) of each mode
Synthetic speech (SAPI) and synthetic noises are only a sanity check, not a substitute for listening tests on real recordings.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import cleanmymic_core as core
import numpy as np
from scipy.io import wavfile
from scipy.signal import lfilter

DATA = Path(__file__).resolve().parent.parent / "data" / "test"
MODES = ["bypass", "rnnoise", "dfn3"]


def load(name: str) -> np.ndarray:
    sr, x = wavfile.read(DATA / name)
    assert sr == 48_000, sr
    return (x.astype(np.float32) / 32768.0) if x.dtype == np.int16 else x.astype(np.float32)


def si_sdr(est: np.ndarray, ref: np.ndarray) -> float:
    n = min(len(est), len(ref))
    est, ref = est[:n].astype(np.float64), ref[:n].astype(np.float64)
    alpha = np.dot(est, ref) / (np.dot(ref, ref) + 1e-12)
    target = alpha * ref
    noise = est - target
    return float(10 * np.log10((np.dot(target, target) + 1e-12) / (np.dot(noise, noise) + 1e-12)))


def frame_rms(x: np.ndarray, n: int = 960) -> np.ndarray:
    m = len(x) // n
    return np.sqrt((x[: m * n].reshape(m, n) ** 2).mean(axis=1))


def speech_mask(clean: np.ndarray, n: int = 960) -> np.ndarray:
    r = frame_rms(clean, n)
    return r > r.max() * 0.03  # about -30 dB under the loudest frame


def make_noise(kind: str, n: int, rng: np.random.Generator, babble: np.ndarray | None) -> np.ndarray:
    if kind == "white":
        return rng.standard_normal(n).astype(np.float32)
    if kind == "pink":
        w = rng.standard_normal(n)
        b = [0.049922035, -0.095993537, 0.050612699, -0.004408786]
        a = [1, -2.494956002, 2.017265875, -0.522189400]
        return lfilter(b, a, w).astype(np.float32)
    if kind == "keyboard":
        out = np.zeros(n, dtype=np.float32)
        t = 0
        while t < n - 2000:
            t += int(rng.exponential(48_000 / 4.0))  # about 4 clicks per second
            k = min(n - t, 480)
            if k <= 0:
                break
            env = np.exp(-np.arange(k) / 90.0)
            out[t : t + k] += (rng.standard_normal(k) * env * rng.uniform(0.5, 1.5)).astype(np.float32)
        return out
    if kind == "voice":  # an interfering talker, e.g. the person next to you
        assert babble is not None
        reps = int(np.ceil(n / len(babble)))
        return np.tile(babble, reps)[:n]
    raise ValueError(kind)


def mix(clean: np.ndarray, noise: np.ndarray, snr_db: float, mask_samples: np.ndarray) -> np.ndarray:
    p_s = float(np.mean(clean[mask_samples] ** 2))
    p_n = float(np.mean(noise**2)) + 1e-12
    gain = np.sqrt(p_s / (p_n * 10 ** (snr_db / 10)))
    return (clean + gain * noise).astype(np.float32)


def main() -> int:
    snrs = [float(s) for s in (sys.argv[1] if len(sys.argv) > 1 else "0,5,10").split(",")]
    files = sorted(DATA.glob("speech_*.wav"))
    if len(files) < 4:
        print("Run tools/make_test_speech.ps1 first (needs data/test/speech_*.wav).")
        return 1
    clean = load(files[0].name)[: 48_000 * 20]
    babble = load(files[-1].name)
    rng = np.random.default_rng(42)
    n = len(clean)
    mask_frames = speech_mask(clean)
    mask_samples = np.repeat(mask_frames, 960)
    mask_samples = np.pad(mask_samples, (0, n - len(mask_samples)), constant_values=False)
    pause = ~mask_samples

    print(f"target: {files[0].name}, {n / 48000:.1f} s, speech in {mask_samples.mean() * 100:.0f}% of the samples\n")
    outputs: dict[tuple, np.ndarray] = {}
    print(f"{'noise':<9}{'SNR':>5}  " + "  ".join(f"{m + ' SI-SDR':>13}" for m in MODES) + "   " +
          "  ".join(f"{m + ' pause dB':>16}" for m in MODES[1:]))
    for kind in ("white", "pink", "keyboard", "voice"):
        noise = make_noise(kind, n, rng, babble)
        for snr in snrs:
            m = mix(clean, noise, snr, mask_samples)
            row, pauses = [], []
            for mode in MODES:
                y = np.asarray(core.enhance(m.tolist(), mode), dtype=np.float32)
                outputs[(kind, snr, mode)] = y
                row.append(si_sdr(y, clean))
                if mode != "bypass":
                    a = np.sqrt(np.mean(m[pause] ** 2)) + 1e-9
                    b = np.sqrt(np.mean(y[pause] ** 2)) + 1e-9
                    pauses.append(20 * np.log10(b / a))
            print(f"{kind:<9}{snr:>4.0f}   " + "  ".join(f"{v:>13.1f}" for v in row) + "   " +
                  "  ".join(f"{v:>16.1f}" for v in pauses))

    print("\nSpeech distortion on CLEAN input (SI-SDR of output vs the same speech, higher is better):")
    for mode in MODES:
        y = np.asarray(core.enhance(clean.tolist(), mode), dtype=np.float32)
        print(f"  {mode:<8}{si_sdr(y, clean):7.1f} dB")

    print("\nReal-time factor (processing time / audio time, single thread, this CPU):")
    x = mix(clean, make_noise("pink", n, rng, None), 5, mask_samples)
    xs = x[:48_000].tolist()
    for mode in MODES[1:]:
        t0 = time.perf_counter(); core.enhance(xs[:960], mode); t_init = time.perf_counter() - t0
        t0 = time.perf_counter(); core.enhance(x.tolist(), mode); dt = time.perf_counter() - t0 - t_init
        print(f"  {mode:<8} RTF {dt / (n / 48000):.4f}  ({dt * 1000 / (n / 480):.3f} ms per 10 ms frame)   init {t_init * 1000:.0f} ms")

    out_dir = DATA / "out"
    out_dir.mkdir(exist_ok=True)
    for (kind, snr, mode), y in outputs.items():
        if kind == "pink" and snr == snrs[len(snrs) // 2]:
            wavfile.write(out_dir / f"pink_snr{int(snr)}_{mode}.wav", 48_000, (np.clip(y, -1, 1) * 32767).astype(np.int16))
    print(f"\nListening samples written to {out_dir} (pink noise, middle SNR; git-ignored).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
