"""The speaker-recognition model of the voice filter (WeSpeaker CAM++, 27.9 MB ONNX) is not part of the program or the installer:
its licence is not settled, so it is fetched on request (a tray menu item, or `tools/fetch_speaker_model.py`), checked against a
fixed SHA-256 and stored in %APPDATA%\\CleanMyMic\\models. This is the only thing CleanMyMic ever downloads, and only when asked.
"""

from __future__ import annotations

import hashlib
import threading
import urllib.request
from collections.abc import Callable
from pathlib import Path

URL = "https://huggingface.co/Wespeaker/wespeaker-voxceleb-campplus/resolve/main/voxceleb_CAM%2B%2B.onnx"
NAME = "voxceleb_CAM++.onnx"
SHA256 = "b50810498b5bcf5773d086f6993d344476bd0c88b566a41e8d801aaf8461efad"
SIZE_MB = 28
HOST = "huggingface.co"


def model_dir() -> Path:
    from .settings import app_dir

    return app_dir() / "models"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def download_speaker_model(dest_dir: Path | None = None, progress: Callable[[float], None] | None = None,
                           cancel: threading.Event | None = None, url: str | None = None, sha256: str | None = None) -> Path:
    """Download and verify the model; returns its path. Raises OSError (network, disk), ValueError (checksum) or
    InterruptedError (cancelled). A file that is already there and verifies is kept."""
    dest_dir = dest_dir or model_dir()
    url, sha256 = url or URL, sha256 or SHA256
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / NAME
    if out.is_file() and sha256_of(out) == sha256:
        if progress:
            progress(1.0)
        return out
    tmp = out.with_suffix(".part")
    try:
        with urllib.request.urlopen(url, timeout=30) as r, tmp.open("wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while chunk := r.read(1 << 18):
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("cancelled")
                f.write(chunk)
                done += len(chunk)
                if progress and total:
                    progress(min(1.0, done / total))
        digest = sha256_of(tmp)
        if digest != sha256:
            raise ValueError(f"checksum mismatch ({digest[:12]}...): the file is not the expected model")
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)
    return out
