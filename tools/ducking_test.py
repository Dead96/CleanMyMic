"""Does Windows' communications ducking attenuate our output? Silent test (everything stays inside the virtual cable).

    uv run python tools/ducking_test.py

The engine renders a 440 Hz tone into CABLE Input; a monitor stream on CABLE Output measures its level. While the tone is
running, a silent *Communications*-category render stream is opened on the default communications device (what a call app
does). If Windows ducks "other sounds" by 80% (-14 dB) and our session did not opt out, the level on CABLE Output drops.
The test runs twice: with the opt-out on (default) and off (control). Check first that no app captures from CABLE Output
(tools/who_uses_cable_output.py).
"""

from __future__ import annotations

import threading
import time

import cleanmymic_core as core
import numpy as np
import sounddevice as sd

from cleanmymic.devices import find_capture_device


def run(optout: bool, device: str | None, level: float, base_s: float = 4.0, comm_s: float = 6.0,
        after_s: float = 3.0) -> dict:
    eng = core.PyEngine(in_rate=16000, mode="off", ducking_optout=optout)
    eng.start()
    stop = threading.Event()
    rate, n = 16000, 160

    def tone() -> None:
        phase, step = 0.0, 2 * np.pi * 440 / rate
        nxt = time.perf_counter()
        while not stop.is_set():
            x = 0.3 * np.sin(phase + step * np.arange(n))
            phase = (phase + step * n) % (2 * np.pi)
            eng.inject(x.astype(np.float32).tolist())
            nxt += n / rate
            wait = nxt - time.perf_counter()
            if wait > 0:
                time.sleep(wait)

    mon_dev = find_capture_device("CABLE Output")
    samples: list[tuple[float, float]] = []

    def cb(indata, frames, _t, _s) -> None:
        samples.append((time.perf_counter(), float(np.sqrt(np.mean(indata[:, 0] ** 2)))))

    mon = sd.InputStream(device=mon_dev.index, samplerate=mon_dev.default_sample_rate, channels=1, dtype="float32",
                         callback=cb, latency="low", extra_settings=sd.WasapiSettings(auto_convert=True))
    th = threading.Thread(target=tone, daemon=True)
    th.start()
    mon.start()
    t0 = time.perf_counter()
    time.sleep(base_s)
    t_comm = time.perf_counter()
    result: dict = {}

    def comm() -> None:
        try:
            result["device"] = core.diag_comm_stream(comm_s, device, level)
        except Exception as e:  # noqa: BLE001
            result["error"] = str(e)

    ct = threading.Thread(target=comm)
    ct.start()
    ct.join()
    t_after = time.perf_counter()
    time.sleep(after_s)
    optout_active = eng.stats().get("render_ducking_optout")
    stop.set()
    th.join(timeout=1)
    mon.stop()
    mon.close()
    eng.stop()

    def level(a: float, b: float) -> float:
        v = [r for t, r in samples if a <= t <= b]
        return 20 * np.log10(max(float(np.mean(v)) if v else 1e-9, 1e-9))

    base = level(t0 + 1.0, t_comm - 0.2)
    during = level(t_comm + 1.5, t_after - 0.3)
    after = level(t_after + 1.0, t_after + after_s - 0.2)
    return {"optout_requested": optout, "optout_active": optout_active, "baseline_db": base,
            "during_comm_db": during, "after_db": after, **result}


def main() -> int:
    print("Silent test: a 440 Hz tone goes only into CABLE Input -> CABLE Output; a Communications-category stream "
          "(silent, or a -54 dBFS 1 kHz tone) is opened on another playback device, as a call app would do.\n")
    for device in ("Speakers (Realtek", "Headphones (Zone Vibe"):
        for level in (0.0, 0.002):
            for optout in (True, False):
                r = run(optout, device, level)
                if "error" in r:
                    print(f"{device!r} level={level}: communications stream failed: {r['error']}")
                    break
                drop = r["during_comm_db"] - r["baseline_db"]
                verdict = "DUCKED" if drop < -6 else "not ducked"
                print(f"{r['device']!r:<34} stream={'tone' if level else 'silent':<6} opt-out requested={optout!s:<5} "
                      f"active={r['optout_active']!s:<5} | baseline {r['baseline_db']:6.1f} dB, during {r['during_comm_db']:6.1f} dB "
                      f"({drop:+5.1f} dB) -> {verdict}")
    print("\nIf no run ducks, repeat with a real call (Meet/Teams) and watch the level with tools/soak.py --monitor.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
