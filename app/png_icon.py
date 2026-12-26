"""Stdlib PNG icon generation (no PIL on the user's machine).

Decodes 8-bit non-interlaced PNG (gray/RGB/palette/RGBA/gray+alpha),
center-crops square, bilinear-resizes, encodes RGB (no alpha: iOS
icons must be opaque). Used to turn a game's ICON0.PNG (320x176)
into AppIcon sizes inside the packaged IPA, and the engine icon
into shell fallback sizes.
"""
from __future__ import annotations

import struct
import zlib

ICON_SIZES = (120, 180, 152, 167, 1024)


# Caps: ICON0.PNG is 320x176 and the engine icon 1024x1024; anything
# vastly larger is a corrupt/hostile file, not an icon.  Without
# these a crafted PNG (huge IHDR, zip-bomb IDAT) allocates gigabytes
# in the builder before any caller can react.
MAX_PNG_BYTES = 32 * 1024 * 1024
MAX_DIMENSION = 8192
MAX_PIXELS = 16 * 1024 * 1024


def _chunks(data: bytes):
    if len(data) > MAX_PNG_BYTES:
        raise ValueError("PNG too large")
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos = 8
    seen_iend = False
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        end = pos + 8 + length
        if length > MAX_PNG_BYTES or end + 4 > len(data):
            raise ValueError("truncated PNG chunk")
        if not kind.isalpha():
            raise ValueError("bad PNG chunk type")
        payload = data[pos + 8:end]
        crc = struct.unpack(">I", data[end:end + 4])[0]
        if zlib.crc32(kind + payload) & 0xFFFFFFFF != crc:
            raise ValueError(f"PNG CRC mismatch in {kind!r} chunk")
        yield kind, payload
        pos = end + 4
        if kind == b"IEND":
            seen_iend = True
            break
    if not seen_iend:
        raise ValueError("PNG missing IEND")


