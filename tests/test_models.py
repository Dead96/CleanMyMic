"""Speaker model download: checksum, resume-free atomic write, cancel, and the app's download flow (no network used)."""

from __future__ import annotations

import hashlib
import threading
import time

import pytest

from cleanmymic import models
from cleanmymic.models import download_speaker_model

PAYLOAD = b"fake onnx model " * 4096


def serve(tmp_path, data: bytes = PAYLOAD):
    src = tmp_path / "src.bin"
    src.write_bytes(data)
    return src.as_uri(), hashlib.sha256(PAYLOAD).hexdigest()


def test_download_verifies_and_stores(tmp_path):
    url, digest = serve(tmp_path)
    seen = []
    out = download_speaker_model(tmp_path / "models", progress=seen.append, url=url, sha256=digest)
    assert out.read_bytes() == PAYLOAD and out.name == models.NAME
    assert not list((tmp_path / "models").glob("*.part")) and seen[-1] == 1.0


def test_a_file_that_is_already_there_is_kept(tmp_path):
    url, digest = serve(tmp_path)
    download_speaker_model(tmp_path / "models", url=url, sha256=digest)
    (tmp_path / "src.bin").unlink()  # a second call must not need the source
    out = download_speaker_model(tmp_path / "models", url=url, sha256=digest)
    assert out.is_file()


def test_wrong_checksum_is_rejected_and_nothing_is_left_behind(tmp_path):
    url, _ = serve(tmp_path, b"something else")
    with pytest.raises(ValueError, match="checksum"):
        download_speaker_model(tmp_path / "models", url=url, sha256=hashlib.sha256(PAYLOAD).hexdigest())
    assert list((tmp_path / "models").iterdir()) == []


def test_cancel_stops_the_download(tmp_path):
    url, digest = serve(tmp_path)
    stop = threading.Event()
    stop.set()
    with pytest.raises(InterruptedError):
        download_speaker_model(tmp_path / "models", cancel=stop, url=url, sha256=digest)
    assert list((tmp_path / "models").iterdir()) == []


def test_the_app_download_flow_reports_progress_and_the_result(tmp_path, monkeypatch):
    from cleanmymic.app import FilterApp
    from cleanmymic.settings import Settings
    from test_app import FakeCore

    url, digest = serve(tmp_path)
    monkeypatch.setattr(models, "URL", url)
    monkeypatch.setattr(models, "SHA256", digest)
    monkeypatch.setattr(models, "model_dir", lambda: tmp_path / "models")
    app = FilterApp(Settings(), core=FakeCore(), save=False)
    assert app.start_model_download() is True
    assert app.start_model_download() is False or app.model_progress is None
    for _ in range(100):
        if app.model_progress is None and app.model_message:
            break
        time.sleep(0.05)
    assert "Voice model downloaded" in app.model_message
    assert (tmp_path / "models" / models.NAME).is_file()
