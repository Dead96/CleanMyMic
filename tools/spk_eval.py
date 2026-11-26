"""Phase 2, step 1: does the speaker embedding separate speakers on short windows, and what does it cost on this CPU?

    uv run --extra phase2 python tools/spk_eval.py
    uv run --extra phase2 python tools/spk_eval.py --windows 0.5 1 2 --snr 10

Data (all public, local only, under data/): LibriSpeech dev-clean (40 speakers) and the WeSpeaker CAM++ ONNX model.
For every speaker an enrolment vector is computed from `--enroll` seconds of speech; target trials are random windows of
length L from other utterances of the same speaker, non-target trials are windows of other speakers scored against that
enrolment. Reports the equal error rate (EER) per window length, the score distributions, and the time per embedding.
With --snr the windows get DEMAND living-room noise at that SNR (the enrolment stays clean, as at first run).
"""

from __future__ import annotations

import argparse
import random
import time
from pathlib import Path

import numpy as np
import soundfile as sf

from cleanmymic.speaker import SpeakerEmbedder, cosine

ROOT = Path(__file__).resolve().parent.parent
LIBRI = ROOT / "data" / "datasets" / "librispeech_dev_clean" / "extracted" / "LibriSpeech" / "dev-clean"
NOISE = ROOT / "data" / "datasets" / "demand_dliving" / "extracted"
MODEL = ROOT / "data" / "models" / "wespeaker_campplus" / "voxceleb_CAM++.onnx"
SR = 16_000


def eer(target: np.ndarray, nontarget: np.ndarray) -> tuple[float, float]:
    """Equal error rate and its threshold."""
    thr = np.sort(np.concatenate([target, nontarget]))
    fr = np.array([(target < t).mean() for t in thr])  # false rejects
    fa = np.array([(nontarget >= t).mean() for t in thr])  # false accepts
    i = int(np.argmin(np.abs(fr - fa)))
    return float((fr[i] + fa[i]) / 2), float(thr[i])


def load_speakers(rng: random.Random, n_utts: int = 12) -> dict[str, list[np.ndarray]]:
    out: dict[str, list[np.ndarray]] = {}
    for spk in sorted(p for p in LIBRI.iterdir() if p.is_dir()):
        files = sorted(spk.rglob("*.flac"))
        rng.shuffle(files)
        out[spk.name] = [sf.read(f, dtype="float32")[0] for f in files[:n_utts]]
    return out


def add_noise(x: np.ndarray, noise: np.ndarray, snr_db: float, rng: random.Random) -> np.ndarray:
    start = rng.randrange(0, max(1, len(noise) - len(x)))
    n = noise[start:start + len(x)]
    if len(n) < len(x):
        n = np.resize(n, len(x))
    px, pn = float(np.mean(x**2)) + 1e-12, float(np.mean(n**2)) + 1e-12
    return (x + n * np.sqrt(px / (pn * 10 ** (snr_db / 10)))).astype(np.float32)


