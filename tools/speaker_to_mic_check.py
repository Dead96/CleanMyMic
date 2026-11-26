"""Does the laptop speaker reach the laptop mic at all? Plays a short 1 kHz tone and a click, records the mic natively.

    uv run python tools/speaker_to_mic_check.py ["mic name"] ["speaker name"]
"""

from __future__ import annotations

import sys
import threading
import time

import cleanmymic_core as core
import numpy as np
import sounddevice as sd

from cleanmymic.measure import _speaker_index


def main() -> int:
    mic = sys.argv[1] if len(sys.argv) > 1 else "Microphone Array"
    speaker = sys.argv[2] if len(sys.argv) > 2 else "Speakers (Realtek"
    spk = _speaker_index(speaker)
    rate = int(sd.query_devices(spk)["default_samplerate"])
    chans = min(2, sd.query_devices(spk)["max_output_channels"])
    t = np.arange(int(0.3 * rate)) / rate
    tone = np.tile((0.3 * np.sin(2 * np.pi * 1000 * t) * np.hanning(len(t))).astype(np.float32)[:, None], (1, chans))
    n = int(0.004 * rate)
    click = np.tile((np.random.default_rng(1).standard_normal(n) * np.hanning(n) * 0.8).astype(np.float32)[:, None], (1, chans))

    result: list = []
    th = threading.Thread(target=lambda: result.append(core.capture_samples(mic, 7.0)))
    th.start()
    time.sleep(2.0)
    t_tone = time.perf_counter()
    sd.play(tone, rate, device=spk, extra_settings=sd.WasapiSettings(auto_convert=True))
    time.sleep(1.5)
    t_click = time.perf_counter()
    sd.play(click, rate, device=spk, extra_settings=sd.WasapiSettings(auto_convert=True))
    th.join()
    info, samples = result[0]
    x = np.asarray(samples, dtype=np.float32)
    sr = info["rate"]
    t0 = 2.0 - 0.0  # capture started ~at thread start; windows are relative to it
    def win(a, b):
        seg = x[int(a * sr): int(b * sr)]
        return float(np.max(np.abs(seg))) if seg.size else 0.0
    print(f"mic {info['endpoint']!r} {sr} Hz, {len(x) / sr:.1f} s captured")
    print(f"  background (0.0-1.8 s):        peak {win(0.0, 1.8):.4f}")
    print(f"  during the 1 kHz tone (2.0-2.6 s): peak {win(2.0, 2.6):.4f}")
    print(f"  between (3.0-3.4 s):           peak {win(3.0, 3.4):.4f}")
    print(f"  around the click (3.5-4.2 s):  peak {win(3.5, 4.2):.4f}")
    _ = (t_tone, t_click, t0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
