"""Build the Windows installer: PyInstaller one-folder app, then Inno Setup.

    uv run python tools/build_installer.py                 # app + installer
    uv run python tools/build_installer.py --app-only      # only build/dist/CleanMyMic (no Inno Setup needed)

Prerequisites: the native core built with `maturin develop --release` (or a wheel installed), PyInstaller (dev group, installed by default) and
onnxruntime (`--extra phase2`) and, for the installer, Inno Setup 6 (https://jrsoftware.org/isinfo.php). The
installer is per-user, unsigned and contains no VB-Cable and no speaker-model weights.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def find_iscc(explicit: str | None) -> Path | None:
    cands = [Path(explicit)] if explicit else []
    which = shutil.which("ISCC")
    if which:
        cands.append(Path(which))
    for var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if base:
            cands.append(Path(base) / "Inno Setup 6" / "ISCC.exe")
            cands.append(Path(base) / "Programs" / "Inno Setup 6" / "ISCC.exe")
    return next((c for c in cands if c.is_file()), None)


def run(cmd: list[str], **kw) -> None:
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=ROOT, **kw)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app-only", action="store_true", help="stop after the PyInstaller build")
    ap.add_argument("--iscc", help="path of ISCC.exe if it is not in a standard place")
    a = ap.parse_args()

    try:
        import cleanmymic_core  # noqa: F401
    except ImportError:
        print("the native core is not built: run  uv run maturin develop --uv -m crates/cleanmymic_core/Cargo.toml --release",
              file=sys.stderr)
        return 1
    sys.path.insert(0, str(ROOT / "src"))
    from cleanmymic import __version__

    dist = ROOT / "build" / "dist" / "CleanMyMic"
    run([sys.executable, "-m", "PyInstaller", "packaging/cleanmymic.spec", "--noconfirm", "--distpath", "build/dist",
         "--workpath", "build/work"])
    exe = dist / "CleanMyMic.exe"
    size_mb = sum(f.stat().st_size for f in dist.rglob("*") if f.is_file()) / 1e6
    print(f"app: {exe} ({size_mb:.0f} MB in {dist})")
    if a.app_only:
        return 0

    iscc = find_iscc(a.iscc)
    if iscc is None:
        print("Inno Setup 6 (ISCC.exe) not found. Install it (https://jrsoftware.org/isdl.php, or "
              "`winget install JRSoftware.InnoSetup`) and run this again, or pass --iscc.", file=sys.stderr)
        return 2
    run([str(iscc), str(ROOT / "packaging" / "installer.iss")], env={**os.environ, "CLEANMYMIC_VERSION": __version__})
    setup = ROOT / "build" / "installer" / f"CleanMyMic-Setup-{__version__}.exe"
    digest = hashlib.sha256(setup.read_bytes()).hexdigest()
    print(f"installer: {setup} ({setup.stat().st_size / 1e6:.0f} MB)\nsha256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
