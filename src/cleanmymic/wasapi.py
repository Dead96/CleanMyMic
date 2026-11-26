"""Low-latency WASAPI shared-mode render via IAudioClient3 (bypasses PortAudio's fixed ~22 ms buffer).

PortAudio opens shared streams with a 1056-frame buffer and cannot use IAudioClient3. VB-Cable's render
endpoint exposes a 128-frame (2.7 ms) minimum engine period, so we drive it ourselves with an
event-driven render loop running in its own thread (all COM objects live in that thread).
"""

from __future__ import annotations

import ctypes
import threading
import time
import warnings
from collections.abc import Callable
from ctypes import HRESULT, POINTER, c_int, c_longlong, c_uint32, c_void_p, wintypes

import numpy as np

from .winutil import prepare_audio_thread

try:  # Windows-only dependencies
    import comtypes
    from comtypes import COMMETHOD, GUID, IUnknown

    _HAVE_COM = True
except ImportError:  # pragma: no cover - non-Windows
    _HAVE_COM = False

UINT32 = c_uint32
REFERENCE_TIME = c_longlong
AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
AUDCLNT_BUFFERFLAGS_SILENT = 0x2


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", wintypes.WORD), ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD), ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD), ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


if _HAVE_COM:

    class IAudioClient(IUnknown):
        _iid_ = GUID("{1CB9AD4C-DBFA-4c32-B178-C2F568A703B2}")
        _methods_ = (
            COMMETHOD([], HRESULT, "Initialize", (["in"], c_int, "ShareMode"), (["in"], wintypes.DWORD, "Flags"),
                      (["in"], REFERENCE_TIME, "BufferDuration"), (["in"], REFERENCE_TIME, "Periodicity"),
                      (["in"], c_void_p, "pFormat"), (["in"], c_void_p, "SessionGuid")),
            COMMETHOD([], HRESULT, "GetBufferSize", (["out"], POINTER(UINT32), "pFrames")),
            COMMETHOD([], HRESULT, "GetStreamLatency", (["out"], POINTER(REFERENCE_TIME), "pLatency")),
            COMMETHOD([], HRESULT, "GetCurrentPadding", (["out"], POINTER(UINT32), "pPadding")),
            COMMETHOD([], HRESULT, "IsFormatSupported", (["in"], c_int, "ShareMode"),
                      (["in"], c_void_p, "pFormat"), (["in"], c_void_p, "ppClosest")),
            COMMETHOD([], HRESULT, "GetMixFormat", (["in"], POINTER(c_void_p), "ppFormat")),
            COMMETHOD([], HRESULT, "GetDevicePeriod", (["in"], POINTER(REFERENCE_TIME), "pDefault"),
                      (["in"], POINTER(REFERENCE_TIME), "pMin")),
            COMMETHOD([], HRESULT, "Start"), COMMETHOD([], HRESULT, "Stop"), COMMETHOD([], HRESULT, "Reset"),
            COMMETHOD([], HRESULT, "SetEventHandle", (["in"], wintypes.HANDLE, "h")),
            COMMETHOD([], HRESULT, "GetService", (["in"], c_void_p, "riid"), (["in"], POINTER(c_void_p), "ppv")),
        )

    class IAudioClient2(IAudioClient):
        _iid_ = GUID("{726778CD-F60A-4eda-82DE-E47610CD78AA}")
        _methods_ = (
            COMMETHOD([], HRESULT, "IsOffloadCapable", (["in"], c_int, "Category"), (["in"], POINTER(wintypes.BOOL), "p")),
            COMMETHOD([], HRESULT, "SetClientProperties", (["in"], c_void_p, "p")),
            COMMETHOD([], HRESULT, "GetBufferSizeLimits", (["in"], c_void_p, "pFormat"), (["in"], wintypes.BOOL, "Event"),
                      (["in"], POINTER(REFERENCE_TIME), "pMin"), (["in"], POINTER(REFERENCE_TIME), "pMax")),
        )

    class IAudioClient3(IAudioClient2):
        _iid_ = GUID("{7ED4EE07-8E67-4CD4-8C1A-2B7A5987AD42}")
        _methods_ = (
            COMMETHOD([], HRESULT, "GetSharedModeEnginePeriod", (["in"], c_void_p, "pFormat"),
                      (["in"], POINTER(UINT32), "pDefault"), (["in"], POINTER(UINT32), "pFundamental"),
                      (["in"], POINTER(UINT32), "pMin"), (["in"], POINTER(UINT32), "pMax")),
            COMMETHOD([], HRESULT, "GetCurrentSharedModeEnginePeriod", (["in"], POINTER(c_void_p), "ppFormat"),
                      (["in"], POINTER(UINT32), "pCurrent")),
            COMMETHOD([], HRESULT, "InitializeSharedAudioStream", (["in"], wintypes.DWORD, "Flags"),
                      (["in"], UINT32, "Period"), (["in"], c_void_p, "pFormat"), (["in"], c_void_p, "SessionGuid")),
        )

    class IAudioRenderClient(IUnknown):
        _iid_ = GUID("{F294ACFC-3146-4483-A7BF-ADDCA7C260E2}")
        _methods_ = (
            COMMETHOD([], HRESULT, "GetBuffer", (["in"], UINT32, "n"), (["in"], POINTER(c_void_p), "ppData")),
            COMMETHOD([], HRESULT, "ReleaseBuffer", (["in"], UINT32, "n"), (["in"], wintypes.DWORD, "flags")),
        )


