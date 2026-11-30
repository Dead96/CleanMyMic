"""Phase 2: how does the speaker gate behave on a conversation? (offline, public data, same GateRunner as the app)

    uv run --extra phase2 python tools/gate_eval.py
    uv run --extra phase2 python tools/gate_eval.py --other-db 12 --users 20 --snr 10

For every user (a LibriSpeech speaker, enrolled from clean speech) a scenario is built: user, other person, user, other person,
both at once, user. The mixture runs through `GateRunner` (the code the app uses) with the real embedding model, and the gain it
sets is compared with the ground truth per 10 ms frame:

  * user-only frames attenuated by more than 6 dB (the plan's G3 asks for at most 1%), and how much of it is the first second
    after somebody else was talking (the onset problem of a gate that decides on past audio);
  * other-person-only frames: mean attenuation and the share attenuated by 10 dB or more;
  * overlapped frames: the gate cannot separate two voices, so this only shows which way it leans.

The other voice is `--other-db` quieter than the user (far from the boom microphone). The pauses are digital zero, as after
DeepFilterNet3. The smoother in the engine (80 ms closing, 15 ms opening) is not simulated.
"""

from __future__ import annotations

import argparse
import random
from pathlib import Path

import numpy as np
import soundfile as sf

from cleanmymic.gate import (
    CLOSE_CEILING,
    FRAME,
    GateParams,
    GateRunner,
    VoicePrint,
    make_voiceprint,
    voiced_mask,
)
from cleanmymic.speaker import SpeakerEmbedder
from spk_eval import MODEL, NOISE, SR, add_noise, load_speakers

ROOT = Path(__file__).resolve().parent.parent


class Recorder:
    def __init__(self) -> None:
        self.gains: list[float] = []

    def gate_tap(self, on):
        pass

    def read_gate_audio(self):
        return []

    def set_gate_gain(self, g):
        self.gains.append(g)


def take(utts: list[np.ndarray], seconds: float, rng: random.Random) -> np.ndarray:
    out: list[np.ndarray] = []
    total = 0.0
    pool = list(utts)
    while total < seconds:
        u = rng.choice(pool)
        out.append(u)
        total += len(u) / SR
    return np.concatenate(out)[: int(seconds * SR)]


