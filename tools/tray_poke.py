"""Send the messages Windows would send to a running CleanMyMic window (for smoke tests; no keystrokes involved).

    uv run python tools/tray_poke.py hotkey|click|quit
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes as wt

WM_HOTKEY, WM_APP, WM_LBUTTONUP = 0x0312, 0x8000, 0x0202


def main() -> int:
    action = sys.argv[1] if len(sys.argv) > 1 else "hotkey"
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.FindWindowW.restype = wt.HWND
    u.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    hwnd = u.FindWindowW("CleanMyMicTrayWindow", None)
    if not hwnd:
        print("CleanMyMic window not found")
        return 1
    msgs = {"hotkey": (WM_HOTKEY, 1, 0), "click": (WM_APP + 1, 1, WM_LBUTTONUP), "quit": (WM_APP + 2, 0, 0)}
    u.PostMessageW(hwnd, *msgs[action])
    print(f"posted {action}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
