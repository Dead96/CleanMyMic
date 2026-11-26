"""Latency measurement: click from the speakers -> mic -> pipeline -> CABLE Output.

Two capture streams run in this process:
  * REF : the same physical mic, opened directly (no pipeline)
  * MON : "CABLE Output", i.e. what Meet/Teams/Discord would receive
A short click is played through the speakers; the delay between the click's arrival in REF and in
MON is the extra delay added by the pipeline + the cable + one capture stream (the app's own).
Both timestamps use the same clock (perf_counter) and the same detection logic, so the stream
latency of the mic itself cancels out. Bluetooth/USB transport before the PC is NOT included.
"""

from __future__ import annotations

import statistics
import time
from dataclasses import dataclass

import numpy as np
import sounddevice as sd

from .devices import CaptureDevice, find_capture_device


class _ClickDetector:
    def __init__(self, rate: float) -> None:
        self.rate = rate
        self.noise_peak = 0.0
        self._prev = 0.0
        self.calibrating = True
        self.threshold = 0.004
        self.events: list[float] = []
        self.click_peaks: list[float] = []
        self._last = -1.0

    def callback(self, indata, frames, _t, _status) -> None:
        now = time.perf_counter()
        # First difference: background voices (low-frequency) give small jumps, the broadband click a huge one.
        x = np.abs(np.diff(indata[:, 0], prepend=self._prev))
        self._prev = float(indata[-1, 0])
        if self.calibrating:
            self.noise_peak = max(self.noise_peak, float(x.max()))
            return
        above = x > self.threshold
        if above.any() and now - self._last > 0.5:
            idx = int(np.argmax(above))
            self.events.append(now - (frames - 1 - idx) / self.rate)
            self.click_peaks.append(float(x.max()))
            self._last = now

    def arm(self) -> None:
        self.threshold = max(6 * self.noise_peak, 0.002)  # 16->48 kHz upsampling shrinks sample-to-sample jumps ~3x
        self.calibrating = False


@dataclass(frozen=True)
class LatencyResult:
    deltas_ms: list[float]
    clicks_sent: int
    ref_hits: int
    mon_hits: int
    ref_click_peak_dbfs: float

    @property
    def median(self) -> float:
        return statistics.median(self.deltas_ms)


def _speaker_index(substring: str) -> int:
    hostapis = sd.query_hostapis()
    wasapi = next(i for i, h in enumerate(hostapis) if h["name"] == "Windows WASAPI")
    for i, d in enumerate(sd.query_devices()):
        if (d["hostapi"] == wasapi and d["max_output_channels"] > 0
                and substring.lower() in d["name"].lower()):
            return i
    raise LookupError(f"No WASAPI playback device matches {substring!r}")


def measure_cable_baseline(output_device, clicks: int = 10, out_latency="low", out_block: int = 480,
                           mon_latency="low", mon_block: int = 0,
                           out_exclusive: bool = False) -> list[float]:
    """Digital click written to CABLE Input, read back on CABLE Output (no mic, no pipeline).

    Delay = output stream + cable + one capture stream, measured from the moment our output
    callback hands over the click to the moment the capture callback sees it.
    """
    mon_dev = find_capture_device("CABLE Output")
    mon = _ClickDetector(mon_dev.default_sample_rate)
    n = int(0.004 * 48_000)
    burst = (np.random.default_rng(1).standard_normal(n) * np.hanning(n) * 0.8).astype(np.float32)
    fire = [False]
    pos = [-1]  # -1 = idle, else index of the next burst sample to emit
    sent: list[float] = []

    def out_cb(outdata, frames, _t, _s) -> None:
        outdata.fill(0)
        if fire[0] and pos[0] < 0:
            pos[0] = 0
            fire[0] = False
            sent.append(time.perf_counter())
        if pos[0] >= 0:
            k = min(n - pos[0], frames)
            outdata[:k, :] = burst[pos[0] : pos[0] + k, None]
            pos[0] += k
            if pos[0] >= n:
                pos[0] = -1

    out = sd.OutputStream(
        device=output_device.index, samplerate=48_000, channels=min(2, output_device.max_output_channels),
        dtype="float32", blocksize=out_block, latency=out_latency, callback=out_cb,
        extra_settings=sd.WasapiSettings(exclusive=True) if out_exclusive
        else sd.WasapiSettings(auto_convert=True))
    mon_stream = sd.InputStream(
        device=mon_dev.index, samplerate=mon_dev.default_sample_rate, channels=1, dtype="float32",
        blocksize=mon_block, callback=mon.callback, latency=mon_latency,
        extra_settings=sd.WasapiSettings(auto_convert=True))
    out.start()
    mon_stream.start()
    try:
        time.sleep(1.5)
        mon.arm()
        for _ in range(clicks):
            fire[0] = True
            time.sleep(0.8)
        time.sleep(0.3)
    finally:
        mon_stream.stop()
        out.stop()
        mon_stream.close()
        out.close()
    deltas = []
    for t_sent in sent:
        later = [t for t in mon.events if 0 <= t - t_sent < 0.5]
        if later:
            deltas.append((later[0] - t_sent) * 1000)
    return deltas


