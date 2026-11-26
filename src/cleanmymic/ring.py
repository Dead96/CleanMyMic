"""Single-producer / single-consumer float32 ring buffer.

One thread writes, one thread reads. The write/read counters are plain ints that only their
owner mutates, so no lock is needed under the GIL (and the audio callbacks never block).
"""

from __future__ import annotations

import numpy as np


class Ring:
    def __init__(self, capacity: int) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self._buf = np.zeros(capacity, dtype=np.float32)
        self._cap = capacity
        self._w = 0  # total samples ever written (producer-owned)
        self._r = 0  # total samples ever read (consumer-owned)

    @property
    def capacity(self) -> int:
        return self._cap

    def available(self) -> int:
        return self._w - self._r

    def space(self) -> int:
        return self._cap - self.available()

    def write(self, x: np.ndarray) -> int:
        """Write as many samples of 1-D `x` as fit; return how many were written."""
        n = min(len(x), self.space())
        if n <= 0:
            return 0
        i = self._w % self._cap
        first = min(n, self._cap - i)
        self._buf[i : i + first] = x[:first]
        if n > first:
            self._buf[: n - first] = x[first:n]
        self._w += n  # publish last
        return n

    def read(self, n: int) -> np.ndarray:
        """Read up to `n` samples (fewer if not available). Returns a copy."""
        n = min(n, self.available())
        out = np.empty(n, dtype=np.float32)
        if n <= 0:
            return out
        i = self._r % self._cap
        first = min(n, self._cap - i)
        out[:first] = self._buf[i : i + first]
        if n > first:
            out[first:] = self._buf[: n - first]
        self._r += n  # publish last
        return out
