"""Real-time pipeline: mic -> ring -> resample (drift-adaptive) -> enhancer -> ring -> virtual cable.

Threads
  * PortAudio input callback : copies mic samples into `ring_in` and wakes the worker.
  * worker thread            : 10 ms chunks -> resample to 48 kHz -> enhancer -> `ring_out`.
  * output                   : by default a low-latency IAudioClient3 render loop (`wasapi.py`, 128-frame
                               periods); falls back to a PortAudio shared-mode stream if that fails.
                               Either way it drains `ring_out`, never blocks and zero-fills on underrun.

The drift controller regulates the *trough* of `ring_out` (its fill just before the worker writes a new
frame): that is the quantity that decides whether the output ever starves.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

import numpy as np
import sounddevice as sd

from .devices import CaptureDevice, PlaybackDevice
from .drift import DriftController
from .enhancers import Enhancer, Passthrough
from .resample import FRAME, MODEL_RATE, StreamResampler
from .ring import Ring
from .wasapi import LowLatencyRenderer, RendererError

# Desired trough of ring_out (ms) per output API: IAudioClient3 pulls every 2.7 ms without bursts,
# PortAudio's 1056-frame buffer pulls in bursts and needs about two blocks of reserve.
DEFAULT_TARGET_MS = {"wasapi3": 20.0, "portaudio": 20.0}


@dataclass
class Stats:
    out_underruns: int = 0  # render cycles that found too little data (after priming)
    out_missing_samples: int = 0
    out_callbacks: int = 0
    min_fill_samples: int = 1 << 30  # lowest ring_out fill seen when the output read (jitter margin)
    in_overruns: int = 0  # samples dropped because ring_in was full
    out_overruns: int = 0  # samples dropped because ring_out was full
    pa_input_overflow: int = 0  # PortAudio-reported flags
    pa_output_underflow: int = 0
    frames_processed: int = 0
    max_frame_ms: float = 0.0
    sum_frame_ms: float = 0.0
    worker_info: dict = field(default_factory=dict)
    underrun_events: list = field(default_factory=list)  # (render cycle index, fill before read)

    @property
    def glitches(self) -> int:
        return self.out_underruns + self.in_overruns + self.out_overruns


class Pipeline:
    def __init__(
        self,
        input_device: CaptureDevice,
        output_device: PlaybackDevice,
        enhancer: Enhancer | None = None,
        target_ms: float | None = None,
        latency: str | float = "low",
        output_api: str = "wasapi3",
        period_frames: int = 128,
        queue_periods: int = 3,
    ) -> None:
        if output_api not in DEFAULT_TARGET_MS:
            raise ValueError(f"output_api must be one of {sorted(DEFAULT_TARGET_MS)}")
        self._latency = latency
        self.input_device = input_device
        self.output_device = output_device
        self.enhancer: Enhancer = enhancer or Passthrough()
        self.stats = Stats()
        self.output_api = output_api
        self.output_api_used: str | None = None
        self.fallback_reason: str | None = None
        self._period_frames = period_frames
        self._queue_periods = queue_periods
        self._user_target_ms = target_ms

        self.in_rate = float(input_device.default_sample_rate)
        self._chunk_in = max(1, round(self.in_rate / 100))  # 10 ms of input
        self._resampler = StreamResampler(self.in_rate, chunk_in=self._chunk_in)
        self.drift = DriftController(target=0.0)
        self._prime = 0
        self._set_target(target_ms if target_ms is not None else DEFAULT_TARGET_MS[output_api])
        self.ring_in = Ring(int(self.in_rate))  # 1 s
        self.ring_out = Ring(MODEL_RATE)  # 1 s
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._primed = False
        self._worker: threading.Thread | None = None
        self._in_stream: sd.InputStream | None = None
        self._out_stream: sd.OutputStream | None = None
        self._renderer: LowLatencyRenderer | None = None

    def _set_target(self, target_ms: float) -> None:
        self.target_ms = target_ms
        target = int(target_ms / 1000 * MODEL_RATE)
        self.drift.target = float(target)
        # The trough is the fill just before the next frame arrives, one frame (10 ms) after priming:
        # to land on `target` the ring must hold target + one frame when rendering starts.
        self._prime = target + FRAME

    # ---- audio callbacks -------------------------------------------------------------------
    def _on_input(self, indata, frames, _t, status) -> None:
        if status.input_overflow:
            self.stats.pa_input_overflow += 1
        written = self.ring_in.write(indata[:, 0])
        if written < frames:
            self.stats.in_overruns += frames - written
        self._wake.set()

    def _can_start(self) -> bool:
        if self.ring_out.available() >= self._prime:
            self._primed = True
        return self._primed

    def _render_read(self, n: int) -> np.ndarray:
        """Called once per render cycle by the output: returns up to n samples (fewer = underrun)."""
        if self._stop.is_set():  # shutting down: the input is gone, an empty ring is expected
            return np.empty(0, dtype=np.float32)
        fill = self.ring_out.available()
        self.stats.out_callbacks += 1
        self.stats.min_fill_samples = min(self.stats.min_fill_samples, fill)
        mono = self.ring_out.read(n)
        if len(mono) < n:
            self.stats.out_underruns += 1
            self.stats.out_missing_samples += n - len(mono)
            if len(self.stats.underrun_events) < 20:
                self.stats.underrun_events.append((self.stats.out_callbacks, fill))
        return mono

    def _on_output(self, outdata, frames, _t, status) -> None:  # PortAudio fallback path
        if status.output_underflow:
            self.stats.pa_output_underflow += 1
        if not self._can_start():
            outdata.fill(0)
            return
        mono = self._render_read(frames)
        got = len(mono)
        if got < frames:
            outdata[got:].fill(0)
        outdata[:got] = mono[:, None]

    # ---- worker ----------------------------------------------------------------------------
    def _run_worker(self) -> None:
        # No MMCSS/priority boost here on purpose: measured over 3 runs, boosting this thread too makes it
        # fight the render thread for the GIL (max event gap 26-36 ms instead of 14-16 ms).
        self.stats.worker_info = {"mmcss": False, "thread_highest": False}
        while not self._stop.is_set():
            self._wake.wait(0.05)
            self._wake.clear()
            while self.ring_in.available() >= self._chunk_in:
                chunk = self.ring_in.read(self._chunk_in)
                frames = self._resampler.push(chunk, self.drift.factor)
                if not frames:
                    continue
                trough = self.ring_out.available()  # lowest point of the fill sawtooth
                for frame in frames:
                    t0 = time.perf_counter()
                    out = self.enhancer.process(frame)
                    dt = (time.perf_counter() - t0) * 1000
                    self.stats.sum_frame_ms += dt
                    self.stats.max_frame_ms = max(self.stats.max_frame_ms, dt)
                    self.stats.frames_processed += 1
                    written = self.ring_out.write(out)
                    if written < len(out):
                        self.stats.out_overruns += len(out) - written
                if self._primed:
                    self.drift.update(trough)

    # ---- lifecycle -------------------------------------------------------------------------
    def push_input(self, chunk: np.ndarray) -> None:
        """Feed samples at the input rate (used instead of a mic stream, e.g. silent latency tests)."""
        written = self.ring_in.write(chunk)
        if written < len(chunk):
            self.stats.in_overruns += len(chunk) - written
        self._wake.set()

    def start(self, inject: bool = False) -> None:
        """Start the pipeline. With `inject=True` no mic stream is opened: call `push_input`."""
        self._stop.clear()
        # NOTE: do not lower sys.setswitchinterval(): at 0.5 ms the GIL convoy stalled the render thread
        # for up to 66 ms (measured); the default 5 ms gives gaps <= 15 ms.
        self._worker = threading.Thread(target=self._run_worker, name="cmm-worker", daemon=True)
        self._worker.start()

        if self.output_api == "wasapi3":
            try:
                renderer = LowLatencyRenderer(
                    self.output_device.name, self._render_read, self._can_start,
                    period_frames=self._period_frames, queue_periods=self._queue_periods,
                )
                renderer.start()
                self._renderer = renderer
                self.output_api_used = "wasapi3"
            except RendererError as e:
                self.fallback_reason = str(e)
        if self._renderer is None:
            self.output_api_used = "portaudio"
            if self._user_target_ms is None:
                self._set_target(DEFAULT_TARGET_MS["portaudio"])
            self._out_stream = sd.OutputStream(
                device=self.output_device.index,
                samplerate=MODEL_RATE,
                channels=min(2, self.output_device.max_output_channels),
                dtype="float32",
                blocksize=FRAME,
                latency=self._latency,
                callback=self._on_output,
                extra_settings=sd.WasapiSettings(auto_convert=True),
            )
            self._out_stream.start()
        if not inject:
            self._in_stream = sd.InputStream(
                device=self.input_device.index,
                samplerate=self.in_rate,
                channels=1,
                dtype="float32",
                blocksize=self._chunk_in,
                latency=self._latency,
                callback=self._on_input,
                extra_settings=sd.WasapiSettings(auto_convert=False),
            )
            self._in_stream.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._renderer is not None:
            self._renderer.stop()
        for s in (self._in_stream, self._out_stream):
            if s is not None:
                s.stop()
                s.close()
        if self._worker is not None:
            self._worker.join(timeout=2)

    # ---- reporting -------------------------------------------------------------------------
    def latency_estimate_ms(self) -> dict[str, float]:
        """Software latency estimate (excludes the Bluetooth/USB transport before the PC)."""
        in_lat = (self._in_stream.latency if self._in_stream else 0.0) * 1000
        if self._renderer is not None:
            out_lat = self._renderer.latency_ms
        else:
            out_lat = (self._out_stream.latency if self._out_stream else 0.0) * 1000
        fill = self.drift.smoothed_fill if self._primed else float(self.ring_out.available())
        ring = (fill + FRAME / 2) / MODEL_RATE * 1000  # trough + half the 10 ms sawtooth
        chunk = self._chunk_in / self.in_rate * 1000  # worker waits for a full 10 ms chunk
        enh = self.enhancer.latency_samples / MODEL_RATE * 1000
        rs = self._resampler.latency_samples / MODEL_RATE * 1000
        return {
            "input_stream": in_lat,
            "chunking": chunk,
            "resampler": rs,
            "enhancer": enh,
            "ring_out": ring,
            "output_stream": out_lat,
            "total": in_lat + chunk + rs + enh + ring + out_lat,
        }

    def snapshot(self) -> dict[str, float]:
        s = self.stats
        n = max(1, s.frames_processed)
        return {
            "fill_ms": self.ring_out.available() / MODEL_RATE * 1000,
            "trough_ms": self.drift.smoothed_fill / MODEL_RATE * 1000,
            "ppm": self.drift.ppm,
            "underruns": s.out_underruns,
            "in_overruns": s.in_overruns,
            "out_overruns": s.out_overruns,
            "pa_in_overflow": s.pa_input_overflow,
            "pa_out_underflow": s.pa_output_underflow,
            "renderer_cycles": self._renderer.cycles if self._renderer else 0,
            "renderer_stalls": self._renderer.stalls if self._renderer else 0,
            "renderer_starved": self._renderer.starved if self._renderer else 0,
            "renderer_error": (self._renderer.error or "") if self._renderer else "",
            "avg_frame_ms": s.sum_frame_ms / n,
            "max_frame_ms": s.max_frame_ms,
        }


def peak_dbfs(x: np.ndarray) -> float:
    p = float(np.max(np.abs(x))) if x.size else 0.0
    return 20 * np.log10(max(p, 1e-12))
