"""Speaker embeddings for Phase 2 (who is talking?): Kaldi-style fbank front-end + an ONNX embedding model.

The model is WeSpeaker's CAM++ (`voxceleb_CAM++.onnx`: input `feats` [B, T, 80], output `embs` [B, 512]). Its features are
Kaldi fbank (80 mel bins, 25 ms frames every 10 ms, hamming window, pre-emphasis 0.97, DC removal, 20 Hz - Nyquist, no dither,
waveform scaled by 32768) followed by per-utterance mean normalisation, as in `wespeaker/bin/infer_onnx.py` (which uses
torchaudio; this is a plain numpy re-implementation, validated by checking that the embeddings still separate speakers:
see `tools/spk_eval.py`).

Needs the optional dependencies: `uv sync --extra phase2` (onnxruntime). The weights are not part of the repository.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

SAMPLE_RATE = 16_000
N_MELS = 80
FRAME = 400  # 25 ms
SHIFT = 160  # 10 ms
N_FFT = 512
PREEMPH = 0.97
EPS = 1.1920929e-07  # float32 epsilon, Kaldi's floor before the log


def _mel(f: np.ndarray | float) -> np.ndarray | float:
    return 1127.0 * np.log1p(np.asarray(f) / 700.0)


def mel_banks(n_mels: int = N_MELS, n_fft: int = N_FFT, rate: int = SAMPLE_RATE, low: float = 20.0) -> np.ndarray:
    """Kaldi triangular mel filter bank, shape [n_mels, n_fft // 2] (the Nyquist bin is not used)."""
    bins = n_fft // 2
    high = rate / 2.0
    mel_low, mel_high = _mel(low), _mel(high)
    delta = (mel_high - mel_low) / (n_mels + 1)
    freqs = _mel(np.arange(bins) * (rate / n_fft))
    banks = np.zeros((n_mels, bins))
    for b in range(n_mels):
        left = mel_low + b * delta
        center = left + delta
        right = center + delta
        up = (freqs - left) / (center - left)
        down = (right - freqs) / (right - center)
        banks[b] = np.where((freqs > left) & (freqs < right), np.minimum(up, down), 0.0)
    return banks


_BANKS = mel_banks()
_WINDOW = 0.54 - 0.46 * np.cos(2 * np.pi * np.arange(FRAME) / (FRAME - 1))


def fbank(wave: np.ndarray) -> np.ndarray:
    """Log mel filter-bank features [frames, 80] of a mono 16 kHz waveform in [-1, 1] (no mean normalisation)."""
    x = np.asarray(wave, dtype=np.float64) * 32768.0
    if len(x) < FRAME:
        return np.zeros((0, N_MELS), dtype=np.float32)
    n_frames = 1 + (len(x) - FRAME) // SHIFT
    idx = np.arange(FRAME)[None, :] + SHIFT * np.arange(n_frames)[:, None]
    fr = x[idx]
    fr = fr - fr.mean(axis=1, keepdims=True)
    pre = np.empty_like(fr)
    pre[:, 1:] = fr[:, 1:] - PREEMPH * fr[:, :-1]
    pre[:, 0] = fr[:, 0] * (1.0 - PREEMPH)
    spec = np.abs(np.fft.rfft(pre * _WINDOW, n=N_FFT, axis=1)) ** 2
    mel = spec[:, : N_FFT // 2] @ _BANKS.T
    return np.log(np.maximum(mel, EPS)).astype(np.float32)


class SpeakerEmbedder:
    """Embeds mono 16 kHz audio into a unit-length speaker vector with the ONNX model."""

    def __init__(self, model_path: str | Path, threads: int = 1) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(model_path), opts, providers=["CPUExecutionProvider"])

    def embed(self, wave: np.ndarray) -> np.ndarray:
        feats = fbank(wave)
        if len(feats) < 10:
            raise ValueError("need at least about 0.1 s of audio")
        feats = feats - feats.mean(axis=0, keepdims=True)
        emb = self.session.run(["embs"], {"feats": feats[None]})[0][0]
        return emb / max(float(np.linalg.norm(emb)), 1e-9)


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / max(float(np.linalg.norm(a) * np.linalg.norm(b)), 1e-9))
