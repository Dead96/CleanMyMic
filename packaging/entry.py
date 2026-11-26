"""PyInstaller entry point of the packaged tray application (CleanMyMic.exe)."""

import sys

from cleanmymic.launcher import main

if __name__ == "__main__":
    sys.exit(main())