def window(x: np.ndarray, seconds: float, rng: random.Random) -> np.ndarray:
    n = int(seconds * SR)
    start = rng.randrange(0, max(1, len(x) - n))
    return x[start:start + n]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--windows", type=float, nargs="+", default=[0.5, 1.0, 2.0, 4.0])
    ap.add_argument("--enroll", type=float, default=20.0, help="seconds of enrolment speech per speaker")
    ap.add_argument("--trials", type=int, default=25, help="target windows per speaker")
    ap.add_argument("--snr", type=float, default=None, help="add DEMAND living-room noise at this SNR (dB) to the test windows")
    ap.add_argument("--overlap", action="store_true", help="also test two-voice mixtures (user louder than the other voice by 0/6/12/20 dB)")
    ap.add_argument("--threads", type=int, default=1)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    rng = random.Random(a.seed)

    emb = SpeakerEmbedder(MODEL, threads=a.threads)
    speakers = load_speakers(rng)
    noise = None
    if a.snr is not None:
        noise = sf.read(min(NOISE.rglob("ch01.wav")), dtype="float32")[0]
    print(f"{len(speakers)} speakers, enrolment {a.enroll:g} s, {a.trials} target windows each, "
          f"{'clean' if noise is None else f'DEMAND noise at {a.snr:g} dB'}, {a.threads} thread(s)")

    enroll: dict[str, np.ndarray] = {}
    test_utts: dict[str, list[np.ndarray]] = {}
    for spk, utts in speakers.items():
        acc, used = [], 0.0
        k = 0
        while used < a.enroll and k < len(utts) - 4:  # keep at least 4 utterances for the test windows
            acc.append(utts[k])
            used += len(utts[k]) / SR
            k += 1
        enroll[spk] = emb.embed(np.concatenate(acc)[: int(a.enroll * SR)])
        test_utts[spk] = utts[k:]

    names = list(speakers)
    for seconds in a.windows:
        tgt, non = [], []
        for spk in names:
            for _ in range(a.trials):
                u = rng.choice([u for u in test_utts[spk] if len(u) > seconds * SR] or test_utts[spk])
                w = window(u, seconds, rng)
                if noise is not None:
                    w = add_noise(w, noise, a.snr, rng)
                e = emb.embed(w)
                tgt.append(cosine(e, enroll[spk]))
                other = rng.choice([n for n in names if n != spk])
                u2 = rng.choice([u for u in test_utts[other] if len(u) > seconds * SR] or test_utts[other])
                w2 = window(u2, seconds, rng)
                if noise is not None:
                    w2 = add_noise(w2, noise, a.snr, rng)
                non.append(cosine(emb.embed(w2), enroll[spk]))
        t, n = np.array(tgt), np.array(non)
        e_rate, thr = eer(t, n)
        print(f"window {seconds:4.1f} s: EER {100 * e_rate:5.1f}% at cosine {thr:.2f} | target mean {t.mean():.2f} "
              f"(p5 {np.percentile(t, 5):.2f}) | non-target mean {n.mean():.2f} (p95 {np.percentile(n, 95):.2f})")
        if a.overlap:
            # The real situation: the user talks while someone else talks too. Accept rate of the mixture at the EER threshold
            # (high = the gate would keep passing the user's voice, but it also passes the other voice that is in the mix).
            rates = []
            for rel in (0.0, 6.0, 12.0, 20.0):
                acc = 0
                trials = 0
                for spk in names:
                    for _ in range(max(5, a.trials // 3)):
                        u = rng.choice([u for u in test_utts[spk] if len(u) > seconds * SR] or test_utts[spk])
                        w = window(u, seconds, rng)
                        other = rng.choice([n for n in names if n != spk])
                        u2 = rng.choice([u for u in test_utts[other] if len(u) > seconds * SR] or test_utts[other])
                        w2 = window(u2, seconds, rng)
                        k = np.sqrt((np.mean(w**2) + 1e-12) / (np.mean(w2**2) + 1e-12) / 10 ** (rel / 10))
                        mix = (w[: len(w2)] + k * w2[: len(w)]).astype(np.float32)
                        acc += cosine(emb.embed(mix), enroll[spk]) >= thr
                        trials += 1
                rates.append(f"interferer -{rel:g} dB: {100 * acc / trials:3.0f}%")
            print("   user kept in a two-voice mix (accept rate) | " + " | ".join(rates))

    # cost per embedding
    x = np.concatenate(test_utts[names[0]])
    print("time per embedding (fbank + model), median of 100:")
    for seconds in a.windows:
        w = x[: int(seconds * SR)]
        ts = []
        for _ in range(100):
            t0 = time.perf_counter()
            emb.embed(w)
            ts.append((time.perf_counter() - t0) * 1000)
        print(f"  {seconds:4.1f} s window: {np.median(ts):6.1f} ms (p95 {np.percentile(ts, 95):.1f} ms)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