def measure_latency_injected(pipeline, clicks: int = 12, level: float = 0.1, preroll: float = 6.0,
                             info: dict | None = None) -> list[float]:
    """Silent latency test: a click is injected at the pipeline input (no mic, no speakers).

    Measures ring_in -> resampler -> enhancer -> ring_out -> output stream -> cable -> capture
    callback on CABLE Output. The mic's own capture-stream latency (and any Bluetooth/USB transport)
    is NOT included: add it separately. The click goes only to CABLE Output.
    """
    import threading

    mon_dev = find_capture_device("CABLE Output")
    mon = _ClickDetector(mon_dev.default_sample_rate)
    mon_stream = sd.InputStream(
        device=mon_dev.index, samplerate=mon_dev.default_sample_rate, channels=1, dtype="float32",
        callback=mon.callback, latency="low", extra_settings=sd.WasapiSettings(auto_convert=True))

    rate = pipeline.in_rate
    chunk_n = max(1, round(rate / 100))
    n = int(0.004 * rate)
    burst = (np.random.default_rng(1).standard_normal(n) * np.hanning(n) * level).astype(np.float32)
    fire, stop, sent = [False], threading.Event(), []

    def injector() -> None:
        pos = -1
        nxt = time.perf_counter()
        while not stop.is_set():
            chunk = np.zeros(chunk_n, dtype=np.float32)
            if fire[0] and pos < 0:
                pos, fire[0] = 0, False
                sent.append(time.perf_counter())
            if pos >= 0:
                k = min(n - pos, chunk_n)
                chunk[:k] = burst[pos:pos + k]
                pos += k
                if pos >= n:
                    pos = -1
            pipeline.push_input(chunk)
            nxt += chunk_n / rate
            wait = nxt - time.perf_counter()
            if wait > 0:
                time.sleep(wait)  # no busy-wait: spinning would hold the GIL and starve the pipeline

    t = threading.Thread(target=injector, name="cmm-injector", daemon=True)
    pipeline.start(inject=True)
    mon_stream.start()
    t.start()
    try:
        time.sleep(preroll)  # prime the ring, let the drift controller settle, find the noise floor
        mon.arm()
        if info is not None:
            info["start"] = pipeline.snapshot()
        for _ in range(clicks):
            fire[0] = True
            time.sleep(0.8)
        time.sleep(0.3)
        if info is not None:
            info["end"] = pipeline.snapshot()
    finally:
        pipeline.stop()  # first: stopping the injector first would starve the ring and fake underruns
        stop.set()
        t.join(timeout=2)
        mon_stream.stop()
        mon_stream.close()
    deltas = []
    for ts in sent:
        later = [x for x in mon.events if 0 <= x - ts < 0.5]
        if later:
            deltas.append((later[0] - ts) * 1000)
    return deltas


def measure_latency(pipeline, ref_device: CaptureDevice, clicks: int = 12,
                    speaker: str = "Speakers (Realtek") -> LatencyResult:
    spk = _speaker_index(speaker)
    spk_info = sd.query_devices(spk)
    mon_dev = find_capture_device("CABLE Output")

    ref = _ClickDetector(ref_device.default_sample_rate)
    mon = _ClickDetector(mon_dev.default_sample_rate)
    ref_stream = sd.InputStream(
        device=ref_device.index, samplerate=ref_device.default_sample_rate, channels=1,
        dtype="float32", callback=ref.callback, latency="low",
        extra_settings=sd.WasapiSettings(auto_convert=False))
    mon_stream = sd.InputStream(
        device=mon_dev.index, samplerate=mon_dev.default_sample_rate, channels=1,
        dtype="float32", callback=mon.callback, latency="low",
        extra_settings=sd.WasapiSettings(auto_convert=True))

    rate = int(spk_info["default_samplerate"])
    n = int(0.004 * rate)
    rng = np.random.default_rng(1)
    burst = (rng.standard_normal(n) * np.hanning(n) * 0.8).astype(np.float32)
    chans = min(2, spk_info["max_output_channels"])
    click = np.tile(burst[:, None], (1, chans))

    pipeline.start()
    ref_stream.start()
    mon_stream.start()
    try:
        time.sleep(2.0)  # let the pipeline prime and measure the noise floor
        ref.arm()
        mon.arm()
        for _ in range(clicks):
            sd.play(click, rate, device=spk, extra_settings=sd.WasapiSettings(auto_convert=True))
            time.sleep(1.0)
        time.sleep(0.5)
    finally:
        ref_stream.stop()
        mon_stream.stop()
        ref_stream.close()
        mon_stream.close()
        pipeline.stop()

    deltas = []
    for t_ref in ref.events:
        later = [t for t in mon.events if 0 <= t - t_ref < 0.5]
        if later:
            deltas.append((later[0] - t_ref) * 1000)
    peak = max(ref.click_peaks, default=0.0)
    return LatencyResult(deltas, clicks, len(ref.events), len(mon.events),
                         20 * np.log10(max(peak, 1e-9)))


