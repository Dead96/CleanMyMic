"""Debug the acoustic click test: print raw levels at the mic (Rust capture) and on CABLE Output around each click.

    uv run python tools/click_debug.py "Microphone Array" [clicks]
"""

from __future__ import annotations

import sys
import time

import cleanmymic_core as core
import numpy as np
import sounddevice as sd

from cleanmymic.devices import find_capture_device
from cleanmymic.measure import _speaker_index


def main() -> int:
    mic = sys.argv[1] if len(sys.argv) > 1 else "Microphone Array"
    n_clicks = int(sys.argv[2]) if len(sys.argv) > 2 else 6
    spk = _speaker_index("Speakers (Realtek")
    info = sd.query_devices(spk)
    rate = int(info["default_samplerate"])
    n = int(0.004 * rate)
    burst = (np.random.default_rng(1).standard_normal(n) * np.hanning(n) * 0.8).astype(np.float32)
    click = np.tile(burst[:, None], (1, min(2, info["max_output_channels"])))

    mon_dev = find_capture_device("CABLE Output")
    rec: list[tuple[float, float, float]] = []  # (perf_counter, max|x|, max|diff|)
    prev = [0.0]

    def cb(indata, frames, _t, _s):
        x = indata[:, 0]
        d = np.abs(np.diff(x, prepend=prev[0]))
        prev[0] = float(x[-1])
        rec.append((time.perf_counter(), float(np.max(np.abs(x))), float(d.max())))

    mon = sd.InputStream(device=mon_dev.index, samplerate=mon_dev.default_sample_rate, channels=1, dtype="float32",
                         callback=cb, latency="low", extra_settings=sd.WasapiSettings(auto_convert=True))
    eng = core.PyEngine(input=mic, target_ms=20.0)
    eng.start()
    mon.start()
    time.sleep(3.0)
    eng.arm_mic_clicks()
    plays = []
    for _ in range(n_clicks):
        plays.append(time.perf_counter())
        sd.play(click, rate, device=spk, extra_settings=sd.WasapiSettings(auto_convert=True))
        time.sleep(1.5)
    time.sleep(0.5)
    st = eng.stats()
    mic_times = eng.mic_click_times()
    eng.stop()
    mon.stop()
    mon.close()

    print(f"mic capture peak overall {st['capture_peak']:.3f}; mic detections {len(mic_times)}")
    base = np.array([r[1] for r in rec[:200]])
    print(f"monitor idle level (first 200 callbacks): max|x| median {np.median(base):.4f}, max {base.max():.4f}; "
          f"callbacks recorded {len(rec)}")
    for i, tp in enumerate(plays):
        win = [r for r in rec if tp <= r[0] <= tp + 0.6]
        if win:
            best = max(win, key=lambda r: r[2])
            print(f"click {i}: monitor in 0.6 s window: max|x| {max(r[1] for r in win):.3f}, max|diff| {best[2]:.3f} "
                  f"at +{(best[0] - tp) * 1000:.0f} ms")
        else:
            print(f"click {i}: no monitor callbacks in window")
    return 0


if __name__ == "__main__":
    sys.exit(main())
