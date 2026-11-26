"""Silent sweep of the output stream's period / queue depth: how often does the device buffer run dry?

    uv run python tools/queue_sweep.py --seconds 60

For every (period_frames, queue_periods) pair an engine runs with the paced test source (silence, no microphone) into
"CABLE Input" and the render starvation counters are read at the end. Nothing audible is produced (the input is digital
silence), so it is safe during a call. It shows how the counters behave per configuration; whether a starvation is an
audible dropout still needs ears or a recording (the skipped time is the part that is certainly lost audio).
"""

from __future__ import annotations

import argparse
import time

import cleanmymic_core as core

CONFIGS = ((128, 3), (192, 3), (256, 2), (256, 3), (320, 2), (384, 2), (480, 2))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=60.0)
    ap.add_argument("--output", default="CABLE Input")
    a = ap.parse_args()
    print(f"{'period':>6} {'queue':>5} {'queued ms':>9} | {'starved/min':>11} {'skipped ms/min':>14} {'gap>10ms':>8} {'gap max ms':>10} "
          f"{'underruns':>9}")
    for period, queue in CONFIGS:
        eng = core.PyEngine(output=a.output, in_rate=16000, mode="bypass", period_frames=period, queue_periods=queue)
        eng.start()
        eng.start_test_source()
        time.sleep(2.0)  # settle
        s0 = eng.stats()
        time.sleep(a.seconds)
        s1 = eng.stats()
        eng.stop()
        minutes = a.seconds / 60
        queued = min(queue * s1["period_frames"], s1["buffer_frames"]) / 48
        print(f"{s1['period_frames']:>6} {queue:>5} {queued:>9.1f} | {(s1['render_starved'] - s0['render_starved']) / minutes:>11.1f} "
              f"{(s1['starve_skipped_ms'] - s0['starve_skipped_ms']) / minutes:>14.1f} {s1['gap_gt10ms'] - s0['gap_gt10ms']:>8} "
              f"{s1['gap_max_ms']:>10.1f} {s1['underruns'] - s0['underruns']:>9}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
