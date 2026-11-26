"""Spike: digital click -> CABLE Input via IAudioClient3 low-latency shared mode -> CABLE Output.

Compares the click delay (render hand-over -> capture callback) for different engine periods against
the PortAudio baseline (~95-107 ms). Run with throw-away deps:
    uv run --with comtypes --with pycaw python -W ignore tools/spike_ac3_baseline.py
"""

from __future__ import annotations

import ctypes
import statistics
import sys
import threading
import time
from ctypes import HRESULT, POINTER, c_void_p, wintypes
from pathlib import Path

import comtypes
import numpy as np
import sounddevice as sd
from comtypes import COMMETHOD, GUID, IUnknown

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
from pycaw.utils import AudioUtilities

from cleanmymic.devices import find_capture_device
from cleanmymic.measure import _ClickDetector
from spike_engine_period import UINT32, WAVEFORMATEX, IAudioClient3


class IAudioRenderClient(IUnknown):
    _iid_ = GUID("{F294ACFC-3146-4483-A7BF-ADDCA7C260E2}")
    _methods_ = (
        COMMETHOD([], HRESULT, "GetBuffer", (["in"], UINT32, "n"), (["in"], POINTER(c_void_p), "ppData")),
        COMMETHOD([], HRESULT, "ReleaseBuffer", (["in"], UINT32, "n"), (["in"], wintypes.DWORD, "flags")),
    )


k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateEventW.restype = wintypes.HANDLE
k32.CreateEventW.argtypes = [c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.WaitForSingleObject.restype = wintypes.DWORD

AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
AUDCLNT_BUFFERFLAGS_SILENT = 0x2


def render_thread(period_frames: int, stop: threading.Event, fire: list, sent: list, info: dict) -> None:
    comtypes.CoInitializeEx(0)  # MTA: every COM object below lives and dies in this thread
    from cleanmymic.winutil import prepare_audio_thread
    prepare_audio_thread()
    try:
        enumerator = AudioUtilities.GetDeviceEnumerator()
        dev = next(d for d in AudioUtilities.GetAllDevices()
                   if (d.FriendlyName or "").startswith("CABLE Input") and "16ch" not in (d.FriendlyName or ""))
        mm = enumerator.GetDevice(dev.id)
        client = mm.Activate(IAudioClient3._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(IAudioClient3)
        fmt = c_void_p()
        client.GetMixFormat(ctypes.byref(fmt))
        wf = ctypes.cast(fmt, POINTER(WAVEFORMATEX)).contents
        rate, chans, block = wf.nSamplesPerSec, wf.nChannels, wf.nBlockAlign
        event = k32.CreateEventW(None, False, False, None)
        client.InitializeSharedAudioStream(AUDCLNT_STREAMFLAGS_EVENTCALLBACK, period_frames, fmt, None)
        client.SetEventHandle(event)
        buf_frames = client.GetBufferSize()
        pv = c_void_p()
        client.GetService(ctypes.byref(GUID("{F294ACFC-3146-4483-A7BF-ADDCA7C260E2}")), ctypes.byref(pv))
        render = ctypes.cast(pv, POINTER(IAudioRenderClient))
        info.update(rate=rate, chans=chans, buf_frames=buf_frames)

        n = int(0.004 * rate)
        burst = (np.random.default_rng(1).standard_normal(n) * np.hanning(n) * 0.8).astype(np.float32)
        pos = -1

        p = c_void_p()
        render.GetBuffer(buf_frames, ctypes.byref(p))
        render.ReleaseBuffer(buf_frames, AUDCLNT_BUFFERFLAGS_SILENT)
        client.Start()
        while not stop.is_set():
            if k32.WaitForSingleObject(event, 200) != 0:
                continue
            avail = buf_frames - client.GetCurrentPadding()
            if avail <= 0:
                continue
            render.GetBuffer(avail, ctypes.byref(p))
            out = np.zeros((avail, chans), dtype=np.float32)
            if fire[0] and pos < 0:
                pos, fire[0] = 0, False
                sent.append(time.perf_counter())
            if pos >= 0:
                k = min(n - pos, avail)
                out[:k, :] = burst[pos:pos + k, None]
                pos += k
                if pos >= n:
                    pos = -1
            ctypes.memmove(p, out.ctypes.data, avail * block)
            render.ReleaseBuffer(avail, 0)
        client.Stop()
    except Exception as e:  # noqa: BLE001
        info["error"] = repr(e)
    finally:
        comtypes.CoUninitialize()


def run(period_frames: int, clicks: int = 10) -> None:
    mon_dev = find_capture_device("CABLE Output")
    mon = _ClickDetector(mon_dev.default_sample_rate)
    mon_stream = sd.InputStream(
        device=mon_dev.index, samplerate=mon_dev.default_sample_rate, channels=1, dtype="float32",
        callback=mon.callback, latency="low", extra_settings=sd.WasapiSettings(auto_convert=True))
    stop, fire, sent, info = threading.Event(), [False], [], {}
    t = threading.Thread(target=render_thread, args=(period_frames, stop, fire, sent, info), daemon=True)
    mon_stream.start()
    t.start()
    try:
        time.sleep(2.0)
        if "error" in info:
            print(f"period {period_frames}: ERROR {info['error']}")
            return
        mon.arm()
        for _ in range(clicks):
            fire[0] = True
            time.sleep(0.8)
        time.sleep(0.3)
    finally:
        stop.set()
        t.join(timeout=2)
        mon_stream.stop()
        mon_stream.close()
    deltas = []
    for ts in sent:
        later = [x for x in mon.events if 0 <= x - ts < 0.5]
        if later:
            deltas.append((later[0] - ts) * 1000)
    tag = f"AC3 period={period_frames}f ({period_frames * 1000 / info.get('rate', 48000):.1f} ms, buffer {info.get('buf_frames')}f)"
    if deltas:
        print(f"{tag}: sent={len(sent)} heard={len(deltas)} median={statistics.median(deltas):.1f} "
              f"min={min(deltas):.1f} max={max(deltas):.1f} ms")
    else:
        print(f"{tag}: sent={len(sent)} heard=0")


if __name__ == "__main__":
    for frames in (480, 240, 128):
        run(frames)
