"""Long-run soak test of the native engine with a CSV log and a summary.

    uv run python tools/soak.py --minutes 60 --input "Zone Vibe" [--mode dfn3|rnnoise|bypass|off] [--cycle] [--monitor]

Logs every `--every` seconds (default 5) to data/soak/soak_<timestamp>.csv: engine counters, ring trough, drift, capture
age, render gaps, per-frame time, CPU (percent of one core, all threads) and working set of this process, power state
(battery/AC) and, with --monitor, the level an app would hear on CABLE Output (RMS/peak dBFS) - the value to watch during a
real call to see whether Windows ducking attenuates the output. --cycle switches mode every 60 s.
The audio goes only into CABLE Input; check that no app uses CABLE Output as its microphone unless that is the point.
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import itertools
import statistics
import time
from ctypes import wintypes as wt
from pathlib import Path

import cleanmymic_core as core
import numpy as np


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t)]


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte), ("BatteryLifePercent", ctypes.c_ubyte),
                ("SystemStatusFlag", ctypes.c_ubyte), ("BatteryLifeTime", wt.DWORD), ("BatteryFullLifeTime", wt.DWORD)]


def working_set_mb() -> float:
    k32 = ctypes.WinDLL("kernel32")
    ps = ctypes.WinDLL("psapi")
    k32.GetCurrentProcess.restype = wt.HANDLE
    ps.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wt.DWORD]
    c = PROCESS_MEMORY_COUNTERS()
    c.cb = ctypes.sizeof(c)
    ps.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(c), c.cb)
    return c.WorkingSetSize / 1e6


def on_ac() -> tuple[int, int]:
    st = SYSTEM_POWER_STATUS()
    ctypes.WinDLL("kernel32").GetSystemPowerStatus(ctypes.byref(st))
    return int(st.ACLineStatus == 1), int(st.BatteryLifePercent)


def db(x: float) -> float:
    return 20 * np.log10(max(x, 1e-9))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=60.0)
    ap.add_argument("--input", default="Zone Vibe")
    ap.add_argument("--mode", default="dfn3", choices=["off", "bypass", "rnnoise", "dfn3"])
    ap.add_argument("--target-ms", type=float, default=20.0)
    ap.add_argument("--every", type=float, default=5.0)
    ap.add_argument("--cycle", action="store_true")
    ap.add_argument("--monitor", action="store_true", help="also measure the level on CABLE Output")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    out = Path(a.out) if a.out else Path(__file__).resolve().parent.parent / "data" / "soak" / f"soak_{int(time.time())}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)

    mon_levels: list[tuple[float, float]] = []
    mon = None
    if a.monitor:
        import sounddevice as sd

        from cleanmymic.devices import find_capture_device

        dev = find_capture_device("CABLE Output")

        def cb(indata, frames, _t, _s) -> None:
            x = indata[:, 0]
            mon_levels.append((float(np.sqrt(np.mean(x**2))), float(np.max(np.abs(x)))))

        mon = sd.InputStream(device=dev.index, samplerate=dev.default_sample_rate, channels=1, dtype="float32",
                             callback=cb, latency="low", extra_settings=sd.WasapiSettings(auto_convert=True))

    eng = core.PyEngine(input=a.input, target_ms=a.target_ms, mode="bypass" if a.cycle else a.mode)
    eng.start()
    if mon:
        mon.start()
    s0 = eng.stats()
    ac0, pct0 = on_ac()
    print(f"soak: {a.minutes:g} min, input {s0['capture_endpoint']!r} {s0['capture_rate']} Hz, mode "
          f"{'cycle' if a.cycle else a.mode}, power {'AC' if ac0 else 'battery'} {pct0}% -> {out}")
    cols = ["t_s", "mode", "ac", "battery_pct", "underruns", "starved", "skipped_ms", "dropped_frames", "in_overruns",
            "out_overruns", "trough_ms", "ppm", "cap_age_avg_ms", "cap_age_max_ms", "cap_disc", "cap_stalls",
            "render_gap_max_ms", "render_gap_gt10", "frame_avg_us", "frame_max_us", "cpu_pct", "rss_mb",
            "mon_rms_db", "mon_peak_db", "cap_packets", "cap_silent"]
    rows: list[dict] = []
    t_start = time.monotonic()
    cpu_last, wall_last = time.process_time(), time.monotonic()
    sequence = ["bypass", "dfn3", "rnnoise", "dfn3"]
    last_mode = ""
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        try:
            while time.monotonic() - t_start < a.minutes * 60:
                if a.cycle:
                    m = sequence[int((time.monotonic() - t_start) // 60) % len(sequence)]
                    if m != last_mode:
                        eng.set_mode(m)
                        last_mode = m
                time.sleep(a.every)
                s = eng.stats()
                now = time.monotonic()
                cpu = 100 * (time.process_time() - cpu_last) / max(now - wall_last, 1e-6)
                cpu_last, wall_last = time.process_time(), now
                ac, pct = on_ac()
                lv, mon_levels[:] = list(mon_levels), []
                row = {"t_s": round(now - t_start, 1), "mode": eng.mode(), "ac": ac, "battery_pct": pct,
                       "underruns": s["underruns"], "starved": s.get("render_starved", 0),
                       "skipped_ms": round(s["starve_skipped_ms"], 1), "dropped_frames": s["dropped_frames"],
                       "in_overruns": s["in_overruns"], "out_overruns": s["out_overruns"],
                       "trough_ms": round(s["trough_ms"], 1), "ppm": round(s["ppm"]),
                       "cap_age_avg_ms": round(s["capture_age_avg_ms"], 2), "cap_age_max_ms": round(s["capture_age_max_ms"], 1),
                       "cap_disc": s["capture_discontinuities"], "cap_stalls": s["capture_stalls"],
                       "render_gap_max_ms": round(s.get("gap_max_ms", 0), 1), "render_gap_gt10": s.get("gap_gt10ms", 0),
                       "frame_avg_us": round(s["avg_frame_us"], 1), "frame_max_us": round(s["max_frame_us"], 1),
                       "cpu_pct": round(cpu, 2), "rss_mb": round(working_set_mb(), 1),
                       "mon_rms_db": round(db(statistics.fmean(r for r, _ in lv)), 1) if lv else "",
                       "mon_peak_db": round(db(max(p for _, p in lv)), 1) if lv else "",
                       "cap_packets": s["capture_packets"], "cap_silent": s["capture_silent_packets"]}
                w.writerow(row)
                f.flush()
                rows.append(row)
                if len(rows) % 12 == 0:
                    print(f"  t={row['t_s']:7.0f}s mode={row['mode']:<7} underruns {row['underruns']} starved {row['starved']} "
                          f"skipped {row['skipped_ms']:.0f} ms trough {row['trough_ms']} ms cpu {row['cpu_pct']}% rss {row['rss_mb']} MB")
        except KeyboardInterrupt:
            print("interrupted")
    eng.stop()
    if mon:
        mon.stop()
        mon.close()
    if not rows:
        return 1
    dur = rows[-1]["t_s"]
    last = rows[-1]
    print("\n--- summary ---")
    print(f"duration {dur / 60:.1f} min | underruns {last['underruns']} ({last['underruns'] / dur * 3600:.1f}/h) | starved "
          f"{last['starved']} ({last['starved'] / dur * 60:.1f}/min) | skipped {last['skipped_ms']:.0f} ms "
          f"({last['skipped_ms'] / (dur * 10):.2f}% of the time) | dropped frames {last['dropped_frames']}")
    troughs = [r["trough_ms"] for r in rows]
    print(f"trough median {statistics.median(troughs):.1f} ms, max {max(troughs):.1f} ms | drift ppm range "
          f"{min(r['ppm'] for r in rows)}..{max(r['ppm'] for r in rows)} | capture discontinuities {last['cap_disc']}, stalls {last['cap_stalls']}")
    cpus = [r["cpu_pct"] for r in rows]
    rss = [r["rss_mb"] for r in rows]
    print(f"CPU (percent of one core) median {statistics.median(cpus):.2f}, max {max(cpus):.2f} | memory {rss[0]:.0f} -> {rss[-1]:.0f} MB "
          f"(growth {rss[-1] - rss[0]:+.1f} MB)")
    ac_changes = sum(1 for x, y in itertools.pairwise(rows) if x["ac"] != y["ac"])
    print(f"power state changes during the run: {ac_changes}; battery {pct0}% -> {rows[-1]['battery_pct']}%")
    if a.monitor:
        rms = [r["mon_rms_db"] for r in rows if r["mon_rms_db"] != ""]
        if rms:
            print(f"CABLE Output level (what an app hears): RMS dBFS median {statistics.median(rms):.1f}, min {min(rms):.1f}, "
                  f"max {max(rms):.1f}  -> a drop of 10+ dB during a call suggests ducking")
    print(f"log: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
