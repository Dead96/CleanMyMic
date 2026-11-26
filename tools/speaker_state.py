"""Read-only: master volume and mute of the render and capture endpoints (so a silent speaker is not mistaken for a software bug).

    uv run --with comtypes --with pycaw python -W ignore tools/speaker_state.py
"""

from __future__ import annotations

import warnings

import comtypes
from pycaw.api.endpointvolume import IAudioEndpointVolume
from pycaw.utils import AudioUtilities


def main() -> None:
    warnings.simplefilter("ignore")
    enumerator = AudioUtilities.GetDeviceEnumerator()
    for d in AudioUtilities.GetAllDevices():
        name = d.FriendlyName or ""
        if not name.startswith(("Speakers", "CABLE", "Headphones", "Microphone", "Headset")):
            continue
        try:
            dev = enumerator.GetDevice(d.id)
            ep = dev.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(IAudioEndpointVolume)
            print(f"{name:<55} volume {ep.GetMasterVolumeLevelScalar() * 100:5.1f}%  mute={bool(ep.GetMute())}")
        except Exception as e:  # noqa: BLE001 - inactive endpoints cannot be activated
            print(f"{name:<55} (not active: {str(e)[:40]})")


if __name__ == "__main__":
    main()
