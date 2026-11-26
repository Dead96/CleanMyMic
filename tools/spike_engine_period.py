"""Spike: what shared-mode engine periods do the endpoints expose? (IAudioClient3)

Run with throw-away deps (not part of the project environment):
    uv run --with comtypes --with pycaw python tools/spike_engine_period.py [name filter]

For every active endpoint it prints the default / fundamental / minimum / maximum shared-mode engine
period in frames and ms for the endpoint's mix format, plus the classic GetDevicePeriod values.
A small minimum period (a few ms) means low-latency shared mode is possible on that endpoint.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import HRESULT, POINTER, c_int, c_longlong, c_uint32, c_void_p, wintypes

import comtypes
from comtypes import COMMETHOD, GUID, IUnknown
from pycaw.utils import AudioUtilities

BOOL = wintypes.BOOL
UINT32 = c_uint32
REFERENCE_TIME = c_longlong


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", wintypes.WORD), ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD), ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD), ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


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
        COMMETHOD([], HRESULT, "IsOffloadCapable", (["in"], c_int, "Category"), (["in"], POINTER(BOOL), "p")),
        COMMETHOD([], HRESULT, "SetClientProperties", (["in"], c_void_p, "p")),
        COMMETHOD([], HRESULT, "GetBufferSizeLimits", (["in"], c_void_p, "pFormat"), (["in"], BOOL, "Event"),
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


def main() -> None:
    needle = (sys.argv[1] if len(sys.argv) > 1 else "").lower()
    comtypes.CoInitialize()
    enumerator = AudioUtilities.GetDeviceEnumerator()
    devices = AudioUtilities.GetAllDevices()
    print(f"{'endpoint':<62} {'rate':>6} {'ch':>2} | {'default':>9} {'fundam.':>9} {'MIN':>9} {'max':>9} | dev.period def/min")
    for d in devices:
        name = d.FriendlyName or ""
        if needle and needle not in name.lower():
            continue
        try:
            mm = enumerator.GetDevice(d.id)
            client = mm.Activate(IAudioClient3._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(IAudioClient3)
            fmt = c_void_p()
            client.GetMixFormat(ctypes.byref(fmt))
            wf = ctypes.cast(fmt, POINTER(WAVEFORMATEX)).contents
            dflt, fund, mn, mx = UINT32(), UINT32(), UINT32(), UINT32()
            client.GetSharedModeEnginePeriod(fmt, ctypes.byref(dflt), ctypes.byref(fund),
                                             ctypes.byref(mn), ctypes.byref(mx))
            p_def, p_min = REFERENCE_TIME(), REFERENCE_TIME()
            client.GetDevicePeriod(ctypes.byref(p_def), ctypes.byref(p_min))
            r = wf.nSamplesPerSec

            def ms(v: int, r: int = r) -> str:
                return f"{v:>4}f/{v * 1000 / r:4.1f}ms"

            print(f"{name[:62]:<62} {r:>6} {wf.nChannels:>2} | {ms(dflt.value)} {ms(fund.value)} "
                  f"{ms(mn.value)} {ms(mx.value)} | {p_def.value / 1e4:.1f}/{p_min.value / 1e4:.1f} ms")
        except Exception as e:  # noqa: BLE001 - spike script: report and continue
            print(f"{name[:62]:<62} ERR {str(e)[:70]}")


if __name__ == "__main__":
    main()
