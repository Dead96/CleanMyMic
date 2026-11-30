"""Application entry point: used by the packaged `CleanMyMic.exe` and by `cleanmymic run --engine rust`.

It deliberately imports nothing heavy (no scipy, no PortAudio): the packaged app only needs the native core, numpy and ctypes.
"""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import sys
import threading
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler

from . import __version__, i18n
from .diag import LoadMeter, power_state
from .i18n import t

VB_CABLE_URL = "https://vb-audio.com/Cable/"

MB_OK, MB_YESNO, MB_ICONINFORMATION, MB_ICONWARNING = 0x0, 0x4, 0x40, 0x30
IDYES = 6



@dataclass
class RunOptions:
    input: str | None = None
    output: str | None = None
    mode: str | None = None
    hotkey: str | None = None
    target_ms: float | None = None
    off: bool = False
    tray: bool = True
    duration: float = 0.0  # seconds; 0 = until quit
    no_save: bool = False
    dialogs: bool = True  # first-run / missing-cable message boxes
    monitor: str | None = None  # "" off, "default" or a device name: hear the processed voice (None: keep the setting)
    gate: bool | None = None  # speaker gate on/off (None: keep the setting); needs a recorded voiceprint
    atten_db: float | None = None  # DeepFilterNet3 attenuation limit in dB (None: keep the setting, default 60)


def message_box(text: str, title: str = "CleanMyMic", flags: int = MB_OK | MB_ICONINFORMATION) -> int:
    if sys.platform != "win32":  # pragma: no cover
        return 0
    return ctypes.windll.user32.MessageBoxW(None, text, title, flags)


