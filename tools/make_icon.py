"""Generate packaging/cleanmymic.ico (16/24/32/48/64/128/256 px, PNG-compressed) from the tray glyph, with numpy + zlib only.

    uv run python tools/make_icon.py
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import numpy as np

GREEN = (46, 160, 67)


def glyph(n: int, rgb: tuple[int, int, int]) -> np.ndarray:
    """RGBA microphone-in-a-disk icon at n x n pixels (same drawing as the tray icon, scaled)."""
    k = n / 32.0
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    xx, yy = (xx + 0.5) / k, (yy + 0.5) / k  # back to the 32 px design space
    cx = cy = 16.0
    r2 = (xx - cx) ** 2 + (yy - cy) ** 2
    disk = r2 <= 15.6**2
    body = (np.abs(xx - cx) <= 3.6) & (yy >= 7.5) & (yy <= 17.5)
    body |= ((xx - cx) ** 2 + (yy - 7.5) ** 2) <= 3.6**2
    holder = (r2 >= 6.8**2) & (r2 <= 8.6**2) & (yy >= 15.5) & (np.abs(xx - cx) <= 8.6)
    stem = (np.abs(xx - cx) <= 1.0) & (yy >= 23.0) & (yy <= 26.0)
    base = (np.abs(xx - cx) <= 4.2) & (yy >= 26.0) & (yy <= 27.3)
    g = (body | holder | stem | base) & disk
    out = np.zeros((n, n, 4), dtype=np.uint8)
    out[disk, 0], out[disk, 1], out[disk, 2], out[disk, 3] = rgb[0], rgb[1], rgb[2], 255
    out[g, 0:3] = 255
    return out


def png(rgba: np.ndarray) -> bytes:
    h, w, _ = rgba.shape
    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def write_ico(path: Path, sizes=(16, 24, 32, 48, 64, 128, 256)) -> None:
    images = [png(glyph(n, GREEN)) for n in sizes]
    head = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, blobs = b"", b""
    for n, data in zip(sizes, images):
        entries += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(data), offset + len(blobs))
        blobs += data
    path.write_bytes(head + entries + blobs)


def main() -> None:
    out = Path(__file__).resolve().parent.parent / "packaging" / "cleanmymic.ico"
    out.parent.mkdir(exist_ok=True)
    write_ico(out)
    print(f"wrote {out} ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