_k32 = ctypes.WinDLL("kernel32", use_last_error=True) if hasattr(ctypes, "WinDLL") else None
if _k32 is not None:
    _k32.CreateEventW.restype = wintypes.HANDLE
    _k32.CreateEventW.argtypes = [c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]


class RendererError(RuntimeError):
    """The low-latency renderer could not be set up (caller should fall back to PortAudio)."""


class LowLatencyRenderer:
    """Event-driven IAudioClient3 render loop pulling mono float32 samples from `read(n)`.

    `read(n)` must return up to n samples (fewer = underrun, the rest is zero-filled). `can_start()`
    gates the start of real audio (priming); until then silence is rendered. `on_cycle(frames, got,
    fill)` is invoked once per period for statistics.
    """

    def __init__(
        self,
        name_substring: str,
        read: Callable[[int], np.ndarray],
        can_start: Callable[[], bool],
        on_cycle: Callable[[int, int], None] | None = None,
        period_frames: int = 128,
        sample_rate: int = 48_000,
        queue_periods: int = 3,
    ) -> None:
        self._queue_periods = queue_periods
        if not _HAVE_COM:
            raise RendererError("comtypes is not available")
        self._name = name_substring
        self._read = read
        self._can_start = can_start
        self._on_cycle = on_cycle
        self._period = period_frames
        self._rate = sample_rate
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self.error: str | None = None
        self.stalls = 0  # 100 ms waits without a render event
        self.cycles = 0  # render events handled
        self.starved = 0  # events that found the device buffer empty after start (dropouts)
        self.gaps = {"gt5ms": 0, "gt10ms": 0, "gt30ms": 0, "max_ms": 0.0}  # time between render events
        self._last_event = 0.0
        self.info: dict = {}
        self.thread_info: dict = {}

    # ---- lifecycle -------------------------------------------------------------------------
    def start(self, timeout: float = 5.0) -> None:
        self._thread = threading.Thread(target=self._run, name="cmm-render", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            self._stop.set()
            raise RendererError("renderer start timed out")
        if self.error:
            raise RendererError(self.error)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)

    @property
    def latency_ms(self) -> float:
        """Upper-bound estimate: one device buffer."""
        return self.info.get("buffer_frames", 0) * 1000.0 / max(1, self.info.get("rate", self._rate))

    # ---- render thread ---------------------------------------------------------------------
    def _open(self):
        from pycaw.utils import AudioUtilities

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            enumerator = AudioUtilities.GetDeviceEnumerator()
            devices = AudioUtilities.GetAllDevices()
        needle = self._name.lower()
        last_err = "no endpoint matches " + repr(self._name)
        for d in devices:
            fname = d.FriendlyName or ""
            if needle not in fname.lower():
                continue
            try:
                mm = enumerator.GetDevice(d.id)
                client = mm.Activate(IAudioClient3._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(IAudioClient3)
                fmt = c_void_p()
                client.GetMixFormat(ctypes.byref(fmt))
                wf = ctypes.cast(fmt, POINTER(WAVEFORMATEX)).contents
                if wf.nSamplesPerSec != self._rate:
                    last_err = f"{fname}: mix rate {wf.nSamplesPerSec} Hz (need {self._rate})"
                    continue
                dflt, fund, mn, mx = UINT32(), UINT32(), UINT32(), UINT32()
                client.GetSharedModeEnginePeriod(fmt, ctypes.byref(dflt), ctypes.byref(fund),
                                                 ctypes.byref(mn), ctypes.byref(mx))
                period = max(mn.value, min(self._period, mx.value))
                period -= period % max(1, fund.value) if fund.value > 1 else 0
                event = _k32.CreateEventW(None, False, False, None)
                client.InitializeSharedAudioStream(AUDCLNT_STREAMFLAGS_EVENTCALLBACK, period, fmt, None)
                client.SetEventHandle(event)
                buf_frames = client.GetBufferSize()
                pv = c_void_p()
                client.GetService(ctypes.byref(IAudioRenderClient._iid_), ctypes.byref(pv))
                render = ctypes.cast(pv, POINTER(IAudioRenderClient))
                self.info = {"endpoint": fname, "rate": wf.nSamplesPerSec, "channels": wf.nChannels,
                             "block_align": wf.nBlockAlign, "period_frames": period,
                             "min_period_frames": mn.value, "buffer_frames": buf_frames}
                return client, render, event
            except Exception as e:  # noqa: BLE001 - try the next endpoint with a similar name
                last_err = f"{fname}: {e}"
        raise RendererError(last_err)

    def _run(self) -> None:
        comtypes.CoInitializeEx(0)  # MTA; every COM object below lives and dies in this thread
        event = None
        try:
            try:
                client, render, event = self._open()
            except Exception as e:  # noqa: BLE001
                self.error = str(e)
                return
            finally:
                self._ready.set()
            self.thread_info = prepare_audio_thread()
            chans, block, buf_frames = self.info["channels"], self.info["block_align"], self.info["buffer_frames"]
            p = c_void_p()
            # Pre-fill only two periods of silence: whatever sits in the device buffer is pure latency.
            fill_target = min(buf_frames, self._queue_periods * self.info["period_frames"])
            prefill = fill_target
            render.GetBuffer(prefill, ctypes.byref(p))
            render.ReleaseBuffer(prefill, AUDCLNT_BUFFERFLAGS_SILENT)
            client.Start()
            started = False
            while not self._stop.is_set():
                if _k32.WaitForSingleObject(event, 100) != 0:
                    if started:
                        self.stalls += 1  # no render event for 100 ms: the engine/driver stopped calling us
                    continue
                self.cycles += 1
                now = time.perf_counter()
                if started and self._last_event:
                    gap = (now - self._last_event) * 1000
                    g = self.gaps
                    g["max_ms"] = max(g["max_ms"], gap)
                    if gap > 5:
                        g["gt5ms"] += 1
                    if gap > 10:
                        g["gt10ms"] += 1
                    if gap > 30:
                        g["gt30ms"] += 1
                self._last_event = now
                padding = client.GetCurrentPadding()
                if started and padding == 0:
                    self.starved += 1  # the device ran dry before we woke up: an audible dropout
                # Top the device buffer up to a fixed fill (2 periods): whatever is queued is pure latency,
                # but writing a fixed amount per event would under-feed whenever an event is late or skipped.
                n = min(buf_frames - padding, max(0, fill_target - padding))
                if n <= 0:
                    continue
                render.GetBuffer(n, ctypes.byref(p))
                if not started and self._can_start():
                    started = True
                if started:
                    mono = self._read(n)
                    got = len(mono)
                    if self._on_cycle:
                        self._on_cycle(n, got)
                    out = np.zeros((n, chans), dtype=np.float32)
                    if got:
                        out[:got, :] = mono[:, None]
                    ctypes.memmove(p, out.ctypes.data, n * block)
                    render.ReleaseBuffer(n, 0)
                else:
                    render.ReleaseBuffer(n, AUDCLNT_BUFFERFLAGS_SILENT)
            client.Stop()
        except Exception as e:  # noqa: BLE001
            self.error = self.error or f"render loop failed: {e}"
        finally:
            if event:
                _k32.CloseHandle(event)
            comtypes.CoUninitialize()
            self._ready.set()
