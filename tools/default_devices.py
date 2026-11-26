"""Read-only: which Windows default audio devices (console / communications, playback / recording) are set.

    uv run --with comtypes --with pycaw python -W ignore tools/default_devices.py

Why it matters: if "CABLE Input" is the default playback or communications device, call apps set to "Default" send the
remote participants' voices into the virtual cable, i.e. into the microphone feed (an echo loop for the other side).
"""

from __future__ import annotations

import warnings

from pycaw.utils import AudioUtilities

# EDataFlow: eRender=0, eCapture=1; ERole: eConsole=0, eMultimedia=1, eCommunications=2
FLOWS = {0: "playback", 1: "recording"}
ROLES = {0: "default (console)", 2: "default communications"}


def main() -> None:
    warnings.simplefilter("ignore")
    en = AudioUtilities.GetDeviceEnumerator()
    names = {}
    for d in AudioUtilities.GetAllDevices():
        names[d.id] = d.FriendlyName
    for flow, flabel in FLOWS.items():
        for role, rlabel in ROLES.items():
            try:
                dev = en.GetDefaultAudioEndpoint(flow, role)
                print(f"{flabel:<10} {rlabel:<24} -> {names.get(dev.GetId(), dev.GetId())}")
            except Exception as e:  # noqa: BLE001
                print(f"{flabel:<10} {rlabel:<24} -> (none: {str(e)[:40]})")


if __name__ == "__main__":
    main()
