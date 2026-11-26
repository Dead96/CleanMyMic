"""Streaming resampler that emits fixed-size frames at the model rate."""

from __future__ import annotations

import numpy as np
import samplerate

MODEL_RATE = 48_000
FRAME = 480  # 10 ms at 48 kHz
_CUSHION = 16  # samples of slack so a 1-sample-short chunk never skips a frame


def measure_lookahead(in_rate: float, out_rate: float, chunk_in: int, quality: str) -> int:
    """Output samples libsamplerate withholds in steady state (its filter lookahead)."""
    rs = samplerate.Resampler(quality, channels=1)
    zeros = np.zeros(chunk_in, dtype=np.float32)
    total, pushes = 0, 100
    for _ in range(pushes):
        total += len(rs.process(zeros, out_rate / in_rate))
    return max(0, round(pushes * chunk_in * out_rate / in_rate) - total)


class StreamResampler:
    """in_rate -> out_rate with a per-call ratio correction (used to absorb clock drift).

    Callers push fixed `chunk_in`-sample chunks (default 10 ms). The frame stage is pre-filled with
    the measured filter lookahead (+ a small cushion), so a complete frame is available right after
    every push instead of sitting ~9 ms behind in the stage.
    """

    def __init__(
        self,
        in_rate: float,
        out_rate: float = MODEL_RATE,
        frame: int = FRAME,
        quality: str = "sinc_fastest",
        chunk_in: int | None = None,
    ) -> None:
        self.nominal = out_rate / in_rate
        self._frame = frame
        self._rs = samplerate.Resampler(quality, channels=1)
        chunk_in = chunk_in or max(1, round(in_rate / 100))
        self.lookahead = measure_lookahead(in_rate, out_rate, chunk_in, quality)
        self.prefill = self.lookahead + _CUSHION
        self._stage = np.zeros(self.prefill, dtype=np.float32)

    @property
    def latency_samples(self) -> int:
        """Samples at the output rate that this stage adds (lookahead + prefill + cushion)."""
        return self.lookahead + self.prefill

    def push(self, x: np.ndarray, ratio_factor: float = 1.0) -> list[np.ndarray]:
        """Resample chunk `x` (1-D float32) and return the complete frames now available."""
        y = self._rs.process(np.ascontiguousarray(x, dtype=np.float32), self.nominal * ratio_factor)
        if y.size:
            self._stage = np.concatenate((self._stage, y.reshape(-1)))
        n = len(self._stage) // self._frame
        if n == 0:
            return []
        frames = [self._stage[k * self._frame : (k + 1) * self._frame].copy() for k in range(n)]
        self._stage = self._stage[n * self._frame :].copy()
        return frames
