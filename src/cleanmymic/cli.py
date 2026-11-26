"""Command-line entry point: `cleanmymic devices | probe`."""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .devices import find_capture_device, list_capture_devices, probe_device


def _cmd_devices(_args: argparse.Namespace) -> int:
    if getattr(_args, "native", False):
        import cleanmymic_core as core

        for flow, label in ((True, "capture"), (False, "render")):
            print(f"--- {label} endpoints (WASAPI, native)")
            for d in core.list_devices(flow):
                if d["error"]:
                    print(f"  {d['name']}: ERROR {d['error']}")
                else:
                    print(f"  {d['name']}: {d['rate']} Hz x{d['channels']} {d['bits']}bit, engine period "
                          f"default {d['default_period_frames']}f / min {d['min_period_frames']}f")
        return 0
    devices = list_capture_devices()
    if not devices:
        print("No active WASAPI capture devices found.")
        return 1
    print(f"{'idx':>3}  {'PortAudio default':>17}  {'Windows last-negotiated':>24}  name")
    for d in devices:
        if d.registry:
            reg = f"{d.registry.sample_rate} Hz x{d.registry.channels}"
            if not d.registry.active:
                reg += " (inactive)"
        else:
            reg = "n/a"
        print(f"{d.index:>3}  {d.default_sample_rate:>12.0f} Hz  {reg:>24}  {d.name}")
    print("\nNote: 'last-negotiated' comes from the Windows registry and is only a hint;")
    print("use `cleanmymic probe <name>` to measure what actually arrives.")
    return 0


def _cmd_probe(args: argparse.Namespace) -> int:
    dev = find_capture_device(args.device)
    print(f"Probing {dev.name!r} for {args.seconds:.0f} s. SPEAK NORMALLY now...")
    r = probe_device(dev, seconds=args.seconds, rate=args.rate)
    print(f"  requested rate : {r.requested_rate:.0f} Hz")
    print(f"  actual rate    : {r.actual_rate:.0f} Hz (channels used: {r.channels})")
    print(f"  captured       : {r.seconds:.2f} s, peak {r.peak_dbfs:.1f} dBFS")
    for band, level in r.band_db.items():
        print(f"  band {band:>7}  : {level:6.1f} dB (re 0.1-4k)")
    print(f"  99% rolloff    : {r.rolloff_hz:.0f} Hz")
    print(f"  verdict        : {r.verdict}")
    if r.peak_dbfs < -60:
        print("  WARNING: signal is almost silent; speak during the probe or check mute/privacy.")
    return 0


def _run_rust(args: argparse.Namespace) -> int:
    """`run --engine rust`: the real application (native engine, tray icon optional, global hotkey)."""
    from .launcher import RunOptions, run_application

    return run_application(RunOptions(
        input=args.input, output=args.output, mode=args.mode, hotkey=args.hotkey, target_ms=args.target_ms,
        off=args.off, tray=args.tray, duration=args.duration, no_save=args.no_save, dialogs=False,
        monitor=args.monitor))


