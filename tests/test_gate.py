"""Speaker gate: decision logic on score sequences, speech selection, voiceprint storage and the runner with fake audio."""

from __future__ import annotations

import numpy as np

from cleanmymic.gate import (
    CLOSE_CEILING,
    FRAME,
    GateLogic,
    GateParams,
    GateRunner,
    VoicePrint,
    make_voiceprint,
    thresholds_from_scores,
    voiced_audio,
    voiced_mask,
)
from cleanmymic.speaker import SAMPLE_RATE

# the mechanics are tested with explicit numbers, whatever the shipped defaults are
P = GateParams(close_thr=0.25, open_thr=0.32, close_hops=3, quiet_margin_db=5.0)


def run(logic: GateLogic, steps: list[tuple]) -> list[bool]:
    """Each step is (score, hop level) or (score, hop level, window level)."""
    return [logic.step(*st) for st in steps]


def test_gate_starts_open_and_stays_open_for_the_user():
    g = GateLogic(P)
    assert run(g, [(0.6, -25.0)] * 20) == [False] * 20


def test_gate_closes_only_after_consecutive_bad_scores():
    g = GateLogic(P)
    assert run(g, [(0.1, -40.0), (0.1, -40.0), (0.6, -25.0), (0.1, -40.0), (0.1, -40.0)]) == [False] * 5  # never 3 in a row
    assert run(g, [(0.1, -40.0)]) == [True]


def test_scores_between_the_thresholds_neither_close_nor_open():
    g = GateLogic(P)
    assert run(g, [(0.28, -30.0)] * 10) == [False] * 10  # open stays open
    g.closed = True
    assert run(g, [(0.28, -40.0)] * 10) == [True] * 10  # closed stays closed


def test_gate_reopens_on_the_users_voice_and_on_a_level_jump():
    g = GateLogic(P)
    run(g, [(0.1, -40.0)] * 3)
    assert g.closed
    assert run(g, [(0.1, -40.0), (0.1, -39.0)]) == [True, True]
    assert run(g, [(0.1, -28.0)]) == [False]  # 12 dB over the other voice: the user started talking, no embedding needed
    run(g, [(0.1, -40.0)] * 3)
    assert g.closed
    assert run(g, [(0.5, -40.0)]) == [False]  # recognised


def test_gate_reopens_after_rest_so_the_next_sentence_starts_open():
    g = GateLogic(P)
    run(g, [(0.1, -40.0)] * 3)
    assert g.closed
    out = run(g, [(None, None)] * 4)  # 4 x 0.25 s of nobody talking, rest_s is 0.8
    assert out == [True, True, True, False]


def test_pauses_alone_do_not_close_the_gate_and_do_not_reset_the_evidence():
    g = GateLogic(P)
    assert run(g, [(None, None)] * 20) == [False] * 20
    # a short pause between "not you" scores is the same other voice: the three still add up (a "you" score would reset them)
    assert run(g, [(0.1, -40.0), (0.1, -40.0), (None, None), (None, None), (0.1, -40.0)])[-1] is True


def test_gain_follows_the_state():
    g = GateLogic(P)
    assert g.gain() == 1.0
    g.closed = True
    assert abs(20 * np.log10(g.gain()) + P.depth_db) < 1e-6


def test_voiced_selection_drops_digital_silence_and_keeps_word_edges():
    rng = np.random.default_rng(0)
    speech = (0.1 * rng.standard_normal(SAMPLE_RATE)).astype(np.float32)
    x = np.concatenate([np.zeros(SAMPLE_RATE, np.float32), speech, np.zeros(SAMPLE_RATE, np.float32)])
    m = voiced_mask(x, -55.0)
    assert m[: 90].sum() == 0 and m[110:190].all() and m[215:].sum() == 0
    v = voiced_audio(x, -55.0)
    assert SAMPLE_RATE <= len(v) <= SAMPLE_RATE + 6 * FRAME
    assert len(voiced_audio(np.zeros(SAMPLE_RATE, np.float32), -55.0)) == 0


def test_thresholds_follow_the_users_own_scores_and_are_clamped():
    close, open_ = thresholds_from_scores(np.full(50, 0.70))
    assert close == CLOSE_CEILING and open_ > close  # ceiling
    close, _ = thresholds_from_scores(np.full(50, 0.20))
    assert close == 0.15  # floor
    close, open_ = thresholds_from_scores(np.linspace(0.42, 0.75, 50))
    assert 0.15 < close < CLOSE_CEILING + 1e-9 and abs(open_ - close - 0.07) < 1e-9


