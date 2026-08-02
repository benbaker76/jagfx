"""ROM container, palette handling and JagView bookmark files."""

import os
import struct

from . import formats


class Rom:
    """A flat ROM image plus the address base it is mapped at.

    `base` is the CPU address the first byte of the file appears at.  Cartridge
    images normally live at $800000; images that are DRAM snapshots live at 0.
    All command line offsets are *file* offsets unless they are written with
    the `@` prefix, in which case they are CPU addresses and get rebased.
    """

    def __init__(self, path, base=0):
        with open(path, "rb") as fh:
            self.data = fh.read()
        self.path = path
        self.name = os.path.basename(path)
        self.base = base

    def __len__(self):
        return len(self.data)

    def __getitem__(self, item):
        return self.data[item]

    def to_file_offset(self, addr):
        return addr - self.base

    def to_address(self, off):
        return off + self.base

    def slice(self, off, length):
        """Bytes at `off`, zero padded if the request runs off the end."""
        if off < 0:
            pad = -off
            off = 0
            length -= pad
            if length <= 0:
                return b"\0" * (length + pad)
            return b"\0" * pad + self.slice(off, length)
        chunk = self.data[off:off + length]
        if len(chunk) < length:
            chunk += b"\0" * (length - len(chunk))
        return chunk

    def u32(self, off):
        return struct.unpack_from(">I", self.data, off)[0]

    def u16(self, off):
        return struct.unpack_from(">H", self.data, off)[0]


# --------------------------------------------------------------------------
# palettes
# --------------------------------------------------------------------------

def read_clut(rom, off, count=256, fmt="cry16"):
    """Read `count` 16-bit CLUT entries from the ROM into (r, g, b) tuples.

    Jaguar CLUT entries are 16-bit CRY or RGB values, exactly like 16bpp
    pixels, so the same decoders are reused.
    """
    pf = formats.get(fmt)
    if pf.bpp != 16:
        raise ValueError("CLUT entries must be a 16-bit format, not %s" % fmt)
    raw = rom.slice(off, count * 2) if isinstance(rom, Rom) else bytes(rom[:count * 2])
    rgb = pf.decode(raw, count)
    return [tuple(rgb[i * 3:i * 3 + 3]) for i in range(count)]


