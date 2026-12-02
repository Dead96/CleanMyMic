"""Speaker gate (Phase 2): lower the outgoing audio when the voice that is talking is not the enrolled user's.

Data flow: the Rust engine writes the enhanced audio (16 kHz, *before* the gate gain, so the embedder never hears its own gate)
into an analysis ring; `GateRunner` drains it every 50 ms, every `hop_s` embeds the last `window_s` of *voiced* audio with the
speaker model (`cleanmymic.speaker`), compares it to the user's voiceprint and sets the engine's gate gain. The decisions are made
by `GateLogic`, a plain state machine (no audio, no model) so it can be tested with score sequences.

Design choices (see docs/results.md, Phase 2):
  * The gate is open by default and closes only after `close_hops` consecutive "not you" scores: clipping the user's own first
    words is worse than letting the first moment of someone else's sentence through.
  * It reopens at once on a "you" score, on a clear level jump over the other voice (the user's boom mic is louder), and after
    `rest_s` of nobody talking (so the next utterance starts with the gate open).
  * Closed means attenuated by `depth_db`, not muted, and the gain follows a smoother in the engine (no clicks, no choppy gating).
  * It decides per window. It does not separate two voices that overlap; it only stops a voice that is not yours from passing
    when you are silent.
  * The voiceprint is biometric: it lives in %APPDATA%\\CleanMyMic\\voiceprint.npz, can be deleted from the tray menu and never
    leaves the machine.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .speaker import SAMPLE_RATE, SpeakerEmbedder, cosine

log = logging.getLogger("cleanmymic")

FRAME = SAMPLE_RATE // 100  # 10 ms
MODEL_NAME = "voxceleb_CAM++.onnx"
ENROL_SECONDS = 30.0
ENROL_MIN_VOICED_S = 12.0
# Highest "not you" threshold ever used. Calibrated on a read-aloud enrolment the threshold came out at 0.35, but in a real call the
# user's own conversational speech scored 0.13-0.33 and the gate closed on it (2026-11-30). A lower ceiling trades some attenuation of
# other voices for not cutting the user.
CLOSE_CEILING = 0.22


@dataclass
class GateParams:
    window_s: float = 1.0  # speech analysed per decision
    hop_s: float = 0.25  # a decision every hop
    min_voiced_s: float = 0.4  # less voiced audio than this in the window: no score
    voiced_floor_db: float = -55.0  # a 10 ms frame below this level (dBFS rms) is not speech
    close_hops: int = 5  # consecutive "not you" decisions needed to close (1.25 s)
    rest_s: float = 0.8  # nobody talking for this long: gate opens
    level_jump_db: float = 8.0  # while closed, a voice this much louder than the other voice reopens the gate
    quiet_margin_db: float = 8.0  # a "not you" score only counts when the voice is this far below the user's usual level
    ref_alpha: float = 0.1  # how fast the user's usual level follows the confidently recognised windows
    depth_db: float = 25.0  # attenuation while closed
    close_thr: float = 0.25  # cosine below this: not you (overridden by the voiceprint's calibration)
    open_thr: float = 0.32  # cosine at or above this: you


class GateLogic:
    """Open/closed state machine fed with one (score, level) pair per hop. `score` is None when there was not enough speech."""

    def __init__(self, p: GateParams, ref_db: float | None = None) -> None:
        self.p = p
        self.closed = False
        self.bad = 0
        self.quiet_s = 0.0
        self.other_db: float | None = None
        self.ref_db = ref_db  # the user's usual speech level (dBFS, mean power of voiced audio), from the enrolment

    def step(self, score: float | None, level_db: float | None, window_db: float | None = None) -> bool:
        """`level_db`: level of the last hop's speech; `window_db`: level of the whole analysed window's speech."""
        p = self.p
        if score is None:
            self.quiet_s += p.hop_s
            if self.closed and self.quiet_s >= p.rest_s:
                self._open()
            return self.closed
        self.quiet_s = 0.0
        if self.closed:
            if score >= p.open_thr:
                self._open()
            elif level_db is not None:
                if self.other_db is not None and level_db >= self.other_db + p.level_jump_db:
                    self._open()
                else:
                    self.other_db = level_db if self.other_db is None else 0.7 * self.other_db + 0.3 * level_db
        elif score < p.close_thr:
            # Someone as loud as the user is more likely the user (the boom microphone is much closer to them than to anybody
            # else): a low score on such a window is not trusted, and does not count towards closing.
            quieter = self.ref_db is None or window_db is None or window_db <= self.ref_db - p.quiet_margin_db
            if quieter:
                self.bad += 1
                if self.bad >= p.close_hops:
                    self.closed = True
                    self.other_db = level_db
        else:
            self.bad = 0
            if score >= p.open_thr and window_db is not None:
                self.ref_db = window_db if self.ref_db is None else (1 - p.ref_alpha) * self.ref_db + p.ref_alpha * window_db
        return self.closed

    def _open(self) -> None:
        self.closed = False
        self.bad = 0
        self.other_db = None

    def gain(self) -> float:
        return 10 ** (-self.p.depth_db / 20) if self.closed else 1.0


def frame_levels_db(x: np.ndarray) -> np.ndarray:
    """RMS level of each 10 ms frame in dBFS (partial last frame dropped)."""
    n = len(x) // FRAME
    if n == 0:
        return np.zeros(0)
    fr = x[: n * FRAME].reshape(n, FRAME).astype(np.float64)
    return 10 * np.log10(np.mean(fr * fr, axis=1) + 1e-12)


def voiced_mask(x: np.ndarray, floor_db: float, hangover: int = 2) -> np.ndarray:
    """Boolean per 10 ms frame: above the floor, widened by `hangover` frames each side (keeps weak word edges)."""
    m = frame_levels_db(x) > floor_db
    if hangover and m.any():
        k = np.ones(2 * hangover + 1, dtype=bool)
        m = np.convolve(m, k, mode="same")
    return m


def voiced_audio(x: np.ndarray, floor_db: float) -> np.ndarray:
    """The speech frames of `x`, concatenated (pauses and digital silence removed)."""
    m = voiced_mask(x, floor_db)
    n = len(m)
    if n == 0 or not m.any():
        return np.zeros(0, dtype=np.float32)
    return x[: n * FRAME].reshape(n, FRAME)[m].reshape(-1).astype(np.float32)


# ---- voiceprint ---------------------------------------------------------------------------------------------------------------


@dataclass
class VoicePrint:
    embedding: np.ndarray
    close_thr: float
    open_thr: float
    seconds: float = 0.0
    created: float = field(default_factory=time.time)
    level_db: float | None = None  # usual speech level while recording (dBFS, mean power of voiced audio)

    @staticmethod
    def path() -> Path:
        from .settings import app_dir

        return app_dir() / "voiceprint.npz"

    def save(self, path: Path | None = None) -> None:
        p = path or self.path()
        tmp = p.with_suffix(".tmp.npz")
        np.savez(tmp, embedding=self.embedding.astype(np.float32), close_thr=self.close_thr, open_thr=self.open_thr,
                 seconds=self.seconds, created=self.created, level_db=np.nan if self.level_db is None else self.level_db)
        tmp.replace(p)

    @classmethod
    def load(cls, path: Path | None = None) -> VoicePrint | None:
        p = path or cls.path()
        try:
            with np.load(p) as z:
                lvl = float(z["level_db"]) if "level_db" in z.files else float("nan")
                return cls(embedding=z["embedding"].astype(np.float32), close_thr=float(z["close_thr"]),
                           open_thr=float(z["open_thr"]), seconds=float(z["seconds"]), created=float(z["created"]),
                           level_db=None if np.isnan(lvl) else lvl)
        except (OSError, KeyError, ValueError):
            return None

    @classmethod
    def delete(cls, path: Path | None = None) -> bool:
        try:
            (path or cls.path()).unlink()
            return True
        except OSError:
            return False


def speech_level_db(speech: np.ndarray) -> float:
    return float(10 * np.log10(np.mean(speech.astype(np.float64) ** 2) + 1e-12))


def thresholds_from_scores(scores: np.ndarray, margin: float = 0.10, ceiling: float = CLOSE_CEILING) -> tuple[float, float]:
    """Close/open thresholds from how the user's own 1 s windows score against their voiceprint.

    The user's p5 is the lowest score their own voice normally gets; "not you" is declared well below it. Clamped so a poor
    enrolment cannot produce a gate that never closes (floor) or one that closes on the user's own voice (ceiling)."""
    p5 = float(np.percentile(scores, 5)) if len(scores) else 0.4
    close = float(np.clip(p5 - margin, 0.15, ceiling))
    return close, close + 0.07


