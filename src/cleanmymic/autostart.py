"""Start with Windows: a per-user value in HKCU\\...\\Run (no admin rights, removable from Task Manager > Startup)."""

from __future__ import annotations

import sys

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
DEFAULT_NAME = "CleanMyMic"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def default_command() -> str:
    """Command line to start the packaged app (empty when running from a source checkout)."""
    return f'"{sys.executable}"' if is_frozen() else ""


def is_enabled(name: str = DEFAULT_NAME) -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, name)
            return bool(value)
    except OSError:
        return False


def set_enabled(on: bool, name: str = DEFAULT_NAME, command: str | None = None) -> bool:
    import winreg

    cmd = command if command is not None else default_command()
    try:
        if on:
            if not cmd:
                return False
            # A brand-new Windows profile may not have the Run key yet: create it instead of failing.
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, cmd)
        else:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass  # the key or the value is missing: already disabled
        return True
    except OSError:
        return False