def measure_latency_rust(in_rate: int, clicks: int = 12, level: float = 0.1, settle: float = 15.0,
                         info: dict | None = None, **engine_kwargs) -> list[float]:
    """Silent latency test on the Rust engine: the click is generated inside Rust (paced test source).

    Same definition as `measure_latency_injected`: engine input -> CABLE Output capture callback (a PortAudio
    monitor stream here), timestamps on the QPC clock shared by Rust and Python's perf_counter.
    """
    import cleanmymic_core as core

    mon_dev = find_capture_device("CABLE Output")
    mon = _ClickDetector(mon_dev.default_sample_rate)
    mon_stream = sd.InputStream(
        device=mon_dev.index, samplerate=mon_dev.default_sample_rate, channels=1, dtype="float32",
        callback=mon.callback, latency="low", extra_settings=sd.WasapiSettings(auto_convert=True))
    eng = core.PyEngine(in_rate=in_rate, **engine_kwargs)
    eng.start()
    eng.start_test_source()
    mon_stream.start()
    try:
        time.sleep(settle)
        mon.arm()
        if info is not None:
            info["start"] = eng.stats()
        for _ in range(clicks):
            eng.fire_click(level)
            time.sleep(0.8)
        time.sleep(0.3)
        if info is not None:
            info["end"] = eng.stats()
    finally:
        eng.stop()
        mon_stream.stop()
        mon_stream.close()
    sent = eng.click_times()
    deltas = []
    for ts in sent:
        later = [x for x in mon.events if 0 <= x - ts < 0.5]
        if later:
            deltas.append((later[0] - ts) * 1000)
    return deltas


def measure_latency_mic_rust(input_name: str, clicks: int = 12, settle: float = 3.0, level: float = 0.8,
                             speaker: str = "Speakers (Realtek", info: dict | None = None,
                             **engine_kwargs) -> tuple[list[float], dict]:
    """Acoustic latency test on the Rust engine (audible clicks from the speakers).

    The engine timestamps the click at the mic with the capture driver's QPC clock (so the speaker/air path cancels
    out); a PortAudio stream on CABLE Output stands in for the app and timestamps its arrival. The delta is
    "sound at the mic's capture timestamp" -> "sample delivered to an app capturing CABLE Output". Transport before
    the PC (Bluetooth radio, USB) is not included unless the driver's timestamp accounts for it.
    """
    import cleanmymic_core as core

    spk = _speaker_index(speaker)
    spk_info = sd.query_devices(spk)
    mon_dev = find_capture_device("CABLE Output")
    mon = _ClickDetector(mon_dev.default_sample_rate)
    mon_stream = sd.InputStream(
        device=mon_dev.index, samplerate=mon_dev.default_sample_rate, channels=1, dtype="float32",
        callback=mon.callback, latency="low", extra_settings=sd.WasapiSettings(auto_convert=True))

    rate = int(spk_info["default_samplerate"])
    n = int(0.008 * rate)  # 8 ms: a headset mic far from the speakers needs more energy than 4 ms
    burst = (np.random.default_rng(1).standard_normal(n) * np.hanning(n) * level).astype(np.float32)
    chans = min(2, spk_info["max_output_channels"])
    click = np.tile(burst[:, None], (1, chans))

    eng = core.PyEngine(input=input_name, **engine_kwargs)
    eng.start()
    mon_stream.start()
    try:
        time.sleep(settle)
        eng.arm_mic_clicks()
        mon.arm()
        plays = []
        for _ in range(clicks):
            plays.append(time.perf_counter())
            sd.play(click, rate, device=spk, extra_settings=sd.WasapiSettings(auto_convert=True))
            time.sleep(1.2)
        time.sleep(0.5)
        stats = eng.stats()
    finally:
        eng.stop()
        mon_stream.stop()
        mon_stream.close()
    mic_times = eng.mic_click_times()
    # Background voices can trigger both detectors: only accept events inside the window that follows the
    # moment we started each click (we know when we played it), one per click.
    deltas = []
    for t_play in plays:
        mic = [t for t in mic_times if t_play <= t <= t_play + 0.6]
        if not mic:
            continue
        later = [x for x in mon.events if mic[0] <= x <= mic[0] + 0.8]
        if later:
            deltas.append((later[0] - mic[0]) * 1000)
    stats["mic_clicks"] = len(mic_times)
    stats["mon_clicks"] = len(mon.events)
    stats["clicks_played"] = len(plays)
    return deltas, stats
