"""List processes with an ACTIVE capture session on "CABLE Output" (i.e. apps using it as a microphone).

    uv run --with comtypes --with pycaw python -W ignore tools/who_uses_cable_output.py
Exit code 0 = nobody else is capturing from the cable, 1 = at least one active capturer, 2 = error.
"""

from __future__ import annotations

import sys

import comtypes
import psutil
from pycaw.api.audiopolicy import IAudioSessionControl2, IAudioSessionManager2
from pycaw.utils import AudioUtilities


def main() -> int:
    enumerator = AudioUtilities.GetDeviceEnumerator()
    dev = next((d for d in AudioUtilities.GetAllDevices()
                if (d.FriendlyName or "").startswith("CABLE Output")), None)
    if dev is None:
        print("CABLE Output endpoint not found")
        return 2
    mm = enumerator.GetDevice(dev.id)
    mgr = mm.Activate(IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(IAudioSessionManager2)
    sessions = mgr.GetSessionEnumerator()
    active = []
    for i in range(sessions.GetCount()):
        ctl = sessions.GetSession(i)
        state = ctl.GetState()  # 0 inactive, 1 active, 2 expired
        ctl2 = ctl.QueryInterface(IAudioSessionControl2)
        pid = ctl2.GetProcessId()
        try:
            name = psutil.Process(pid).name() if pid else "system"
        except Exception:  # noqa: BLE001
            name = f"pid {pid}"
        print(f"session {i}: pid={pid} ({name}) state={state}")
        if state == 1:
            active.append(name)
    if active:
        print("ACTIVE capturers on CABLE Output:", ", ".join(sorted(set(active))))
        return 1
    print("No active capturers on CABLE Output.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
