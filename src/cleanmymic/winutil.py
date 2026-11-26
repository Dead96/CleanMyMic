"""Windows scheduling helpers for glitch-free audio. All calls are best-effort."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

_IS_WIN = sys.platform == "win32"


class _ThrottleState(ctypes.Structure):
    _fields_ = [
        ("Version", wintypes.ULONG),
        ("ControlMask", wintypes.ULONG),
        ("StateMask", wintypes.ULONG),
    ]


def _kernel32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetCurrentProcess.argtypes = []
    k32.GetCurrentThread.restype = wintypes.HANDLE
    k32.GetCurrentThread.argtypes = []
    k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.SetPriorityClass.restype = wintypes.BOOL
    k32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
    k32.SetThreadPriority.restype = wintypes.BOOL
    k32.SetProcessInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ]
    k32.SetProcessInformation.restype = wintypes.BOOL
    return k32


def boost_process() -> dict[str, bool]:
    """Raise process priority and opt out of EcoQoS / power throttling (hybrid CPUs!)."""
    if not _IS_WIN:
        return {}
    k32 = _kernel32()
    handle = k32.GetCurrentProcess()
    HIGH_PRIORITY_CLASS = 0x00000080
    res = {"priority_high": bool(k32.SetPriorityClass(handle, HIGH_PRIORITY_CLASS))}
    # ControlMask=1 (EXECUTION_SPEED) with StateMask=0 -> throttling explicitly disabled.
    state = _ThrottleState(1, 1, 0)
    ProcessPowerThrottling = 4
    res["throttling_disabled"] = bool(
        k32.SetProcessInformation(
            handle, ProcessPowerThrottling, ctypes.byref(state), ctypes.sizeof(state)
        )
    )
    return res


def prepare_audio_thread(task: str = "Pro Audio") -> dict[str, bool]:
    """Call from the thread that does the DSP: MMCSS registration + higher thread priority."""
    if not _IS_WIN:
        return {}
    k32 = _kernel32()
    res = {}
    try:
        avrt = ctypes.WinDLL("avrt", use_last_error=True)
        avrt.AvSetMmThreadCharacteristicsW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        avrt.AvSetMmThreadCharacteristicsW.restype = wintypes.HANDLE
        idx = wintypes.DWORD(0)
        res["mmcss"] = bool(avrt.AvSetMmThreadCharacteristicsW(task, ctypes.byref(idx)))
    except OSError:
        res["mmcss"] = False
    THREAD_PRIORITY_HIGHEST = 2
    res["thread_highest"] = bool(
        k32.SetThreadPriority(k32.GetCurrentThread(), THREAD_PRIORITY_HIGHEST)
    )
    return res
