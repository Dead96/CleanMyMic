"""Enhancer interface: every model (RNNoise, DeepFilterNet, TSE...) implements this."""

from __future__ import annotations

from typing import Protocol

import numpy as np


class Enhancer(Protocol):
    #: Algorithmic delay added by the enhancer, in samples at 48 kHz (for latency reports).
    latency_samples: int

    def process(self, frame: np.ndarray) -> np.ndarray:
        """Process one 480-sample (10 ms @ 48 kHz) mono float32 frame; return the same size."""
        ...
