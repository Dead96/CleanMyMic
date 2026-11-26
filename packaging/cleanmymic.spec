# -*- mode: python ; coding: utf-8 -*-
# Build:  uv run pyinstaller packaging/cleanmymic.spec --noconfirm --distpath build/dist --workpath build/work
# One-folder, windowed (no console) build of the tray application. The audio path is the native module
# `cleanmymic_core` (build it first with maturin); scipy, PortAudio and libsamplerate belong to the Python reference
# engine and the diagnostic tools, so they are excluded to keep the package small. onnxruntime is included for the voice
# filter; its model file is NOT (it is downloaded on request, see cleanmymic.models).
from pathlib import Path

root = Path(SPECPATH).parent

a = Analysis(
    [str(root / "packaging" / "entry.py")],
    pathex=[str(root / "src")],
    binaries=[],
    datas=[(str(root / "LICENSE"), "."), (str(root / "THIRD_PARTY_NOTICES.md"), ".")],
    hiddenimports=["cleanmymic_core", "onnxruntime"],  # onnxruntime: the optional voice filter (imported lazily)
    excludes=["scipy", "sounddevice", "samplerate", "pytest", "tkinter", "matplotlib", "pandas", "comtypes", "pycaw",
              "psutil", "IPython", "setuptools", "pip"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="CleanMyMic",
    icon=str(root / "packaging" / "cleanmymic.ico"),
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="CleanMyMic")
