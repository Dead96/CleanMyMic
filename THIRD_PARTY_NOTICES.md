# Third-party notices

CleanMyMic itself is MIT-licensed (see `LICENSE`). It links the following third-party components. Licenses below were read
from each crate's `Cargo.toml` (and, for model weights, from the crate's own NOTICE). Re-check before every release.

## Native core (`crates/cleanmymic_core`)

| Component | Version | License | Used for | Notes |
|---|---|---|---|---|
| `dfn3_rs` | 0.1.2 | MIT OR Apache-2.0 | DeepFilterNet3 inference (embedded weights) | Independent Rust implementation by TanixLu (young crate, pinned). Model parameters are derived from DeepFilterNet (Hendrik Schröter and contributors, upstream rev `7b14b89…`, `models/DeepFilterNet3_onnx.tar.gz`), which is MIT OR Apache-2.0; weights are repacked (FP32 encoder, FP16 decoder). Its NOTICE states it is not an official DeepFilterNet release. |
| `nnnoiseless` | 0.5.2 | BSD-3-Clause | RNNoise noise suppression | Rust port of Xiph's RNNoise (BSD-3-Clause), weights included. |
| `rubato` | 5.1.0 | MIT OR Apache-2.0 | Sample-rate conversion with drift correction | |
| `audioadapter-buffers` | 5.2.0 | MIT OR Apache-2.0 | Buffers for `rubato` | |
| `realfft` | 3.5.1 | MIT | FFT (via `dfn3_rs`, `rubato`) | |
| `windows` | 0.62.2 | MIT OR Apache-2.0 | WASAPI / MMCSS bindings (Microsoft) | |
| `pyo3` | 0.30.1 | MIT OR Apache-2.0 | Python bindings | |

## Python

`numpy`, `scipy`, `sounddevice` (PortAudio), `samplerate` (libsamplerate, BSD-2-Clause wrapper MIT), `comtypes` and `pycaw`
(MIT, diagnostics/spike tools only). Versions are pinned in `uv.lock`; licenses to be re-verified for the release.

## Voice filter (optional)

* `onnxruntime` (MIT, Microsoft): runs the speaker model on the CPU. Included in the packaged application.
* WeSpeaker CAM++ speaker-embedding model (`voxceleb_CAM++.onnx`, Wespeaker project, code Apache-2.0; weights trained on VoxCeleb,
  licence of the weights not settled): **not bundled and not redistributed**. The application downloads it, only when the user
  asks for it from the tray menu, from huggingface.co with a fixed SHA-256 check.

## Not bundled


* **VB-Audio Virtual Cable**: donationware, free for personal use; commercial/company use requires a license from VB-Audio.
  It is not redistributed with this project; users install it themselves from <https://vb-audio.com/Cable/>.
* Test speech for the evaluation tools is generated locally with the Windows speech synthesizer and is not committed.
