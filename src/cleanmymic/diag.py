"""Cheap load figures for the 30-second log line: system CPU, our own CPU, battery.

Used to match an audible glitch reported later ("stuttering at 10:03") to what the machine was doing. Windows only,
ctypes only (no psutil); every function returns None when the information is not available, and never raises.
"""

import ctypes
import sys
import time
from ctypes import wintypes


class _FileTime(ctypes.Structure):
    _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]

    def value(self) -> int:  # 100 ns units
        return (self.hi << 32) | self.lo


class _PowerStatus(ctypes.Structure):
    _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("percent", ctypes.c_ubyte),
                ("saver", ctypes.c_ubyte), ("life", wintypes.DWORD), ("full", wintypes.DWORD)]


def _system_times() -> tuple[int, int] | None:
    """(busy, total) in 100 ns units since boot, all cores together."""
    if sys.platform != "win32":
        return None
    try:
        idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        total = kernel.value() + user.value()  # kernel time includes idle time
        return total - idle.value(), total
    except Exception:  # noqa: BLE001
        return None


def _process_cpu() -> int | None:
    """Our own CPU time (kernel + user) in 100 ns units."""
    if sys.platform != "win32":
        return None
    try:
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = wintypes.HANDLE  # a pseudo-handle (-1): must not be truncated to 32 bits
        k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
        creation, exit_, kernel, user = _FileTime(), _FileTime(), _FileTime(), _FileTime()
        if not k.GetProcessTimes(k.GetCurrentProcess(), ctypes.byref(creation), ctypes.byref(exit_),
                                 ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return kernel.value() + user.value()
    except Exception:  # noqa: BLE001
        return None


def power_state() -> str:
    """"battery 63%", "AC 80%" or "" when unknown; "(saver)" is added when Windows battery saver is on."""
    if sys.platform != "win32":
        return ""
    try:
        s = _PowerStatus()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)) or s.ac == 255:
            return ""
        text = ("AC" if s.ac == 1 else "battery") + ("" if s.percent == 255 else f" {s.percent}%")
        return text + (" (saver)" if s.saver else "")
    except Exception:  # noqa: BLE001
        return ""


class LoadMeter:
    """CPU use between two calls to `sample()`: (system %, this process as % of one core)."""

    def __init__(self) -> None:
        self._sys = _system_times()
        self._proc = _process_cpu()
        self._t = time.monotonic()

    def sample(self) -> tuple[float | None, float | None]:
        sys_now, proc_now, t_now = _system_times(), _process_cpu(), time.monotonic()
        system = process = None
        if sys_now and self._sys and sys_now[1] > self._sys[1]:
            system = 100.0 * (sys_now[0] - self._sys[0]) / (sys_now[1] - self._sys[1])
        if proc_now is not None and self._proc is not None and t_now > self._t:
            process = 100.0 * ((proc_now - self._proc) * 1e-7) / (t_now - self._t)
        self._sys, self._proc, self._t = sys_now, proc_now, t_now
        return system, process