def decode_png(data: bytes) -> tuple[int, int, bytes]:
    """Return (width, height, RGB bytes)."""
    width = height = bit_depth = color_type = interlace = None
    palette = b""
    transparency = b""
    idat = b""
    seen_ihdr = False
    for kind, payload in _chunks(data):
        if kind == b"IHDR":
            if seen_ihdr or len(payload) != 13:
                raise ValueError("bad/duplicate PNG IHDR")
            seen_ihdr = True
            (width, height, bit_depth, color_type, _comp, _filt,
             interlace) = struct.unpack(">IIBBBBB", payload[:13])
        elif kind == b"PLTE":
            palette = payload
        elif kind == b"tRNS":
            transparency = payload
        elif kind == b"IDAT":
            idat += payload
            if len(idat) > MAX_PNG_BYTES:
                raise ValueError("PNG IDAT too large")
    if not seen_ihdr or width is None:
        raise ValueError("PNG missing IHDR")
    if not (1 <= width <= MAX_DIMENSION
            and 1 <= height <= MAX_DIMENSION
            and width * height <= MAX_PIXELS):
        raise ValueError(f"PNG dimensions out of range: {width}x{height}")
    if bit_depth != 8 or interlace != 0:
        raise ValueError(
            f"unsupported PNG (bit_depth={bit_depth} interlace={interlace})")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
    if channels is None:
        raise ValueError(f"unsupported PNG color type {color_type}")
    if color_type == 3 and (not palette or len(palette) % 3):
        raise ValueError("palette PNG without a valid PLTE chunk")
    stride = width * channels
    expected = height * (stride + 1)
    try:
        inflater = zlib.decompressobj()
        raw = inflater.decompress(idat, expected + 1)
    except zlib.error as exc:
        raise ValueError(f"corrupt PNG image data: {exc}") from exc
    if len(raw) != expected or inflater.unconsumed_tail:
        raise ValueError("PNG image data size mismatch")
    out = bytearray(width * height * 3)
    prev = bytearray(stride)
    pos = 0
    for y in range(height):
        filt = raw[pos]
        pos += 1
        line = bytearray(raw[pos:pos + stride])
        pos += stride
        for i in range(stride):
            a = line[i - channels] if i >= channels else 0
            b = prev[i]
            c = prev[i - channels] if i >= channels else 0
            if filt == 1:
                line[i] = (line[i] + a) & 0xFF
            elif filt == 2:
                line[i] = (line[i] + b) & 0xFF
            elif filt == 3:
                line[i] = (line[i] + (a + b) // 2) & 0xFF
            elif filt == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
            elif filt != 0:
                raise ValueError(f"bad PNG filter {filt}")
        prev = line
        for x in range(width):
            src = x * channels
            dst = (y * width + x) * 3
            if color_type == 2:
                out[dst:dst + 3] = line[src:src + 3]
            elif color_type == 6:
                alpha = line[src + 3]
                for k in range(3):  # composite over black
                    out[dst + k] = line[src + k] * alpha // 255
            elif color_type == 3:
                index = line[src]
                idx = index * 3
                if idx + 3 > len(palette):
                    raise ValueError("PNG palette index out of range")
                alpha = (transparency[index]
                         if index < len(transparency) else 255)
                for k in range(3):
                    out[dst + k] = palette[idx + k] * alpha // 255
            elif color_type == 4:  # gray + alpha, composite over black
                value = line[src] * line[src + 1] // 255
                out[dst] = out[dst + 1] = out[dst + 2] = value
            else:  # gray
                out[dst] = out[dst + 1] = out[dst + 2] = line[src]
    return width, height, bytes(out)


def encode_png_rgb(width: int, height: int, rgb: bytes) -> bytes:
    if not (1 <= width <= MAX_DIMENSION
            and 1 <= height <= MAX_DIMENSION) \
            or len(rgb) != width * height * 3:
        raise ValueError("encode_png_rgb: bad dimensions or buffer")
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (struct.pack(">I", len(payload)) + kind + payload
                + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF))

    raw = b"".join(b"\x00" + rgb[y * width * 3:(y + 1) * width * 3]
                   for y in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height,
                                         8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def icon_png(source_png: bytes, size: int) -> bytes:
    """Square opaque icon of `size` px from any source PNG."""
    if not isinstance(size, int) or isinstance(size, bool) \
            or not 1 <= size <= 4096:
        raise ValueError(f"icon size out of range: {size!r}")
    width, height, rgb = decode_png(source_png)
    side = min(width, height)
    x0 = (width - side) // 2
    y0 = (height - side) // 2
    out = bytearray(size * size * 3)
    for dy in range(size):
        sy = y0 + (dy + 0.5) * side / size - 0.5
        sy = min(max(sy, y0), y0 + side - 1)
        y_lo = int(sy)
        y_hi = min(y_lo + 1, y0 + side - 1)
        fy = sy - y_lo
        for dx in range(size):
            sx = x0 + (dx + 0.5) * side / size - 0.5
            sx = min(max(sx, x0), x0 + side - 1)
            x_lo = int(sx)
            x_hi = min(x_lo + 1, x0 + side - 1)
            fx = sx - x_lo
            dst = (dy * size + dx) * 3
            for k in range(3):
                def px(xx, yy):
                    return rgb[(yy * width + xx) * 3 + k]
                top = px(x_lo, y_lo) * (1 - fx) + px(x_hi, y_lo) * fx
                bot = px(x_lo, y_hi) * (1 - fx) + px(x_hi, y_hi) * fx
                out[dst + k] = int(top * (1 - fy) + bot * fy + 0.5)
    return encode_png_rgb(size, size, bytes(out))


def icon_set(source_png: bytes) -> dict[str, bytes]:
    """{entry filename: png bytes} for all required iOS sizes."""
    return {f"AppIcon{size}.png": icon_png(source_png, size)
            for size in ICON_SIZES}
