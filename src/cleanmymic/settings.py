"""User settings, stored as JSON in %APPDATA%\\CleanMyMic\\settings.json (nothing else is persisted)."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path

ACTIVE_MODES = ("dfn3", "rnnoise")


def app_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    d = Path(base) / "CleanMyMic"
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class Settings:
    input: str = ""  # capture endpoint name substring; "" = pick automatically
    output: str = "CABLE Input"  # render endpoint (the virtual cable)
    mode: str = "dfn3"  # what "on" means: dfn3 | rnnoise
    enabled: bool = True  # False = bypass (same latency, no processing)
    hotkey: str = "ctrl+alt+m"  # global toggle; "" disables
    target_ms: float = 20.0  # ring trough target (latency vs robustness)
    # Hear the processed voice yourself: "" = off, "default" = Windows' default playback device, or a device name
    # substring. Must be a 48 kHz headphone/speaker endpoint (never the virtual cable). Use headphones, not speakers.
    monitor: str = ""
    # Output stream to the virtual cable. The device buffer is about 2.2 periods, and what the render thread keeps queued is
    # min(queue x period, buffer). 128 x 3 only queued 5.8 ms (the buffer is 280 frames) and ran dry about once a minute
    # (Windows' audio engine wakes up late); 384 x 2 queues 16 ms for about +10 ms of latency.
    render_period_frames: int = 384
    render_queue_periods: int = 2
    # Advanced: DeepFilterNet3's attenuation limit in dB (how far the noise may be pushed down). 100 = hard gating (exact
    # silence in pauses); lower values leave more of the noise / other voices but modulate the signal less. 60 was picked in
    # call tests with two people talking (see docs/results.md).
    atten_db: float = 60.0
    # Free the microphone while no app is using CABLE Output (the engine stops, a Bluetooth headset can go back to its
    # high-quality profile); it starts again, within about a second, as soon as an app opens CABLE Output as its microphone.
    # False = the microphone is always open while the program runs.
    release_mic_when_idle: bool = True
    # Interface language: "" = the Windows display language (English if not supported), else en / it / de / fr / es.
    language: str = ""
    # Speaker gate (Phase 2): lower the audio when the voice talking is not the enrolled user's. Needs the optional
    # onnxruntime dependency, the speaker model file and a voiceprint recorded from the tray menu (see cleanmymic.gate).
    gate: bool = False
    speaker_model: str = ""  # path of voxceleb_CAM++.onnx; "" = look in %APPDATA%\CleanMyMic\models, then the repo's data/

    def __post_init__(self) -> None:
        if self.mode not in ACTIVE_MODES:
            self.mode = "dfn3"

    @staticmethod
    def path() -> Path:
        return app_dir() / "settings.json"

    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        p = path or cls.path()
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in raw.items() if k in known})

    def save(self, path: Path | None = None) -> None:
        p = path or self.path()
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        tmp.replace(p)
