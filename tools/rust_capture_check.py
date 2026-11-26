"""Run the Rust engine with a real capture endpoint as input and print stats every few seconds.

    uv run python tools/rust_capture_check.py "Microphone Array" [seconds] [target_ms] [capture_period] [mode|cycle]

`mode` is off | bypass | rnnoise | dfn3, or `cycle` to switch bypass -> dfn3 -> rnnoise -> dfn3 every 5 s.
The microphone audio goes to CABLE Input only (nothing is audible). Make sure no app uses CABLE Output as its
microphone (tools/who_uses_cable_output.py).
"""

from __future__ import annotations

import sys
import time

import cleanmymic_core as core


def main() -> int:
    name = sys.argv[1] if len(sys.argv) > 1 else "Microphone Array"
    seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 20.0
    target = float(sys.argv[3]) if len(sys.argv) > 3 else 20.0
    cper = int(sys.argv[4]) if len(sys.argv) > 4 else 128
    mode = sys.argv[5] if len(sys.argv) > 5 else "off"
    cycle = mode == "cycle"
    eng = core.PyEngine(input=name, target_ms=target, capture_period_frames=cper, mode="bypass" if cycle else mode)
    eng.start()
    t0 = time.monotonic()
    s = eng.stats()
    print(f"capture {s['capture_endpoint']!r}: {s['capture_rate']} Hz x{s['capture_channels']}, "
          f"period {s['capture_period_frames']}f (min {s['capture_min_period_frames']}f, buffer {s['capture_buffer_frames']}f), "
          f"low-latency={s['capture_low_latency']}" + (f", note: {s['capture_note']}" if s["capture_note"] else ""))
    print(f"engine mode: {eng.mode()}, internal latency (resampler + enhancer) {s['internal_latency_ms']:.1f} ms")
    sequence = ["bypass", "dfn3", "rnnoise", "dfn3"]
    last = -1
    while time.monotonic() - t0 < seconds:
        if cycle:
            k = int((time.monotonic() - t0) // 5) % len(sequence)
            if k != last:
                eng.set_mode(sequence[k])
                last = k
        time.sleep(min(2.5, seconds - (time.monotonic() - t0)) or 0.1)
        s = eng.stats()
        print(f"t={time.monotonic() - t0:4.0f}s mode={eng.mode():<7} | cap disc {s['capture_discontinuities']} "
              f"age avg/max {s['capture_age_avg_ms']:.1f}/{s['capture_age_max_ms']:.1f} ms peak {s['capture_peak']:.4f} | "
              f"trough {s['trough_ms']:.1f} ms ppm {s['ppm']:.0f} underruns {s['underruns']} dropped {s['dropped_frames']} "
              f"starved {s.get('render_starved')} skipped {s['starve_skipped_ms']:.0f} ms | frame avg/max {s['avg_frame_us']:.1f}/{s['max_frame_us']:.1f} us")
    eng.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
