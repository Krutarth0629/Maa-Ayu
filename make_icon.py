"""Generate a crisp multi-resolution Windows .ico file (medical teal rounded square + white cross)."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _render_png(size: int) -> bytes:
    """Render an RGBA PNG of a rounded teal medical cross icon at the given pixel size."""
    rows = bytearray()
    radius = size * 0.22
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    arm_half_w = size * 0.13
    arm_half_len = size * 0.30

    for y in range(size):
        rows.append(0)  # PNG filter type 0
        for x in range(size):
            # Rounded square signed distance
            dx = max(abs(x - cx) - (size / 2.0 - radius), 0.0)
            dy = max(abs(y - cy) - (size / 2.0 - radius), 0.0)
            dist = (dx * dx + dy * dy) ** 0.5 - radius

            if dist > 0.7:
                rows.extend((0, 0, 0, 0))
                continue

            alpha = 255 if dist <= -0.5 else int(max(0.0, min(1.0, (0.7 - dist) / 1.2)) * 255)

            # White medical cross inside
            in_vert = abs(x - cx) <= arm_half_w and abs(y - cy) <= arm_half_len
            in_horiz = abs(y - cy) <= arm_half_w and abs(x - cx) <= arm_half_len
            if in_vert or in_horiz:
                rows.extend((255, 255, 255, alpha))
            else:
                # Subtle top-to-bottom teal gradient (#0D9488 -> #0F766E)
                t = y / max(1, size - 1)
                r = int(13 * (1 - t) + 15 * t)
                g = int(148 * (1 - t) + 118 * t)
                b = int(136 * (1 - t) + 110 * t)
                rows.extend((r, g, b, alpha))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=9)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def build_ico(sizes: tuple[int, ...] = (32, 64, 128, 256)) -> bytes:
    """Build a valid Windows ICO container embedding PNG images."""
    images = [(s, _render_png(s)) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = bytearray()
    payload = bytearray()
    for size, png in images:
        w = 0 if size >= 256 else size
        h = 0 if size >= 256 else size
        entries.extend(struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(png), offset))
        payload.extend(png)
        offset += len(png)
    return header + bytes(entries) + bytes(payload)


def main() -> None:
    root = Path(__file__).resolve().parent
    ico_bytes = build_ico()
    (root / "hospital.ico").write_bytes(ico_bytes)
    (root / "static" / "hospital.ico").write_bytes(ico_bytes)
    print(f"Generated hospital.ico ({len(ico_bytes)} bytes)")


if __name__ == "__main__":
    main()
