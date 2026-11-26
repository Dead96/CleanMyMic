"""Capture-device discovery (WASAPI) and format probing.

Devices are always selected by *name substring*, never by index: PortAudio indices change
whenever a Bluetooth/USB device is (re)connected.
"""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass

import numpy as np
import sounddevice as sd

_MMDEVICES_CAPTURE = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture"
_PKEY_ENDPOINT_NAME = "{a45c254e-df1c-4efd-8020-67d146a850e0},2"  # e.g. "Microphone"
_PKEY_ADAPTER_NAME = "{b3f8fa53-0004-438e-9003-51a46e139bfc},6"  # e.g. "Insta360 Wave USB"
_PKEY_DEVICE_FORMAT = "{f19f064d-082c-4e27-bc73-6882a1bb8e4c},0"  # WAVEFORMATEX blob
_DEVICE_STATE_ACTIVE = 0x1


@dataclass(frozen=True)
class RegistryFormat:
    """Last format Windows negotiated for an endpoint (provisional hint, not a guarantee)."""

    channels: int
    sample_rate: int
    active: bool


@dataclass(frozen=True)
class CaptureDevice:
    index: int
    name: str
    max_input_channels: int
    default_sample_rate: float
    registry: RegistryFormat | None


def _parse_waveformatex(blob: bytes) -> tuple[int, int] | None:
    # The registry value is a PROPVARIANT blob: an 8-byte header, then a WAVEFORMATEX
    # (wFormatTag(2) nChannels(2) nSamplesPerSec(4) ...). Accept both layouts defensively.
    for offset in (8, 0):
        if len(blob) < offset + 16:
            continue
        tag, channels, rate = struct.unpack_from("<HHI", blob, offset)
        if tag in (0x0001, 0x0003, 0xFFFE) and 1 <= channels <= 32 and 8000 <= rate <= 384000:
            return channels, rate
    return None


def read_registry_formats() -> dict[str, RegistryFormat]:
    """Map PortAudio-style endpoint name -> last negotiated format (Windows only)."""
    try:
        import winreg
    except ImportError:  # non-Windows
        return {}

    out: dict[str, RegistryFormat] = {}
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _MMDEVICES_CAPTURE)
    except OSError:
        return out
    with root:
        i = 0
        while True:
            try:
                guid = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(root, guid) as ep:
                    state, _ = winreg.QueryValueEx(ep, "DeviceState")
                    with winreg.OpenKey(ep, "Properties") as props:
                        endpoint, _ = winreg.QueryValueEx(props, _PKEY_ENDPOINT_NAME)
                        adapter, _ = winreg.QueryValueEx(props, _PKEY_ADAPTER_NAME)
                        blob, _ = winreg.QueryValueEx(props, _PKEY_DEVICE_FORMAT)
            except OSError:
                continue
            parsed = _parse_waveformatex(bytes(blob))
            if parsed is None:
                continue
            fmt = RegistryFormat(parsed[0], parsed[1], bool(state & _DEVICE_STATE_ACTIVE))
            key = f"{endpoint} ({adapter})"
            # Keep an active entry in preference to stale duplicates.
            if key not in out or (fmt.active and not out[key].active):
                out[key] = fmt
    return out


def list_capture_devices() -> list[CaptureDevice]:
    hostapis = sd.query_hostapis()
    wasapi = next((i for i, h in enumerate(hostapis) if h["name"] == "Windows WASAPI"), None)
    if wasapi is None:
        raise RuntimeError("Windows WASAPI host API not found in PortAudio")
    reg = read_registry_formats()
    devices = []
    for idx, d in enumerate(sd.query_devices()):
        if d["hostapi"] != wasapi or d["max_input_channels"] <= 0:
            continue
        devices.append(
            CaptureDevice(
                index=idx,
                name=d["name"],
                max_input_channels=d["max_input_channels"],
                default_sample_rate=d["default_samplerate"],
                registry=reg.get(d["name"]),
            )
        )
    return devices


def find_capture_device(substring: str) -> CaptureDevice:
    needle = substring.lower()
    matches = [d for d in list_capture_devices() if needle in d.name.lower()]
    if not matches:
        raise LookupError(f"No WASAPI capture device matches {substring!r}")
    if len(matches) > 1:
        names = ", ".join(repr(m.name) for m in matches)
        raise LookupError(f"{substring!r} is ambiguous: {names}")
    return matches[0]


@dataclass(frozen=True)
class PlaybackDevice:
    index: int
    name: str
    max_output_channels: int
    default_sample_rate: float