def make_voiceprint(speech: np.ndarray, embedder: SpeakerEmbedder, p: GateParams | None = None, margin: float = 0.10,
                    ceiling: float = CLOSE_CEILING) -> VoicePrint:
    """Voiceprint from `speech` (16 kHz, the user talking, recorded through the real chain). Raises ValueError if too short.

    The centroid comes from the first two thirds; the last third calibrates the thresholds (scoring windows against a centroid
    they were part of would flatter them); the stored vector then uses everything."""
    p = p or GateParams()
    v = voiced_audio(speech, p.voiced_floor_db)
    if len(v) < ENROL_MIN_VOICED_S * SAMPLE_RATE:
        raise ValueError(f"only {len(v) / SAMPLE_RATE:.0f} s of speech found, need at least {ENROL_MIN_VOICED_S:.0f} s")
    cut = int(len(v) * 2 / 3)
    ref = embedder.embed(v[:cut])
    win = int(p.window_s * SAMPLE_RATE)
    scores = np.array([cosine(embedder.embed(v[i:i + win]), ref) for i in range(cut, len(v) - win + 1, win // 2)])
    close, open_ = thresholds_from_scores(scores, margin, ceiling)
    return VoicePrint(embedding=embedder.embed(v), close_thr=close, open_thr=open_, seconds=len(v) / SAMPLE_RATE,
                      level_db=speech_level_db(v))


def find_model(configured: str = "") -> Path | None:
    """The speaker model file: the configured path, then %APPDATA%\\CleanMyMic\\models, then the repository's data/ folder."""
    from .settings import app_dir

    cands = [Path(configured)] if configured else []
    cands.append(app_dir() / "models" / MODEL_NAME)
    cands.append(Path(__file__).resolve().parents[2] / "data" / "models" / "wespeaker_campplus" / MODEL_NAME)
    return next((c for c in cands if c.is_file()), None)


# ---- real-time runner ---------------------------------------------------------------------------------------------------------


class GateRunner:
    """Background thread: analysis audio in, gate gain out. `engine` is the native PyEngine (or anything with its gate methods)."""

    def __init__(self, engine, embedder: SpeakerEmbedder, voiceprint: VoicePrint, params: GateParams | None = None) -> None:
        self.engine = engine
        self.embedder = embedder
        self.vp = voiceprint
        self.p = params or GateParams()
        # A voiceprint recorded with an older, higher ceiling is capped too (see CLOSE_CEILING); open stays close + 0.07 at most.
        self.p.close_thr = min(voiceprint.close_thr, CLOSE_CEILING)
        self.p.open_thr = min(voiceprint.open_thr, self.p.close_thr + 0.07)
        self.logic = GateLogic(self.p, voiceprint.level_db)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.score: float | None = None
        self.error = ""
        self.closed_s = 0.0  # time spent closed, for the log
        self.total_s = 0.0
        self.last_embed_ms = 0.0
        self._scores: list[float] = []  # scores since the last `take_summary`, for the log
        self._closes = 0
        # Optional observer called after every decision with (score, level_db, window_db, closed, gain); used by the test
        # recording to log what the gate decided. It must never break the gate.
        self.on_hop: Callable[[float | None, float | None, float | None, bool, float], None] | None = None
        self._buf = np.zeros(0, dtype=np.float32)
        self._pending = 0

    @property
    def closed(self) -> bool:
        return self.logic.closed

    def take_summary(self) -> tuple[int, float | None, float | None, int]:
        """(decisions with a score, median, 10th percentile, closures) since the previous call; starts a new period."""
        scores, closes = self._scores, self._closes
        self._scores, self._closes = [], 0
        if not scores:
            return 0, None, None, closes
        return len(scores), float(np.median(scores)), float(np.percentile(scores, 10)), closes

    def start(self) -> None:
        self.engine.gate_tap(True)
        self.engine.read_gate_audio()  # drop whatever a previous run left in the ring
        self._thread = threading.Thread(target=self._run, name="cmm-gate", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        with contextlib.suppress(Exception):  # the engine may already be gone
            self.engine.set_gate_gain(1.0)
            self.engine.gate_tap(False)

    def process(self, new: np.ndarray) -> None:
        """Feed analysis audio (any amount); makes one decision per `hop_s` of it. At most a few hops per call in real use."""
        hop_n = int(self.p.hop_s * SAMPLE_RATE)
        win_n = int(self.p.window_s * SAMPLE_RATE)
        if len(new):
            self._pending += len(new)
            self._buf = np.concatenate([self._buf, new])[-(3 * win_n + len(new)):]
        while self._pending >= hop_n:
            self._pending -= hop_n
            # The decision looks at the window that ended `pending` samples ago, so a long `new` is still analysed in order.
            end = len(self._buf) - self._pending
            self._hop(self._buf[:end], hop_n, win_n)
        self._buf = self._buf[-3 * win_n:]

    def _run(self) -> None:
        try:
            while not self._stop.wait(0.05):
                self.process(np.asarray(self.engine.read_gate_audio(), dtype=np.float32))
        except Exception as e:  # noqa: BLE001 - a broken gate must never break the call: fail open
            self.error = str(e)
            log.warning("speaker gate stopped: %s", e)
            with contextlib.suppress(Exception):
                self.engine.set_gate_gain(1.0)

    def _hop(self, buf: np.ndarray, hop_n: int, win_n: int) -> None:
        window = buf[-win_n:]
        speech = voiced_audio(window, self.p.voiced_floor_db)
        score = None
        window_db = None
        if len(speech) >= self.p.min_voiced_s * SAMPLE_RATE:
            window_db = speech_level_db(speech)
            t0 = time.perf_counter()
            score = cosine(self.embedder.embed(speech), self.vp.embedding)
            self.last_embed_ms = (time.perf_counter() - t0) * 1000
        recent = voiced_audio(buf[-hop_n:], self.p.voiced_floor_db)
        level = speech_level_db(recent) if len(recent) else None
        was = self.logic.closed
        closed = self.logic.step(score, level, window_db)
        self.score = score
        if score is not None:
            self._scores.append(score)
        if closed and not was:
            self._closes += 1
        gain = self.logic.gain()
        self.engine.set_gate_gain(gain)
        if self.on_hop is not None:
            with contextlib.suppress(Exception):
                self.on_hop(score, level, window_db, closed, gain)
        self.total_s += self.p.hop_s
        self.closed_s += self.p.hop_s if closed else 0.0
        if closed != was:
            log.info("speaker gate %s (score %s, level %s dB)", "CLOSED" if closed else "open",
                     "-" if score is None else f"{score:.2f}", "-" if level is None else f"{level:.0f}")


def record_enrolment(engine, seconds: float = ENROL_SECONDS, progress=None, stop: threading.Event | None = None,
                     params: GateParams | None = None) -> np.ndarray:
    """Collects `seconds` of voiced speech from the analysis ring (blocks; call from a helper thread).

    `progress(fraction)` is called while recording. Returns the collected 16 kHz audio (silence included)."""
    p = params or GateParams()
    engine.gate_tap(True)
    engine.read_gate_audio()
    chunks: list[np.ndarray] = []
    voiced = 0.0
    try:
        while voiced < seconds and not (stop is not None and stop.is_set()):
            time.sleep(0.1)
            new = np.asarray(engine.read_gate_audio(), dtype=np.float32)
            if len(new):
                chunks.append(new)
                voiced += float(voiced_mask(new, p.voiced_floor_db, hangover=0).sum()) / 100
                if progress is not None:
                    progress(min(1.0, voiced / seconds))
    finally:
        engine.gate_tap(False)
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
