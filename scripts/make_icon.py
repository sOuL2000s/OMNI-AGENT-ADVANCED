# scripts/make_icon.py
"""Generate assets/omni.ico — a multi-resolution Windows icon in the
style of the web UI's brand mark (rounded indigo square + white ring).

Run:  python scripts/make_icon.py
Output: assets/omni.ico  (16, 24, 32, 48, 64, 128, 256 px)

Stdlib only; no Pillow required. Each size is rendered supersampled
(4x) and box-downsampled for anti-aliasing.
"""
import struct
import zlib
from math import hypot
from pathlib import Path

# The mark is the same one the web UI draws next to "Omni": a ring with a small
# gap on the right and a dot in the middle, on a near-black tile.
BG_TOP  = (22, 27, 32)
BG_BOT  = (10, 13, 16)
INK     = (60, 214, 191)    # --accent (dark theme) #3cd6bf
GAP     = (73.2, 102.0)     # degrees clockwise from 12 o'clock where the ring is open

SIZES = (16, 24, 32, 48, 64, 128, 256)
SS = 4                      # supersample factor


def _rounded_rect_mask(x, y, w, h, r):
    """True inside a rounded rectangle of size (w, h) with radius r."""
    cx = min(max(x, r), w - r)
    cy = min(max(y, r), h - r)
    return hypot(x - cx, y - cy) <= r


def _in_mark(x, y, W, outer):
    """True where the ring or the centre dot is drawn (x, y in supersampled pixels)."""
    from math import atan2, degrees
    dx, dy = x - W / 2, y - W / 2
    d = hypot(dx, dy)
    hole = outer * 0.5
    if d <= outer * 0.27:
        return True                                        # centre dot
    if hole <= d <= outer:
        ang = degrees(atan2(dx, -dy)) % 360
        return not (GAP[0] <= ang <= GAP[1])               # ring minus its gap
    return False


def render(size, rounded=True, scale=None, ss=None):
    """Return size*size*4 bytes (BGRA). `scale` = outer ring radius as a fraction of the canvas."""
    ss = ss or (SS if size <= 256 else 2)
    W = H = size * ss
    outer = W * (scale or (0.36 if rounded else 0.28))
    # tiny sizes: thicken the ring a little so it survives downsampling
    if size <= 24:
        outer *= 1.06
    r = W * 0.22
    buf = bytearray(W * H * 4)
    for py in range(H):
        t = py / (H - 1)
        bg = tuple(round(BG_TOP[k] * (1 - t) + BG_BOT[k] * t) for k in range(3))
        for px in range(W):
            i = (py * W + px) * 4
            if rounded and not _rounded_rect_mask(px + 0.5, py + 0.5, W, H, r):
                continue                                   # stays transparent (zeros)
            cr, cg, cb = INK if _in_mark(px + 0.5, py + 0.5, W, outer) else bg
            buf[i:i + 4] = bytes((cb, cg, cr, 255))
    n = ss * ss
    out = bytearray(size * size * 4)
    for y in range(size):
        for x in range(size):
            a = r_ = g_ = b_ = 0
            for dy in range(ss):
                row = ((y * ss + dy) * W + x * ss) * 4
                for dx in range(ss):
                    j = row + dx * 4
                    b_ += buf[j]; g_ += buf[j + 1]; r_ += buf[j + 2]; a += buf[j + 3]
            o = (y * size + x) * 4
            if a:
                # un-premultiply colour from covered samples only
                cov = a // 255
                out[o] = b_ // cov; out[o + 1] = g_ // cov; out[o + 2] = r_ // cov
            out[o + 3] = a // n
    return out


def png_bytes(size, bgra):
    raw = b"".join(b"\x00" + b"".join(bytes((bgra[(y * size + x) * 4 + 2], bgra[(y * size + x) * 4 + 1],
                                              bgra[(y * size + x) * 4], bgra[(y * size + x) * 4 + 3]))
                                     for x in range(size)) for y in range(size))

    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _dib(size, bgra):
    """A BMP-style DIB (BITMAPINFOHEADER + XOR mask + AND mask).

    For a 32bpp icon the DIB height is declared as **size * 2**: Windows
    expects `size` rows of XOR (colour) pixels followed by `size` rows of
    AND (transparency) mask. Declaring only `size` makes most decoders
    treat the file as truncated and show a blank square.
    """
    header = struct.pack(
        "<IiiHHIIiiII",
        40,                 # biSize
        size, size * 2,     # biWidth, biHeight = XOR rows + AND rows
        1, 32,              # biPlanes, biBitCount
        0, 0,               # biCompression, biSizeImage
        0, 0, 0, 0,         # dpi, colors used/important
    )
    # The DIB stores rows bottom-up, BGRA.
    rows = b"".join(
        bgra[(size - 1 - y) * size * 4:(size - y) * size * 4] for y in range(size)
    )
    # AND mask: 1 bit/pixel, padded to 32 bits per row. All 0 = opaque.
    stride = ((size + 31) // 32) * 4
    and_mask = b"\x00" * (stride * size)
    return header + rows + and_mask


def main():
    root = Path(__file__).resolve().parent.parent
    out_dir = root / "assets"
    out_dir.mkdir(exist_ok=True)
    ico = bytearray()
    blobs = []
    for s in SIZES:
        blobs.append((s, _dib(s, render(s))))
    # ICONDIR
    ico += struct.pack("<HHH", 0, 1, len(blobs))
    offset = 6 + 16 * len(blobs)
    for s, data in blobs:
        w = 0 if s == 256 else s          # 0 means 256 in ICONDIRENTRY
        h = 0 if s == 256 else s
        ico += struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    for _, data in blobs:
        ico += data
    web = root / "agent" / "web"
    for px in (192, 512):                                  # PWA / home-screen icons: full-bleed, ring in the safe zone
        (web / f"icon-{px}.png").write_bytes(png_bytes(px, render(px, rounded=False, scale=0.27)))
    (web / "favicon-32.png").write_bytes(png_bytes(32, render(32)))
    dest = out_dir / "omni.ico"
    dest.write_bytes(ico)
    print(f"wrote {dest} ({len(ico)} bytes, {len(blobs)} sizes: {', '.join(str(s) for s in SIZES)})")


if __name__ == "__main__":
    main()