def _cmd_run(args: argparse.Namespace) -> int:
    if args.engine == "rust":
        return _run_rust(args)
    if not args.input:
        raise LookupError("--input is required for the python engine")
    import gc
    import time

    import numpy as np
    import sounddevice as sd

    from .devices import find_playback_device
    from .pipeline import Pipeline, peak_dbfs
    from .winutil import boost_process

    src = find_capture_device(args.input)
    dst = find_playback_device(args.output or "CABLE Input")
    print(f"input : {src.name!r} @ {src.default_sample_rate:.0f} Hz")
    print(f"output: {dst.name!r} (model rate 48000 Hz)")
    if not args.no_boost:
        print(f"process boost: {boost_process()}")

    pipe = Pipeline(src, dst, target_ms=args.target_ms, latency=args.latency,
                    output_api=args.output_api)

    # Optional: listen on the other side of the cable to prove audio actually arrives.
    verify_peak = [0.0]
    verify_stream = None
    if args.verify:
        mon = find_capture_device("CABLE Output")

        def _mon_cb(indata, frames, _t, status):
            verify_peak[0] = max(verify_peak[0], float(np.max(np.abs(indata))))

        verify_stream = sd.InputStream(
            device=mon.index, samplerate=mon.default_sample_rate, channels=1,
            dtype="float32", callback=_mon_cb,
            extra_settings=sd.WasapiSettings(auto_convert=True),
        )

    gc.collect()
    gc.freeze()
    gc.disable()  # no GC pauses in the real-time path; buffers are pre-allocated
    t0 = time.monotonic()
    cpu0 = time.process_time()
    pipe.start()
    print(f"output API: {pipe.output_api_used}" + (f" (fallback: {pipe.fallback_reason})" if pipe.fallback_reason else "")
          + f", trough target {pipe.target_ms:.0f} ms")
    if verify_stream:
        verify_stream.start()
    print(f"running for {args.duration:.0f} s (Ctrl-C to stop)\n")
    print(f"{'t(s)':>6} {'trough ms':>9} {'ppm':>7} {'underr':>7} {'ovr in/out':>11} "
          f"{'frame avg/max ms':>17} {'cpu%':>5}")
    try:
        last_cpu, last_t = cpu0, t0
        while time.monotonic() - t0 < args.duration:
            time.sleep(min(args.report_every, max(0.1, args.duration - (time.monotonic() - t0))))
            now, cpu = time.monotonic(), time.process_time()
            snap = pipe.snapshot()
            print(f"{now - t0:6.0f} {snap['trough_ms']:9.1f} {snap['ppm']:7.1f} {snap['underruns']:7d} "
                  f"{snap['in_overruns']:5d}/{snap['out_overruns']:<5d} "
                  f"{snap['avg_frame_ms']:7.3f}/{snap['max_frame_ms']:<8.3f} "
                  f"{100 * (cpu - last_cpu) / max(1e-9, now - last_t):5.1f}")
            last_cpu, last_t = cpu, now
    except KeyboardInterrupt:
        print("\nstopped by user")
    lat = pipe.latency_estimate_ms()
    pipe.stop()
    if verify_stream:
        verify_stream.stop()
        verify_stream.close()
    gc.enable()

    s = pipe.stats
    print("\n--- summary ---")
    print(f"worker thread setup: {s.worker_info}")
    print("software latency estimate (ms): "
          + ", ".join(f"{k}={v:.1f}" for k, v in lat.items()))
    print(f"ring_out fill at output callbacks: min={s.min_fill_samples / 48:.1f} ms over "
          f"{s.out_callbacks} callbacks (trough target {pipe.target_ms:.0f} ms)")
    if s.underrun_events:
        print(f"underrun events (output callback #, fill before read): {s.underrun_events}")
    print(f"underruns={s.out_underruns} (missing {s.out_missing_samples} samples), "
          f"in_overruns={s.in_overruns}, out_overruns={s.out_overruns}, "
          f"PortAudio flags: in_overflow={s.pa_input_overflow} out_underflow={s.pa_output_underflow}")
    if args.verify:
        pk = peak_dbfs(np.array([verify_peak[0]]))
        print(f"CABLE Output peak seen: {pk:.1f} dBFS "
              f"({'signal arrives' if verify_peak[0] > 0 else 'NO SIGNAL on cable'})")
    ok = s.glitches == 0
    print("RESULT:", "PASS (no glitches)" if ok else "FAIL (glitches detected)")
    return 0 if ok else 1


