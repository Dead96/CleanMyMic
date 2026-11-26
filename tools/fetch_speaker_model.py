"""Download the speaker model the voice filter needs (WeSpeaker CAM++, 27.9 MB) with a checksum check.

    uv run python tools/fetch_speaker_model.py            # to %APPDATA%\\CleanMyMic\\models
    uv run python tools/fetch_speaker_model.py --dest data/models/wespeaker_campplus

The tray application can do the same from its menu. The weights are not part of the repository or the installer: their licence is
not settled (the Hugging Face card says Apache-2.0, the WeSpeaker docs say weights follow the licence of the training data,
VoxCeleb). Fetching them for your own use is fine; do not redistribute.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from cleanmymic.models import NAME, download_speaker_model


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", type=Path, help="folder (default: %%APPDATA%%\\CleanMyMic\\models)")
    a = ap.parse_args()
    last = [-1]

    def show(f: float) -> None:
        if int(f * 10) != last[0]:
            last[0] = int(f * 10)
            print(f"  {100 * f:3.0f}%", flush=True)

    try:
        out = download_speaker_model(a.dest, progress=show)
    except (OSError, ValueError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    print(f"done: {out} ({out.stat().st_size / 1e6:.1f} MB, {NAME}, sha256 verified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