def find_playback_device(substring: str) -> PlaybackDevice:
    """Find a WASAPI render endpoint by name substring (e.g. "CABLE Input")."""
    hostapis = sd.query_hostapis()
    wasapi = next((i for i, h in enumerate(hostapis) if h["name"] == "Windows WASAPI"), None)
    if wasapi is None:
        raise RuntimeError("Windows WASAPI host API not found in PortAudio")
    needle = substring.lower()
    matches = [
        PlaybackDevice(i, d["name"], d["max_output_channels"], d["default_samplerate"])
        for i, d in enumerate(sd.query_devices())
        if d["hostapi"] == wasapi and d["max_output_channels"] > 0 and needle in d["name"].lower()
    ]
    if not matches:
        raise LookupError(f"No WASAPI playback device matches {substring!r}")
    if len(matches) > 1:
        names = ", ".join(repr(m.name) for m in matches)
        raise LookupError(f"{substring!r} is ambiguous: {names}")
    return matches[0]


@dataclass(frozen=True)
class ProbeResult:
    device: str
    requested_rate: float
    actual_rate: float
    channels: int
    seconds: float
    peak_dbfs: float
    band_db: dict[str, float]  # mean PSD per band relative to the 0-1 kHz+ speech band
    rolloff_hz: float  # frequency below which 99% of the energy lies
    verdict: str


def _db(x: float) -> float:
    return 10.0 * np.log10(max(x, 1e-20))


def analyse_spectrum(audio: np.ndarray, rate: float) -> tuple[dict[str, float], float, str]:
    """Return (band levels in dB re 0-4k, 99% rolloff, narrowband/wideband verdict)."""
    from scipy.signal import welch

    freqs, psd = welch(audio, fs=rate, nperseg=min(2048, len(audio)))
    nyq = rate / 2

    def band_power(lo: float, hi: float) -> float:
        m = (freqs >= lo) & (freqs < hi)
        return float(psd[m].sum()) if m.any() else 0.0

    ref = band_power(100, 4000)
    edges = [(100, 4000), (4000, 8000), (8000, 12000), (12000, 20000)]
    bands = {
        f"{lo // 1000 if lo >= 1000 else lo}-{hi // 1000}k": _db(band_power(lo, min(hi, nyq)) / ref)
        for lo, hi in edges
        if lo < nyq
    }
    cum = np.cumsum(psd)
    rolloff = float(freqs[np.searchsorted(cum, 0.99 * cum[-1])]) if cum[-1] > 0 else 0.0

    upper = bands.get("4-8k")
    if nyq <= 4000:
        verdict = "narrowband stream (<=8 kHz sample rate)"
    elif upper is not None and upper < -40:
        verdict = "stream is wide but content is narrowband (codec likely CVSD/8 kHz, upsampled)"
    elif nyq <= 8000:
        verdict = "wideband speech (16 kHz-class)"
    else:
        verdict = "wideband/fullband content"
    return bands, rolloff, verdict


def probe_device(device: CaptureDevice, seconds: float = 5.0, rate: float | None = None) -> ProbeResult:
    """Open a mic in WASAPI shared mode for `seconds` and measure what really arrives."""
    rate = rate or device.default_sample_rate
    channels = 1
    frames = int(seconds * rate)
    buf = np.empty((frames, channels), dtype=np.float32)
    pos = 0

    def callback(indata, n, _time, status):
        nonlocal pos
        take = min(n, frames - pos)
        if take > 0:
            buf[pos : pos + take] = indata[:take]
            pos += take

    with sd.InputStream(
        device=device.index,
        samplerate=rate,
        channels=channels,
        dtype="float32",
        callback=callback,
        extra_settings=sd.WasapiSettings(auto_convert=False),
    ) as stream:
        actual = stream.samplerate
        t0 = time.monotonic()
        while pos < frames and time.monotonic() - t0 < seconds + 2:
            time.sleep(0.02)

    audio = buf[:pos, 0]
    if len(audio) < 1024:
        raise RuntimeError("Captured almost no audio; is the device in use or muted?")
    peak = _db(float(np.max(np.abs(audio))) ** 2)
    bands, rolloff, verdict = analyse_spectrum(audio.astype(np.float64), actual)
    if peak < -50:
        # Without speech the spectrum is just the noise floor: the bandwidth verdict is meaningless.
        verdict = "inconclusive: no speech captured (the stream rate above is still valid)"
    return ProbeResult(device.name, rate, actual, channels, pos / actual, peak, bands, rolloff, verdict)
