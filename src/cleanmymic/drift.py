"""PI controller that keeps the output ring at a target fill by nudging the resampling ratio.

Input and output devices run on independent clocks, so a fixed ratio slowly drains or floods the
output ring. The controller measures the (smoothed) fill and returns a ratio factor close to 1.0
(clamped to +-`max_ppm`), which is multiplied into the resampler ratio on every call.
"""

from __future__ import annotations


class DriftController:
    def __init__(
        self,
        target: float,
        kp: float = 3.5e-6,  # damping ~1 (was 1e-6 / 2e-9 = 0.25: swung after bursts); see crates/.../drift.rs
        ki: float = 1.5e-9,
        max_ppm: float = 5000.0,
        smoothing: float = 0.02,
    ) -> None:
        self.target = target
        self._kp = kp
        self._ki = ki
        self._max = max_ppm * 1e-6
        # Clocks can differ by several hundred ppm (measured ~540 ppm between QPC and CABLE's clock):
        # the integral must be able to hold almost the whole range on its own.
        self._int_max = 0.9 * self._max
        self._alpha = smoothing
        self._fill: float | None = None
        self._integral = 0.0
        self.factor = 1.0

    @property
    def ppm(self) -> float:
        return (self.factor - 1.0) * 1e6

    @property
    def smoothed_fill(self) -> float:
        return self.target if self._fill is None else self._fill

    def update(self, fill_samples: float) -> float:
        """Feed the current output-ring fill; return the ratio factor to use next."""
        if self._fill is None:
            self._fill = float(fill_samples)
        else:
            self._fill += self._alpha * (fill_samples - self._fill)
        err = self._fill - self.target  # >0: too much buffered -> produce fewer samples
        # Conditional integration (anti-windup): while the output is saturated, only integrate if it
        # moves the integral back towards zero; otherwise a start-up transient parks the integral at
        # its limit and the controller then hunts for tens of seconds.
        if self._ki:
            saturated = abs(self._kp * err + self._ki * (self._integral + err)) > self._max
            if not saturated or self._integral * err < 0:
                self._integral += err
            limit = self._int_max / self._ki
            self._integral = max(-limit, min(limit, self._integral))
        corr = self._kp * err + self._ki * self._integral
        corr = max(-self._max, min(self._max, corr))
        self.factor = 1.0 - corr
        return self.factor