def scenario(user_utts, other_utts, other_db: float, rng: random.Random, block_s: float = 6.0):
    """Returns (mixture, user_active, other_active) with the activity as boolean arrays per 10 ms frame."""
    pause = np.zeros(int(0.7 * SR), np.float32)
    kinds = ["U", "O", "U", "O", "UO", "U"]
    user_parts, other_parts = [], []
    for k in kinds:
        n = int(block_s * SR)
        u = take(user_utts, block_s, rng) if "U" in k else np.zeros(n, np.float32)
        o = take(other_utts, block_s, rng) if "O" in k else np.zeros(n, np.float32)
        user_parts += [u, np.zeros_like(pause)]
        other_parts += [o, np.zeros_like(pause)]
    user_track, other_track = np.concatenate(user_parts), np.concatenate(other_parts)
    # the other voice is `other_db` below the user's level
    ru, ro = np.sqrt(np.mean(user_track[user_track != 0] ** 2)), np.sqrt(np.mean(other_track[other_track != 0] ** 2))
    other_track = other_track * (ru / ro) * 10 ** (-other_db / 20)
    mix = (user_track + other_track).astype(np.float32)
    ua = voiced_mask(user_track, -55.0, hangover=0)
    oa = voiced_mask(other_track, -55.0, hangover=0)
    return mix, ua, oa


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=int, default=15)
    ap.add_argument("--other-db", type=float, default=12.0, help="how much quieter the other voice is than the user")
    ap.add_argument("--snr", type=float, default=None, help="add DEMAND noise to the mixture at this SNR (dB)")
    ap.add_argument("--close-hops", type=int, default=GateParams.close_hops)
    ap.add_argument("--window", type=float, default=1.0)
    ap.add_argument("--margin", type=float, default=0.10, help="close threshold = user's p5 score minus this")
    ap.add_argument("--ceiling", type=float, default=CLOSE_CEILING, help="highest allowed close threshold")
    ap.add_argument("--quiet-margin", type=float, default=GateParams.quiet_margin_db, help="dB below the user's level a voice must be to count")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    emb = SpeakerEmbedder(MODEL, threads=1)
    speakers = load_speakers(rng)
    names = sorted(speakers)
    noise = sf.read(min(NOISE.rglob("ch01.wav")), dtype="float32")[0] if a.snr is not None else None
    params = GateParams(close_hops=a.close_hops, window_s=a.window, quiet_margin_db=a.quiet_margin)

    agg = {"user": [], "user_onset": [], "other_att": [], "other_10": [], "both": [], "thr": []}
    for i, user in enumerate(rng.sample(names, min(a.users, len(names)))):
        other = rng.choice([n for n in names if n != user])
        enrol_utts, test_utts = speakers[user][:6], speakers[user][6:]
        vp = make_voiceprint(np.concatenate(enrol_utts)[: 25 * SR], emb, params, a.margin, a.ceiling)
        mix, ua, oa = scenario(test_utts, speakers[other], a.other_db, rng)
        if noise is not None:
            mix = add_noise(mix, noise, a.snr, rng)
        rec = Recorder()
        runner = GateRunner(rec, emb, VoicePrint(vp.embedding, vp.close_thr, vp.open_thr, level_db=vp.level_db),
                              GateParams(close_hops=a.close_hops, window_s=a.window, quiet_margin_db=a.quiet_margin))
        hop_n = int(params.hop_s * SR)
        for s in range(0, len(mix), 800):
            runner.process(mix[s:s + 800])
        gain = np.ones(len(mix) // FRAME)
        for j, g in enumerate(rec.gains):  # decision j is made once (j+1) hops of audio have arrived
            lo, hi = (j + 1) * hop_n // FRAME, (j + 2) * hop_n // FRAME
            gain[lo:hi] = g
        n = min(len(gain), len(ua), len(oa))
        gain, ua, oa = gain[:n], ua[:n], oa[:n]
        att_db = -20 * np.log10(np.maximum(gain, 1e-6))
        only_user, only_other, both = ua & ~oa, oa & ~ua, ua & oa
        # "after other": user-only frames within 1 s (100 frames) after the last other-only frame
        last_other = np.maximum.accumulate(np.where(only_other, np.arange(n), -10**9))
        onset = only_user & (np.arange(n) - last_other < 100)
        agg["user"].append((att_db[only_user] > 6).mean())
        agg["user_onset"].append((att_db[onset] > 6).sum() / max(1, only_user.sum()))
        agg["other_att"].append(att_db[only_other].mean())
        agg["other_10"].append((att_db[only_other] >= 10).mean())
        agg["both"].append(att_db[both].mean() if both.any() else 0.0)
        agg["thr"].append(vp.close_thr)
        print(f"user {i + 1:2d}/{a.users} {user}: user-only att>6dB {100 * agg['user'][-1]:4.1f}% | other-only att>=10dB "
              f"{100 * agg['other_10'][-1]:4.0f}% (mean {agg['other_att'][-1]:4.1f} dB) | overlap mean {agg['both'][-1]:4.1f} dB "
              f"| close thr {vp.close_thr:.2f}", flush=True)

    m = {k: float(np.mean(v)) for k, v in agg.items()}
    print(f"\nother voice {a.other_db:g} dB below the user, {'clean' if noise is None else f'noise {a.snr:g} dB'}, "
          f"close_hops {a.close_hops}, window {a.window:g} s, margin {a.margin:g}, ceiling {a.ceiling:g}, "
          f"quiet margin {a.quiet_margin:g} dB, {len(agg['user'])} users")
    print(f"  user-only frames attenuated > 6 dB: {100 * m['user']:.1f}%   (of all user-only frames; "
          f"{100 * m['user_onset']:.1f}% of them within 1 s after the other voice)   [plan G3: <= 1%]")
    print(f"  other-only frames attenuated >= 10 dB: {100 * m['other_10']:.0f}%, mean attenuation {m['other_att']:.1f} dB   "
          f"[plan G5: median >= 15 dB]")
    print(f"  overlapped frames: mean attenuation {m['both']:.1f} dB (the gate decides per window, it does not separate voices)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
