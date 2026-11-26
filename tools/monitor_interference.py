"""Does the self-monitor (second render stream on the headphones) make the main output stream run dry more often?

    uv run python tools/monitor_interference.py --seconds 75 --period 384 --queue 2

Alternates monitor off / on / off / on with the paced silent test source (no microphone, digital silence, nothing audible)
and reads the starvation counters of the main output (CABLE Input) for each run. Alternating cancels slow drifts in system
load. Stop the tray app first or expect its own streams to add noise.
"""

from __future__ import annotations

import argparse
import time

import cleanmymic_core as core


def run(period: int, queue: int, seconds: float, monitor: str | None, output: str) -> dict:
    kw = {"monitor": monitor} if monitor else {}
    eng = core.PyEngine(output=output, in_rate=16000, mode="bypass", period_frames=period, queue_periods=queue, **kw)
    eng.start()
    eng.start_test_source()
    time.sleep(2.0)
    s0 = eng.stats()
    time.sleep(seconds)
    s1 = eng.stats()
    eng.stop()
    m = seconds / 60
    return {
        "monitor": s1["monitor_endpoint"] or "off",
        "starved_per_min": (s1["render_starved"] - s0["render_starved"]) / m,
        "skipped_ms_per_min": (s1["starve_skipped_ms"] - s0["starve_skipped_ms"]) / m,
        "gap_gt10": s1["gap_gt10ms"] - s0["gap_gt10ms"],
        "monitor_starved": s1["monitor_starved"] - s0["monitor_starved"],
        "err": s1["monitor_error"],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=75.0)
    ap.add_argument("--period", type=int, default=384)
    ap.add_argument("--queue", type=int, default=2)
    ap.add_argument("--output", default="CABLE Input")
    ap.add_argument("--monitor", default="Headphones (Zone Vibe")
    ap.add_argument("--rounds", type=int, default=2)
    a = ap.parse_args()
    print(f"period {a.period} x queue {a.queue}, {a.seconds:g} s per run")
    print(f"{'monitor':<30} {'starved/min':>11} {'skipped ms/min':>14} {'gap>10ms':>8} {'monitor starved':>15}")
    for _ in range(a.rounds):
        for mon in (None, a.monitor):
            r = run(a.period, a.queue, a.seconds, mon, a.output)
            print(f"{r['monitor']:<30} {r['starved_per_min']:>11.1f} {r['skipped_ms_per_min']:>14.1f} {r['gap_gt10']:>8} "
                  f"{r['monitor_starved']:>15} {r['err']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