def _cmd_latency(args: argparse.Namespace) -> int:
    from .devices import find_playback_device
    from .measure import measure_latency
    from .pipeline import Pipeline

    if args.engine == "rust" and not args.silent:
        import statistics

        from .measure import measure_latency_mic_rust

        kw = {"output": args.output, "target_ms": args.target_ms if args.target_ms is not None else 20.0,
              "worker_boost": not args.no_worker_boost, "render_boost": not args.no_render_boost,
              "queue_periods": args.queue_periods, "mode": args.mode, "capture_period_frames": args.capture_period}
        print(f"Acoustic test on the RUST engine: {args.clicks} audible clicks from {args.speaker!r}, mic {args.input!r}")
        deltas, st = measure_latency_mic_rust(args.input, clicks=args.clicks, speaker=args.speaker, **kw)
        print(f"capture: {st['capture_endpoint']!r} {st['capture_rate']} Hz x{st['capture_channels']}, period "
              f"{st['capture_period_frames']}f (min {st['capture_min_period_frames']}f), low-latency={st['capture_low_latency']}"
              + (f", note: {st['capture_note']}" if st['capture_note'] else ""))
        print(f"capture stats: packets {st['capture_packets']}, discontinuities {st['capture_discontinuities']}, "
              f"stalls {st['capture_stalls']}, gaps >5/>10/>30 ms = {st['capture_gap_gt5ms']}/{st['capture_gap_gt10ms']}/"
              f"{st['capture_gap_gt30ms']} (max {st['capture_gap_max_ms']:.1f} ms), capture age avg/max "
              f"{st['capture_age_avg_ms']:.1f}/{st['capture_age_max_ms']:.1f} ms, peak {st['capture_peak']:.3f}")
        print(f"render: period {st['period_frames']}f, starved {st['render_starved']}, gaps >10 ms {st['gap_gt10ms']}, "
              f"underruns {st['underruns']}, dropped {st['dropped_frames']}; ring trough {st['trough_ms']:.1f} ms, ppm {st['ppm']:.0f}")
        print(f"clicks: played {st['clicks_played']}, detections at mic {st['mic_clicks']} (all sounds), on CABLE Output "
              f"{st['mon_clicks']} (all sounds), paired inside the playback window {len(deltas)}")
        if len(deltas) < 3:
            print("Too few paired clicks: raise the speaker volume / move the mic closer / check the mic is not muted.")
            return 2
        d = sorted(deltas)
        print(f"mic capture timestamp -> CABLE Output capture callback (ms): median={statistics.median(d):.1f} "
              f"min={d[0]:.1f} max={d[-1]:.1f}  all={[round(x, 1) for x in deltas]}")
        return 0
    src = find_capture_device(args.input)
    if args.engine == "rust":
        import statistics

        from .measure import measure_latency_rust

        kw = {"output": args.output,
              "target_ms": args.target_ms if args.target_ms is not None else 20.0,
              "worker_boost": not args.no_worker_boost, "render_boost": not args.no_render_boost,
              "queue_periods": args.queue_periods, "mode": args.mode}
        rate = int(args.rate or src.default_sample_rate)
        print(f"Silent test on the RUST engine ({args.clicks} clicks, input rate {rate} Hz, {kw})")
        info: dict = {}
        deltas = measure_latency_rust(rate, clicks=args.clicks, settle=args.settle,
                                      info=info, **kw)
        e = info["end"]
        print(f"fill start/end: {info['start']['fill_ms']:.0f}/{e['fill_ms']:.0f} ms, trough {e['trough_ms']:.1f} ms, "
              f"ppm {info['start']['ppm']:.0f}/{e['ppm']:.0f}, min fill seen {e['min_fill_ms']:.1f} ms")
        print(f"render: period {e['period_frames']}f (min {e['min_period_frames']}f), buffer {e['buffer_frames']}f, "
              f"cycles {e['render_cycles']}, stalls {e['render_stalls']}, starved {e['render_starved']}, "
              f"gaps >5/>10/>30 ms = {e['gap_gt5ms']}/{e['gap_gt10ms']}/{e['gap_gt30ms']}, max {e['gap_max_ms']:.1f} ms, "
              f"mmcss {e['render_mmcss']}")
        print(f"underruns {e['underruns']} {e['underrun_events'][:8]}, dropped frames {e['dropped_frames']}, internal latency (resampler+enhancer) "
              f"{e['internal_latency_ms']:.2f} ms, frame avg/max {e['avg_frame_us']:.1f}/{e['max_frame_us']:.1f} us")
        if len(deltas) < 3:
            print(f"Too few clicks detected on CABLE Output ({len(deltas)}).")
            return 2
        d = sorted(deltas)
        print(f"engine input -> CABLE Output capture callback (ms): n={len(d)} "
              f"median={statistics.median(d):.1f} min={d[0]:.1f} max={d[-1]:.1f}")
        return 0
    dst = find_playback_device(args.output)
    pipe = Pipeline(src, dst, target_ms=args.target_ms, latency=args.latency,
                    output_api=args.output_api)
    if args.silent:
        import statistics

        from .measure import measure_latency_injected

        print(f"Silent test: injecting {args.clicks} digital clicks at the pipeline input "
              f"(only CABLE Output hears them).")
        info: dict = {}
        deltas = measure_latency_injected(pipe, clicks=args.clicks, info=info, preroll=args.settle)
        if info:
            print(f"ring_out fill at start/end: {info['start']['fill_ms']:.0f}/{info['end']['fill_ms']:.0f} ms, "
                  f"drift {info['start']['ppm']:.0f}/{info['end']['ppm']:.0f} ppm, "
                  f"underruns {info['end']['underruns']}")
            e = info['end']
            print(f"renderer: cycles={e['renderer_cycles']} stalls={e['renderer_stalls']} starved={e['renderer_starved']} "
                  f"gaps={pipe._renderer.gaps if pipe._renderer else {}} error={e['renderer_error'] or 'none'}")
            if pipe.stats.underrun_events:
                print(f"underrun events (render cycle #, fill): {pipe.stats.underrun_events[:12]}")
            print(f"output API: {pipe.output_api_used}" + (f" (fallback: {pipe.fallback_reason})" if pipe.fallback_reason else "")
                  + f", trough target {pipe.target_ms:.0f} ms, min fill seen {pipe.stats.min_fill_samples / 48:.1f} ms")
        if len(deltas) < 3:
            print(f"Too few clicks detected on CABLE Output ({len(deltas)}).")
            return 2
        d = sorted(deltas)
        print(f"pipeline input -> CABLE Output capture callback (ms): n={len(d)} "
              f"median={statistics.median(d):.1f} min={d[0]:.1f} max={d[-1]:.1f}")
        print("Not included: the mic's capture stream (PortAudio shared ~22 ms) and Bluetooth/USB "
              "transport. Compare with the acoustic result (159 ms, Zone Vibe, before optimizations).")
        return 0
    print(f"Playing {args.clicks} clicks through the speakers; keep the room quiet and the "
          f"speaker volume audible to the mic...")
    r = measure_latency(pipe, src, clicks=args.clicks, speaker=args.speaker)
    print(f"clicks sent={r.clicks_sent}, heard at mic={r.ref_hits}, heard on cable={r.mon_hits}, "
          f"paired={len(r.deltas_ms)}, click peak at mic={r.ref_click_peak_dbfs:.1f} dBFS")
    if len(r.deltas_ms) < 3:
        print("Too few paired clicks: raise the speaker volume / move the mic closer.")
        return 2
    d = sorted(r.deltas_ms)
    print(f"mic -> cable output delay (ms): median={r.median:.1f} min={d[0]:.1f} "
          f"max={d[-1]:.1f}  all={[round(x, 1) for x in r.deltas_ms]}")
    est = pipe.latency_estimate_ms()
    print("PortAudio-reported estimate for comparison (ms): "
          + ", ".join(f"{k}={v:.1f}" for k, v in est.items()))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="cleanmymic", description=__doc__)
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    dv = sub.add_parser("devices", help="list WASAPI capture devices")
    dv.add_argument("--native", action="store_true", help="use the Rust core: formats and engine periods, capture + render")
    dv.set_defaults(func=_cmd_devices)

    pr = sub.add_parser("probe", help="measure the real format/bandwidth of a mic")
    pr.add_argument("device", help="case-insensitive substring of the device name")
    pr.add_argument("--seconds", type=float, default=5.0)
    pr.add_argument("--rate", type=float, default=None, help="override sample rate to request")
    pr.set_defaults(func=_cmd_probe)

    rn = sub.add_parser("run", help="mic -> (passthrough) -> virtual cable, with stats")
    rn.add_argument("--engine", choices=["python", "rust"], default="python",
                    help="rust = the real application (native engine, tray, hotkey); python = reference pipeline")
    rn.add_argument("--input", default=None, help="substring of the capture device name (rust: default from settings)")
    rn.add_argument("--output", default=None, help="substring of the playback device (default: CABLE Input)")
    rn.add_argument("--tray", action="store_true", help="rust engine: show the tray icon and menu")
    rn.add_argument("--mode", choices=["dfn3", "rnnoise"], default=None, help="rust engine: what \"on\" means")
    rn.add_argument("--hotkey", default=None, help="rust engine: global toggle, e.g. ctrl+alt+m (\"\" disables)")
    rn.add_argument("--off", action="store_true", help="rust engine: start with the cancellation off (bypass)")
    rn.add_argument("--monitor", nargs="?", const="default", default=None, metavar="DEVICE",
                    help="rust engine: also play the processed voice in your headphones (default playback device or a name)")
    rn.add_argument("--no-save", action="store_true", help="rust engine: do not write settings.json")
    rn.add_argument("--duration", type=float, default=60.0, help="seconds to run (rust engine: 0 = until quit)")
    rn.add_argument("--target-ms", type=float, default=None,
                    help="desired trough of the output ring (default: 10 for wasapi3, 20 for portaudio)")
    rn.add_argument("--output-api", choices=["wasapi3", "portaudio"], default="wasapi3")
    rn.add_argument("--latency", choices=["low", "high"], default="low",
                    help="PortAudio stream latency class (default: low)")
    rn.add_argument("--report-every", type=float, default=5.0)
    rn.add_argument("--verify", action="store_true", help="also listen on CABLE Output")
    rn.add_argument("--no-boost", action="store_true", help="skip priority/EcoQoS tweaks")
    rn.set_defaults(func=_cmd_run)

    lt = sub.add_parser("latency", help="measure mic -> cable delay with speaker clicks")
    lt.add_argument("--input", required=True)
    lt.add_argument("--output", default="CABLE Input")
    lt.add_argument("--speaker", default="Speakers (Realtek", help="playback device for clicks")
    lt.add_argument("--clicks", type=int, default=12)
    lt.add_argument("--engine", choices=["python", "rust"], default="python")
    lt.add_argument("--rate", type=int, default=None, help="rust engine: simulated input rate (default: device rate)")
    lt.add_argument("--queue-periods", type=int, default=3)
    lt.add_argument("--mode", choices=["off", "bypass", "rnnoise", "dfn3"], default="off",
                    help="rust engine: enhancer mode (clicks count as noise for rnnoise/dfn3; use bypass for latency: same 30 ms)")
    lt.add_argument("--capture-period", type=int, default=128, help="rust engine: capture engine period (frames)")
    lt.add_argument("--no-worker-boost", action="store_true", help="rust engine: no MMCSS on the process thread")
    lt.add_argument("--no-render-boost", action="store_true", help="rust engine: no MMCSS on the render thread")
    lt.add_argument("--settle", type=float, default=15.0,
                    help="seconds to let the drift controller settle before measuring (--silent)")
    lt.add_argument("--silent", action="store_true",
                    help="inject digital clicks at the pipeline input (no speakers, no mic)")
    lt.add_argument("--target-ms", type=float, default=None)
    lt.add_argument("--output-api", choices=["wasapi3", "portaudio"], default="wasapi3")
    lt.add_argument("--latency", choices=["low", "high"], default="low")
    lt.set_defaults(func=_cmd_latency)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except (LookupError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
