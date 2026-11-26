"""Render-gap investigation (silent): where do the 7-30 ms pauses between render events come from?

Scenarios compare the interval distribution of
  * a bare timer thread (no audio at all)           -> OS scheduler / timer / CPU idle-state jitter
  * the IAudioClient3 render loop on CABLE Input    -> same + audio engine + VB driver
  * the same with MMCSS off, or with CPU load       -> thread priority / idle-state effects
  * the same loop on another endpoint (Realtek)     -> endpoint-specific (driver) effects
Everything renders digital silence (no sound). Usage:
    uv run python tools/gap_probe.py [seconds] [scenario ...]
"""

from __future__ import annotations

import contextlib
import ctypes
import sys
import time

import cleanmymic_core as core


@contextlib.contextmanager
def timer_resolution(us: int | None):
    """Request a system timer resolution (microseconds) for this process only; released when done/exited."""
    if us is None:
        yield
        return
    ntdll = ctypes.WinDLL("ntdll")
    cur = ctypes.c_ulong(0)
    ntdll.NtSetTimerResolution(ctypes.c_ulong(us * 10), ctypes.c_bool(True), ctypes.byref(cur))
    try:
        yield
    finally:
        ntdll.NtSetTimerResolution(ctypes.c_ulong(us * 10), ctypes.c_bool(False), ctypes.byref(cur))


def query_timer_resolution_ms() -> float:
    ntdll = ctypes.WinDLL("ntdll")
    a, b, c = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_ulong()
    ntdll.NtQueryTimerResolution(ctypes.byref(a), ctypes.byref(b), ctypes.byref(c))
    return c.value / 10000.0