def test_voiceprint_roundtrip_and_delete(tmp_path):
    vp = VoicePrint(embedding=np.arange(8, dtype=np.float32), close_thr=0.3, open_thr=0.37, seconds=21.0)
    path = tmp_path / "vp.npz"
    vp.save(path)
    back = VoicePrint.load(path)
    assert back is not None and np.array_equal(back.embedding, vp.embedding) and back.close_thr == 0.3
    assert VoicePrint.delete(path) and VoicePrint.load(path) is None and not VoicePrint.delete(path)


class FakeEmbedder:
    """'User' audio has amplitude about 0.1, 'other' about 0.03: the embedding is a unit vector pointing at one of two axes."""

    def embed(self, wave):
        user = float(np.mean(np.abs(wave))) > 0.06
        return np.array([1.0, 0.0] if user else [0.0, 1.0], dtype=np.float32)


class FakeGateEngine:
    def __init__(self):
        self.gains: list[float] = []
        self.tap = None

    def gate_tap(self, on):
        self.tap = on

    def read_gate_audio(self):
        return []

    def set_gate_gain(self, g):
        self.gains.append(g)


def speech(amp: float, seconds: float, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return (amp * np.sign(rng.standard_normal(int(seconds * SAMPLE_RATE)))).astype(np.float32)


def feed(runner: GateRunner, x: np.ndarray, chunk: int = 800) -> None:
    for i in range(0, len(x), chunk):
        runner.process(x[i:i + chunk])


def test_runner_closes_for_another_voice_and_opens_for_the_user():
    eng = FakeGateEngine()
    vp = VoicePrint(embedding=np.array([1.0, 0.0], dtype=np.float32), close_thr=0.3, open_thr=0.4)
    r = GateRunner(eng, FakeEmbedder(), vp, GateParams())
    feed(r, speech(0.1, 3.0))  # the user talks
    assert not r.closed and min(eng.gains) == 1.0
    feed(r, speech(0.03, 4.0, seed=1))  # someone else talks, quieter
    assert r.closed and eng.gains[-1] < 0.1
    feed(r, speech(0.1, 2.0, seed=2))  # the user again
    assert not r.closed and eng.gains[-1] == 1.0


def test_runner_never_scores_digital_silence():
    class Boom(FakeEmbedder):
        def embed(self, wave):
            raise AssertionError("embedded silence")

    eng = FakeGateEngine()
    vp = VoicePrint(embedding=np.array([1.0, 0.0], dtype=np.float32), close_thr=0.3, open_thr=0.4)
    r = GateRunner(eng, Boom(), vp, GateParams())
    feed(r, np.zeros(5 * SAMPLE_RATE, np.float32))
    assert not r.closed and all(g == 1.0 for g in eng.gains)


def test_runner_makes_one_decision_per_hop_whatever_the_chunk_size():
    for chunk in (160, 800, 16000):
        eng = FakeGateEngine()
        vp = VoicePrint(embedding=np.array([1.0, 0.0], dtype=np.float32), close_thr=0.3, open_thr=0.4)
        r = GateRunner(eng, FakeEmbedder(), vp, GateParams())
        feed(r, speech(0.1, 4.0), chunk=chunk)
        assert len(eng.gains) == 16, chunk


def test_make_voiceprint_needs_enough_speech_and_calibrates():
    class Emb:
        def embed(self, wave):
            return np.array([1.0, 0.0], dtype=np.float32)  # every window matches: scores are 1.0

    import pytest

    with pytest.raises(ValueError, match="need at least"):
        make_voiceprint(speech(0.1, 5.0), Emb())
    vp = make_voiceprint(speech(0.1, 20.0), Emb())
    assert vp.close_thr == CLOSE_CEILING and vp.seconds > 12


def test_a_low_score_on_a_voice_as_loud_as_the_user_does_not_close_the_gate():
    g = GateLogic(P, ref_db=-25.0)
    assert run(g, [(0.1, -26.0, -26.0)] * 10) == [False] * 10  # as loud as the user: probably the user, not trusted
    assert run(g, [(0.1, -40.0, -40.0)] * 3) == [False, False, True]  # 15 dB quieter: someone else, three hops close it


def test_the_users_usual_level_follows_recognised_windows():
    g = GateLogic(P, ref_db=-25.0)
    run(g, [(0.6, -35.0, -35.0)] * 60)  # the user got quieter (moved the microphone) and is still recognised
    assert -37.0 < g.ref_db < -33.0
    assert run(g, [(0.1, -36.0, -36.0)] * 3)[-1] is False  # now -36 dB is the user's own level


def test_voiceprint_keeps_the_level_and_old_files_without_it_still_load(tmp_path):
    vp = VoicePrint(embedding=np.ones(4, dtype=np.float32), close_thr=0.3, open_thr=0.37, level_db=-27.5)
    vp.save(tmp_path / "a.npz")
    assert VoicePrint.load(tmp_path / "a.npz").level_db == -27.5
    np.savez(tmp_path / "old.npz", embedding=np.ones(4, dtype=np.float32), close_thr=0.3, open_thr=0.37, seconds=1.0, created=0.0)
    assert VoicePrint.load(tmp_path / "old.npz").level_db is None


def test_runner_caps_the_thresholds_of_an_older_voiceprint():
    # recorded when the ceiling was 0.35: in a real call the user's own speech scored 0.13-0.33 and was cut
    vp = VoicePrint(embedding=np.array([1.0, 0.0], dtype=np.float32), close_thr=0.35, open_thr=0.42)
    r = GateRunner(FakeGateEngine(), FakeEmbedder(), vp, GateParams())
    assert r.p.close_thr == CLOSE_CEILING and abs(r.p.open_thr - (CLOSE_CEILING + 0.07)) < 1e-9
    vp = VoicePrint(embedding=np.array([1.0, 0.0], dtype=np.float32), close_thr=0.18, open_thr=0.25)
    assert GateRunner(FakeGateEngine(), FakeEmbedder(), vp, GateParams()).p.close_thr == 0.18  # a lower one is kept


def test_a_short_stretch_of_low_scores_does_not_close_the_gate():
    quiet_not_you = (0.10, -45.0, -45.0)
    assert GateParams().close_hops >= 5 and GateParams().quiet_margin_db >= 8.0  # cautious on purpose: see CLOSE_CEILING
    hops = GateParams().close_hops
    g = GateLogic(GateParams(close_thr=0.22, open_thr=0.29), ref_db=-25.0)  # the shipped defaults
    assert not any(run(g, [quiet_not_you] * (hops - 1)))  # a stretch of doubt shorter than that: nothing happens
    g.step(0.6, -30.0, -30.0)  # ...and one recognised window starts the count again
    assert not any(run(g, [quiet_not_you] * (hops - 1)))
    assert run(g, [quiet_not_you] * hops)[-1]  # a long enough stretch does close


def test_take_summary_reports_scores_and_closures_and_resets():
    eng = FakeGateEngine()
    vp = VoicePrint(embedding=np.array([1.0, 0.0], dtype=np.float32), close_thr=0.3, open_thr=0.4)
    r = GateRunner(eng, FakeEmbedder(), vp, GateParams())
    assert r.take_summary() == (0, None, None, 0)
    feed(r, speech(0.1, 3.0))
    feed(r, speech(0.03, 4.0, seed=1))
    n, median, p10, closes = r.take_summary()
    assert n > 10 and median is not None and p10 is not None and p10 <= median and closes == 1
    assert r.take_summary() == (0, None, None, 0)


def test_on_hop_observer_sees_every_decision_and_cannot_break_the_gate():
    eng = FakeGateEngine()
    vp = VoicePrint(embedding=np.array([1.0, 0.0], dtype=np.float32), close_thr=0.3, open_thr=0.4)
    r = GateRunner(eng, FakeEmbedder(), vp, GateParams())
    seen = []
    r.on_hop = lambda score, level, window, closed, gain: seen.append((score, closed, gain))
    feed(r, speech(0.1, 3.0))
    feed(r, speech(0.03, 4.0, seed=1))
    assert len(seen) == r.total_s / r.p.hop_s and any(c for _, c, _ in seen) and any(not c for _, c, _ in seen)
    assert all(0.0 < g <= 1.0 for _, _, g in seen)

    def boom(*_):
        raise RuntimeError("observer failed")

    r.on_hop = boom
    feed(r, speech(0.1, 2.0))  # the gate keeps deciding
    assert r.error == "" and eng.gains
