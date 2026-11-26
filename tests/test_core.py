import numpy as np

from cleanmymic.drift import DriftController
from cleanmymic.resample import FRAME, StreamResampler
from cleanmymic.ring import Ring


def test_ring_wraparound_and_order():
    r = Ring(10)
    assert r.write(np.arange(7, dtype=np.float32)) == 7
    assert list(r.read(5)) == [0, 1, 2, 3, 4]
    assert r.write(np.arange(7, 14, dtype=np.float32)) == 7  # wraps
    assert list(r.read(9)) == [5, 6, 7, 8, 9, 10, 11, 12, 13]
    assert r.available() == 0


def test_ring_overflow_reports_partial_write():
    r = Ring(4)
    assert r.write(np.ones(6, dtype=np.float32)) == 4
    assert r.write(np.ones(1, dtype=np.float32)) == 0
    assert len(r.read(10)) == 4


def test_resampler_16k_to_48k_frames_and_frequency():
    rs = StreamResampler(16_000)
    t = np.arange(16_000 * 2) / 16_000
    x = np.sin(2 * np.pi * 1000 * t).astype(np.float32)
    frames = []
    for i in range(0, len(x), 160):
        frames += rs.push(x[i : i + 160])
    assert all(len(f) == FRAME for f in frames)
    # ~3x the samples (within a few frames of latency)
    assert abs(len(frames) * FRAME - 3 * len(x)) < 6 * FRAME
    y = np.concatenate(frames)[48_000:]  # skip the start-up transient
    spec = np.abs(np.fft.rfft(y * np.hanning(len(y))))
    peak_hz = np.argmax(spec) * 48_000 / len(y)
    assert abs(peak_hz - 1000) < 20


def test_drift_controller_converges_and_tracks_ppm():
    # Producer clock runs 300 ppm FAST relative to the consumer: fill grows unless corrected.
    target, rate = 1440.0, 48_000
    ctl = DriftController(target=target)
    fill = target
    true_ppm = 300e-6
    for _ in range(200_000):  # 10 ms steps -> ~33 min
        produced = 480 * (1 + true_ppm) * ctl.factor
        fill += produced - 480
        ctl.update(fill)
    assert abs(fill - target) < 20, fill
    assert abs(ctl.ppm - (-300)) < 40, ctl.ppm  # factor settles near 1 - 300 ppm
    assert rate  # silence unused warning