def load_clut_file(path, fmt="cry16", count=256):
    """Load a palette from a raw 16-bit dump, a JASC .pal or a GIMP .gpl."""
    with open(path, "rb") as fh:
        blob = fh.read()
    head = blob[:64].lstrip()
    if head.startswith(b"JASC-PAL") or head.startswith(b"GIMP Palette"):
        entries = []
        for line in blob.decode("latin-1").splitlines():
            parts = line.split("#")[0].split()
            if len(parts) >= 3 and all(p.isdigit() for p in parts[:3]):
                entries.append(tuple(int(p) & 255 for p in parts[:3]))
        # JASC files start with a version line and a count, both parse as
        # fewer than three numbers, so nothing extra needs skipping.
        return entries[:count]
    pf = formats.get(fmt)
    n = min(count, len(blob) // 2)
    rgb = pf.decode(blob, n)
    return [tuple(rgb[i * 3:i * 3 + 3]) for i in range(n)]


def write_clut_file(clut, path, name=None, transparent=None, swatch=16):
    """Write a palette out, picking the format from the file extension.

    ``.txt``  Paint.NET palette - one AARRGGBB line per entry
    ``.pal``  JASC-PAL, as used by Paint Shop Pro and many tile editors
    ``.gpl``  GIMP palette
    ``.png``  a swatch grid, for eyeballing

    `transparent` names an index whose alpha is written as 00 rather than FF;
    only the Paint.NET format can carry it.
    """
    ext = os.path.splitext(path)[1].lower()
    if ext == ".png":
        return write_clut_png(clut, path, swatch)

    if ext == ".txt":
        lines = ["; Paint.NET Palette"]
        if name:
            lines.append("; %s" % name)
        for i, c in enumerate(clut):
            alpha = 0x00 if transparent is not None and i == transparent else 0xFF
            lines.append("%02X%02X%02X%02X" % (alpha, c[0], c[1], c[2]))
    elif ext == ".pal":
        lines = ["JASC-PAL", "0100", str(len(clut))]
        lines += ["%d %d %d" % tuple(c) for c in clut]
    elif ext == ".gpl":
        lines = ["GIMP Palette", "Name: %s" % (name or "jagfx"),
                 "Columns: 16", "#"]
        lines += ["%3d %3d %3d\tindex %d" % (c[0], c[1], c[2], i)
                  for i, c in enumerate(clut)]
    else:
        raise ValueError(
            "unknown palette extension %r; use .txt, .pal, .gpl or .png" % ext)

    with open(path, "w") as fh:
        fh.write("\n".join(lines) + "\n")


def write_clut_png(clut, path, swatch=16):
    """Write a palette out as a swatch grid so it can be eyeballed."""
    from PIL import Image
    cols = 16
    rows = (len(clut) + cols - 1) // cols
    img = Image.new("RGB", (cols * swatch, rows * swatch))
    px = img.load()
    for i, col in enumerate(clut):
        cx, cy = (i % cols) * swatch, (i // cols) * swatch
        for y in range(swatch):
            for x in range(swatch):
                px[cx + x, cy + y] = tuple(col)
    img.save(path)


# --------------------------------------------------------------------------
# JagView bookmarks.txt
# --------------------------------------------------------------------------

class Bookmark:
    """One JagView bookmark.

    JagView pre-converts the whole ROM into a 24-bit RGB buffer and stores the
    caret as a *byte offset into that buffer*, so the number in bookmarks.txt
    is three times the pixel index rather than a ROM offset.  `offset` below is
    the real ROM offset; `jagview_offset` round-trips the original value.
    """

    def __init__(self, name, offset, width, fmt, zoom=1, height=240):
        self.name = name
        self.offset = offset
        self.width = width
        self.format = fmt
        self.zoom = zoom
        self.height = height

    @property
    def pixel_index(self):
        return self.offset * 8 // formats.get(self.format).bpp

    def __repr__(self):
        return "<Bookmark %r @%#x %s %dx%d>" % (
            self.name, self.offset, self.format, self.width, self.height)


def read_bookmarks(path, height=240):
    """Parse a JagView bookmarks.txt into Bookmark objects.

    The file is a flat list of five-line records terminated by `#END`::

        <name>
        <offset into JagView's RGB buffer>
        <width in pixels>
        <format bitmask>
        <zoom>
    """
    out = []
    with open(path, "r", errors="replace") as fh:
        lines = [ln.rstrip("\r\n") for ln in fh]
    i = 0
    while i < len(lines):
        name = lines[i].strip()
        if not name:
            i += 1
            continue
        if name == "#END":
            break
        if i + 4 >= len(lines):
            break
        try:
            jv_off = int(lines[i + 1])
            width = int(lines[i + 2])
            fmt_id = int(lines[i + 3])
            zoom = int(lines[i + 4])
        except ValueError:
            i += 1
            continue
        i += 5
        try:
            fmt = formats.from_jagview_id(fmt_id)
        except KeyError:
            continue
        # JagView offset is a byte index into a 3-bytes-per-pixel buffer.
        pixel = jv_off // 3
        rom_off = pixel * fmt.bpp // 8
        out.append(Bookmark(name, rom_off, width, fmt.name, zoom, height))
    return out


def write_bookmarks(path, bookmarks):
    """Write bookmarks back out in JagView's format."""
    with open(path, "w") as fh:
        for bm in bookmarks:
            fmt = formats.get(bm.format)
            if fmt.jagview_id is None:
                continue
            pixel = bm.offset * 8 // fmt.bpp
            fh.write("%s\n%d\n%d\n%d\n%d\n" % (
                bm.name, pixel * 3, bm.width, fmt.jagview_id, bm.zoom))
        fh.write("#END\n")