def setup_logging(console: bool) -> logging.Logger:
    from .settings import app_dir

    log = logging.getLogger("cleanmymic")
    if log.handlers:
        return log
    log.setLevel(logging.INFO)
    fh = RotatingFileHandler(app_dir() / "cleanmymic.log", maxBytes=500_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(fh)
    if console and sys.stdout is not None:
        ch = logging.StreamHandler()
        ch.setFormatter(logging.Formatter("%(message)s"))
        log.addHandler(ch)
    return log


def cable_present(core) -> bool:
    try:
        return any(d["name"].lower().startswith("cable input") for d in core.list_devices(False))
    except Exception:  # noqa: BLE001
        return True  # do not nag if the check itself fails


def run_application(opts: RunOptions) -> int:
    from .app import FilterApp
    from .settings import Settings, app_dir
    from .tray import SingleInstance, TrayUI

    log = setup_logging(console=not opts.tray)
    first_run = not Settings.path().exists()
    s = Settings.load()
    i18n.set_language(i18n.resolve(s.language))
    guard = SingleInstance()
    if guard.already_running:
        msg = t("dlg.already_running")
        if opts.dialogs and opts.tray:
            message_box(msg, flags=MB_OK | MB_ICONINFORMATION)
        else:
            print(msg)
        return 1

    overridden = False
    for field, value in (("input", opts.input), ("output", opts.output), ("hotkey", opts.hotkey),
                         ("target_ms", opts.target_ms), ("monitor", opts.monitor),
                         ("atten_db", opts.atten_db), ("gate", opts.gate)):
        if value is not None:
            setattr(s, field, value)
            overridden = True
    if opts.mode in ("dfn3", "rnnoise"):
        s.mode = opts.mode
        overridden = True
    if opts.off:
        s.enabled = False
        overridden = True

    app = FilterApp(s, save=not opts.no_save)
    if overridden and not opts.no_save:
        app._persist()  # options given on the command line are remembered, like anything chosen from the menu
    log.info("CleanMyMic %s starting (frozen=%s)", __version__, bool(getattr(sys, "frozen", False)))
    ok = app.start()
    st = app.status()
    log.info(("started: " if ok else "NOT started (will keep retrying): ") + st.summary())
    if not opts.tray:
        print(f"settings: {Settings.path()} | log: {app_dir() / 'cleanmymic.log'}")
        print(("started: " if ok else "NOT started (will keep retrying): ") + st.summary())
        print(f"hotkey: {s.hotkey or '(none)'} toggles the cancellation")

    def first_run_dialogs() -> None:
        # Run on a helper thread: MessageBox blocks, and the tray window must keep pumping messages.
        if first_run and not opts.no_save:
            s.save()
            message_box(t("dlg.first_run", hotkey=s.hotkey or t("dlg.tray_menu")))
        if not cable_present(app.core) and (
            message_box(t("dlg.no_cable", url=VB_CABLE_URL), flags=MB_YESNO | MB_ICONWARNING) == IDYES
        ):
            os.startfile(VB_CABLE_URL)

    if opts.dialogs and opts.tray:
        threading.Thread(target=first_run_dialogs, name="cmm-dialogs", daemon=True).start()

    ticks = [0]
    load = LoadMeter()
    last: dict[str, float] = {}

    def delta(x: dict, key: str) -> int:
        """How much a cumulative engine counter grew since the previous log line (the engine's counters restart with it)."""
        now = float(x.get(key, 0) or 0)
        before = last.get(key, 0.0)
        last[key] = now
        return int(now - before) if now >= before else int(now)

    def on_tick(a: FilterApp) -> None:
        ticks[0] += 1
        if ticks[0] % 30 == 0 and a.engine is not None:
            # One line every 30 s in the log, so a problem reported later ("robotic at 9:19") can be matched to the counters.
            gs = a.status()
            x = gs.extra
            log.info("stats: underruns %s starved %s skipped %.0f ms | monitor starved %s | trough %.1f ms ppm %.0f | "
                     "capture stalls %s silent %s | gate %s score %s",
                     x.get("underruns", 0), x.get("render_starved", 0), x.get("starve_skipped_ms", 0.0),
                     x.get("monitor_starved", 0), x.get("trough_ms", 0.0), x.get("ppm", 0.0),
                     x.get("capture_stalls", 0), x.get("capture_silent_packets", 0), gs.gate or "off",
                     "-" if gs.gate_score is None else f"{gs.gate_score:.2f}")
            # What happened in these 30 s alone (the line above is cumulative): late wake-ups of the output and input
            # threads, and how busy the machine was. A cluster of "starved" with high system CPU = contention.
            sys_cpu, own_cpu = load.sample()
            # Only thresholds above the normal spacing count: output events come every 8 ms, input packets every 20 ms.
            log.info("last 30 s: starved +%d | output events >10/>30 ms apart +%d/+%d (worst since start %.0f ms) | "
                     "input packets >30 ms apart +%d (worst %.0f ms) | cpu system %s own %s | power %s",
                     delta(x, "render_starved"), delta(x, "gap_gt10ms"), delta(x, "gap_gt30ms"),
                     x.get("gap_max_ms", 0.0), delta(x, "capture_gap_gt30ms"),
                     x.get("capture_gap_max_ms", 0.0),
                     "?" if sys_cpu is None else f"{sys_cpu:.0f}%", "?" if own_cpu is None else f"{own_cpu:.0f}%",
                     power_state() or "?")
            if a.gate is not None:
                n, med, p10, closes = a.gate.take_summary()
                log.info("gate, last 30 s: %d scores, median %s, 10th percentile %s, closed %d times", n,
                         "-" if med is None else f"{med:.2f}", "-" if p10 is None else f"{p10:.2f}", closes)
        if not opts.tray and ticks[0] % 5 == 0:
            d = a.status()
            print(f"  [{ticks[0]:4d}s] {d.summary()} | latency {d.latency_ms:.1f} ms | skipped {d.skipped_ms:.0f} ms")

    ui = TrayUI(app, show_icon=opts.tray, on_tick=on_tick)
    if opts.duration:
        threading.Timer(opts.duration, ui.quit).start()
    try:
        ui.run()
    except KeyboardInterrupt:
        pass
    app.stop()
    guard.release()
    log.info("stopped")
    if not opts.tray:
        print("stopped.")
    return 0


def parse_args(argv: list[str] | None = None) -> RunOptions:
    p = argparse.ArgumentParser(prog="CleanMyMic", description="Real-time microphone cleanup (tray application).")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--input", help="microphone name (substring); default from settings")
    p.add_argument("--output", help="playback device (default: CABLE Input)")
    p.add_argument("--mode", choices=["dfn3", "rnnoise"])
    p.add_argument("--hotkey", help="global toggle, e.g. ctrl+alt+m (empty disables)")
    p.add_argument("--target-ms", type=float, dest="target_ms")
    p.add_argument("--off", action="store_true", help="start with the cancellation off")
    p.add_argument("--monitor", nargs="?", const="default", metavar="DEVICE",
                   help="also play the processed voice in your headphones (default playback device, or a name); "
                        "use headphones, never speakers")
    p.add_argument("--no-monitor", action="store_const", const="", dest="monitor", help="turn the self-monitor off")
    p.add_argument("--atten-db", type=float, dest="atten_db", metavar="DB",
                   help="DeepFilterNet3 attenuation limit in dB, 0-100 (default 60; 100 = hardest gating, lower leaves "
                        "more background and other voices through)")
    p.add_argument("--gate", action=argparse.BooleanOptionalAction, default=None,
                   help="speaker gate: lower the audio when the voice is not yours (needs a voiceprint: tray menu 'Record my voice')")
    p.add_argument("--no-tray", action="store_true", help="console mode: status lines, no tray icon")
    p.add_argument("--duration", type=float, default=0.0, help="quit after this many seconds (testing)")
    p.add_argument("--no-save", action="store_true", help="do not write settings.json")
    p.add_argument("--no-dialogs", action="store_true", help="no first-run / missing-cable message boxes")
    a = p.parse_args(argv)
    return RunOptions(input=a.input, output=a.output, mode=a.mode, hotkey=a.hotkey, target_ms=a.target_ms, off=a.off,
                      tray=not a.no_tray, duration=a.duration, no_save=a.no_save, dialogs=not a.no_dialogs,
                      monitor=a.monitor, atten_db=a.atten_db, gate=a.gate)


def main(argv: list[str] | None = None) -> int:
    return run_application(parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