def summarize(label: str, iv_us: list[int], nominal_ms: float | None = None) -> None:
    if len(iv_us) < 50:
        print(f"{label:<44} too few samples ({len(iv_us)})")
        return
    s = sorted(iv_us)
    n = len(s)
    med = s[n // 2] / 1000.0

    def pct(p: float) -> float:
        return s[min(n - 1, int(p * n))] / 1000.0

    nom = nominal_ms if nominal_ms is not None else med
    over = lambda ms: sum(1 for x in s if x / 1000.0 > nom + ms)
    print(f"{label:<44} n={n:6d} p50={med:5.2f} p99={pct(.99):6.2f} p99.9={pct(.999):6.2f} max={s[-1] / 1000:6.1f} ms"
          f" | later than nominal+5/+10/+20 ms: {over(5)}/{over(10)}/{over(20)}")


def render_run(output: str, seconds: float, boost: bool) -> list[int]:
    eng = core.PyEngine(output=output, in_rate=16000, record_intervals=True, render_boost=boost,
                        worker_boost=False)
    eng.start()
    try:
        time.sleep(seconds)
        st = eng.stats()
        iv = eng.render_intervals()
    finally:
        eng.stop()
    print(f"   [{st.get('endpoint')}] period {st.get('period_frames')}f (min {st.get('min_period_frames')}f), "
          f"mmcss={st.get('render_mmcss')}")
    return iv


def engine_run(seconds: float, worker_boost: bool, source: bool, monitor: bool, period: int = 128) -> list[int]:
    """Full engine (process thread + optional paced test source + optional PortAudio monitor on CABLE Output)."""
    import sounddevice as sd

    from cleanmymic.devices import find_capture_device

    mon = None
    if monitor:
        dev = find_capture_device("CABLE Output")
        mon = sd.InputStream(device=dev.index, samplerate=dev.default_sample_rate, channels=1, dtype="float32",
                             callback=lambda *a: None, latency="low",
                             extra_settings=sd.WasapiSettings(auto_convert=True))
        mon.start()
    eng = core.PyEngine(output="CABLE Input", in_rate=16000, record_intervals=True, worker_boost=worker_boost,
                        period_frames=period)
    eng.start()
    if source:
        eng.start_test_source()
    try:
        time.sleep(seconds)
        st = eng.stats()
        iv = eng.render_intervals()
        times = eng.render_event_times()
    finally:
        eng.stop()
        if mon is not None:
            mon.stop()
            mon.close()
    print(f"   period {st['period_frames']}f buffer {st['buffer_frames']}f ({st['buffer_frames'] / 48:.1f} ms): "
          f"underruns={st['underruns']} starved={st.get('render_starved')} frames={st['frames']} "
          f"dropped={st['dropped_frames']} min_fill={st['min_fill_ms']:.1f} ms")
    outliers = [(t, i) for t, i in zip(times, iv) if i > 8000]
    if outliers:
        print("   outliers >8 ms (QPC seconds, interval ms): "
              + ", ".join(f"{t:.3f}:{i / 1000:.1f}" for t, i in outliers[:40]))
    return iv


SCENARIOS = {
    "timer_boost": lambda s: summarize("bare timer 2 ms, MMCSS", core.timer_jitter(s, 2000, True), 2.0),
    "timer_plain": lambda s: summarize("bare timer 2 ms, normal priority", core.timer_jitter(s, 2000, False), 2.0),
    "cable_boost": lambda s: summarize("render CABLE Input, MMCSS", render_run("CABLE Input", s, True)),
    "cable_plain": lambda s: summarize("render CABLE Input, no MMCSS", render_run("CABLE Input", s, False)),
    "realtek": lambda s: summarize("render Realtek speakers (silence), MMCSS",
                                   render_run("Speakers (Realtek", s, True)),
    "steam": lambda s: summarize("render Steam Streaming Speakers (virtual), MMCSS",
                                 render_run("Steam Streaming Speakers", s, True)),
}


SCENARIOS["eng_src"] = lambda s: summarize(
    "engine+source, worker MMCSS off, no monitor", engine_run(s, False, True, False))
SCENARIOS["eng_src_wboost"] = lambda s: summarize(
    "engine+source, worker MMCSS on, no monitor", engine_run(s, True, True, False))
SCENARIOS["eng_src_mon"] = lambda s: summarize(
    "engine+source, worker MMCSS off, +PortAudio monitor", engine_run(s, False, True, True))
SCENARIOS["eng_src_wboost_mon"] = lambda s: summarize(
    "engine+source, worker MMCSS on, +PortAudio monitor", engine_run(s, True, True, True))
SCENARIOS["cable_boost_mon"] = lambda s: summarize(
    "render only + PortAudio monitor on CABLE Output", engine_run(s, False, False, True))


def _tr_scenario(us: int):
    def run(s: float) -> None:
        with timer_resolution(us):
            print(f"   timer resolution requested {us} us -> system now {query_timer_resolution_ms():.2f} ms")
            summarize(f"engine+source+monitor, period 128f, timer {us} us", engine_run(s, True, True, True, 128))
    return run


SCENARIOS["eng_tr_none"] = lambda s: (
    print(f"   no request; system timer resolution {query_timer_resolution_ms():.2f} ms"),
    summarize("engine+source+monitor, period 128f, no timer request", engine_run(s, True, True, True, 128)))
SCENARIOS["eng_tr5000"] = _tr_scenario(5000)
SCENARIOS["eng_tr10000"] = _tr_scenario(10000)


def _period_scenario(p_: int):
    return lambda s: summarize(
        f"engine+source+monitor, worker MMCSS on, period {p_}f", engine_run(s, True, True, True, p_))


for _p in (128, 240, 480):
    SCENARIOS[f"eng_p{_p}"] = _period_scenario(_p)


def with_spin(n: int, inner):
    def run(s: float) -> None:
        core.spin_start(n)
        try:
            time.sleep(0.5)
            inner(s)
        finally:
            core.spin_stop()
    return run


SCENARIOS["timer_boost_spin2"] = with_spin(
    2, lambda s: summarize("bare timer 2 ms, MMCSS, 2 busy cores", core.timer_jitter(s, 2000, True), 2.0))
SCENARIOS["cable_boost_spin2"] = with_spin(
    2, lambda s: summarize("render CABLE Input, MMCSS, 2 busy cores", render_run("CABLE Input", s, True)))


def main() -> None:
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].replace(".", "").isdigit() else 20.0
    names = [a for a in sys.argv[1:] if a in SCENARIOS] or list(SCENARIOS)
    for name in names:
        SCENARIOS[name](seconds)
        time.sleep(1.0)


if __name__ == "__main__":
    main()
