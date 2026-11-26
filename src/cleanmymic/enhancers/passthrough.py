from __future__ import annotations

import numpy as np


class Passthrough:
    """No processing. Used to validate the audio plumbing (M1) and as the bypass path."""

    latency_samples = 0

    def process(self, frame: np.ndarray) -> np.ndarray:
        return frame
