"""Pixel format decoders for Atari Jaguar graphics data.

Every decoder turns a slab of raw ROM bytes into packed 24-bit RGB suitable
for ``PIL.Image.frombytes('RGB', ...)``.

The Jaguar Object Processor supports 1, 2, 4, 8, 16 and 24 bits per pixel.
Sub-byte depths are CLUT indexed, most significant bits first.  16-bit pixels
are either CRY or RGB depending on an object flag, and are stored big-endian.

Format names map onto JagView 1.0's radio buttons so its ``bookmarks.txt``
files can be read and written unchanged; the numeric JagView id is kept on
each format.
"""

from array import array
import sys

from .cry import CRY_R, CRY_G, CRY_B

_NATIVE_LE = sys.byteorder == "little"


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _u16be(data, count):
    """Return an array of `count` big-endian 16-bit words from `data`."""
    need = count * 2
    if len(data) < need:
        data = bytes(data) + b"\0" * (need - len(data))
    words = array("H")
    words.frombytes(bytes(data[:need]))
    if _NATIVE_LE:
        words.byteswap()
    return words


def _expand5(v):
    return (v << 3) | (v >> 2)


def _expand6(v):
    return (v << 2) | (v >> 4)


# --------------------------------------------------------------------------
# format objects
# --------------------------------------------------------------------------

class PixelFormat:
    """Base class.  Subclasses fill in `name`, `bpp` and `_build_table` or
    override `decode` outright."""

    name = "?"
    bpp = 16
    jagview_id = None
    indexed = False
    desc = ""

    def __init__(self):
        self._table = None

    # -- 16bpp formats are all a straight 65536-entry lookup ---------------
    def _build_table(self):
        raise NotImplementedError

    def table(self):
        """A list of 65536 three-byte RGB values, built on first use."""
        if self._table is None:
            self._table = self._build_table()
        return self._table

    def pixel_bytes(self, npix):
        """Number of source bytes needed for `npix` pixels."""
        return (npix * self.bpp + 7) // 8

    def decode(self, data, npix, clut=None):
        tbl = self.table()
        words = _u16be(data, npix)
        return b"".join([tbl[w] for w in words])


class _Cry(PixelFormat):
    bpp = 16
    indexed = False

    def __init__(self, intensity_mask=0xFF, name="cry16", jagview_id=1, desc=""):
        super().__init__()
        self.name = name
        self.jagview_id = jagview_id
        self.intensity_mask = intensity_mask
        self.desc = desc

    def _build_table(self):
        m = self.intensity_mask
        out = []
        append = out.append
        for c in range(256):
            r, g, b = CRY_R[c], CRY_G[c], CRY_B[c]
            for y in range(256):
                i = y & m
                append(bytes((r * i // 255, g * i // 255, b * i // 255)))
        return out


class _Rgb16(PixelFormat):
    """Jaguar 16-bit RGB: bits 15..11 red, 10..6 blue, 5..0 green."""

    bpp = 16
    indexed = False

    def __init__(self, green_mask=0x3F, name="rgb16", jagview_id=4, desc=""):
        super().__init__()
        self.name = name
        self.jagview_id = jagview_id
        self.green_mask = green_mask
        self.desc = desc

    def _build_table(self):
        gm = self.green_mask
        out = []
        append = out.append
        for w in range(65536):
            r = (w >> 11) & 0x1F
            b = (w >> 6) & 0x1F
            g = w & gm
            append(bytes((_expand5(r), _expand6(g), _expand5(b))))
        return out


class _Rgb16Swapped(_Rgb16):
    """Same as rgb16 but reading each 16-bit word little-endian, for ROM
    dumps that have been byte-swapped."""

    def decode(self, data, npix, clut=None):
        tbl = self.table()
        need = npix * 2
        if len(data) < need:
            data = bytes(data) + b"\0" * (need - len(data))
        words = array("H")
        words.frombytes(bytes(data[:need]))
        if not _NATIVE_LE:
            words.byteswap()
        return b"".join([tbl[w] for w in words])


class _Rgb24(PixelFormat):
    """32 bits per pixel with one byte unused.

    `order` gives the source byte index for red, green and blue.  The Jaguar's
    24-bit mode is written differently by the 68000 and by the GPU/DSP because
    of the console's 16-bit expansion bus, hence the two variants JagView
    offers.
    """

    bpp = 32
    indexed = False

    def __init__(self, order, name, jagview_id, desc=""):
        super().__init__()
        self.order = order
        self.name = name
        self.jagview_id = jagview_id
        self.desc = desc

    def decode(self, data, npix, clut=None):
        ri, gi, bi = self.order
        need = npix * 4
        if len(data) < need:
            data = bytes(data) + b"\0" * (need - len(data))
        r = data[ri:need:4]
        g = data[gi:need:4]
        b = data[bi:need:4]
        out = bytearray(npix * 3)
        out[0::3] = r
        out[1::3] = g
        out[2::3] = b
        return bytes(out)


class _Indexed(PixelFormat):
    """CLUT-indexed formats.  `clut` is a list of (r, g, b) tuples; if it is
    too short or missing it is padded with a greyscale ramp."""

    indexed = True

    def __init__(self, bpp, name, jagview_id, desc=""):
        super().__init__()
        self.bpp = bpp
        self.name = name
        self.jagview_id = jagview_id
        self.desc = desc

    def _clut_bytes(self, clut):
        n = 1 << self.bpp
        if clut is None:
            clut = []
        out = bytearray()
        for i in range(n):
            if i < len(clut):
                r, g, b = clut[i]
            else:
                v = i * 255 // max(1, n - 1)
                r = g = b = v
            out += bytes((r & 255, g & 255, b & 255))
        return bytes(out)

    def indices(self, data, npix):
        """Unpack `npix` palette indices, most significant bits first."""
        bpp = self.bpp
        if bpp == 8:
            need = npix
            if len(data) < need:
                data = bytes(data) + b"\0" * (need - len(data))
            return data[:need]
        per = 8 // bpp
        need = (npix + per - 1) // per
        if len(data) < need:
            data = bytes(data) + b"\0" * (need - len(data))
        mask = (1 << bpp) - 1
        out = bytearray(need * per)
        pos = 0
        shifts = [8 - bpp * (k + 1) for k in range(per)]
        for byte in data[:need]:
            for s in shifts:
                out[pos] = (byte >> s) & mask
                pos += 1
        return bytes(out[:npix])

    def decode(self, data, npix, clut=None):
        pal = self._clut_bytes(clut)
        idx = self.indices(data, npix)
        out = bytearray(npix * 3)
        for i, v in enumerate(idx):
            o = i * 3
            p = v * 3
            out[o:o + 3] = pal[p:p + 3]
        return bytes(out)


class _Grey8(PixelFormat):
    """One byte per pixel shown as grey - JagView's rendering of 8-bit
    indexed data when no palette is known."""

    bpp = 8
    name = "grey8"
    jagview_id = 512
    desc = "8bpp shown as greyscale (JagView 'PAL 8 BIT')"

    def decode(self, data, npix, clut=None):
        if len(data) < npix:
            data = bytes(data) + b"\0" * (npix - len(data))
        out = bytearray(npix * 3)
        out[0::3] = data[:npix]
        out[1::3] = data[:npix]
        out[2::3] = data[:npix]
        return bytes(out)


# --------------------------------------------------------------------------
# registry
# --------------------------------------------------------------------------

_FORMATS = {}


def _register(fmt, *aliases):
    _FORMATS[fmt.name] = fmt
    for a in aliases:
        _FORMATS[a] = fmt
    return fmt


_register(_Cry(0xFF, "cry16", 1, "16bpp CRY (JagView 'CrY 8-8')"), "cry")
_register(_Cry(0xFE, "cry16-7", 2, "16bpp CRY, 7-bit intensity (JagView 'CrY 8-7')"))
_register(_Rgb16(0x3F, "rgb16", 4, "16bpp RGB R5:B5:G6 (JagView 'RGB 5-5-6')"), "rgb")
_register(_Rgb16(0x3E, "rgb15", 8, "16bpp RGB with 5-bit green (JagView 'RGB 5-5-5')"))
_register(_Rgb16Swapped(0x3F, "rgb16le", None, "rgb16 from a byte-swapped dump"))
_register(_Rgb24((0, 1, 3), "rgb24-68k", 16, "32bpp, 68000 byte order (JagView 'RGB 8-8-8 68k')"))
_register(_Rgb24((3, 2, 1), "rgb24", 32, "32bpp, GPU/DSP byte order (JagView 'RGB 8-8-8 G/D')"), "rgb24-gd")
_register(_Indexed(1, "pal1", 64, "1bpp CLUT indexed"))
_register(_Indexed(2, "pal2", 128, "2bpp CLUT indexed"))
_register(_Indexed(4, "pal4", 256, "4bpp CLUT indexed"))
_register(_Indexed(8, "pal8", 512, "8bpp CLUT indexed"))
_register(_Grey8())

# JagView writes a bitmask id into bookmarks.txt; map it back to a format.
JAGVIEW_IDS = {
    1: "cry16", 2: "cry16-7", 4: "rgb16", 8: "rgb15",
    16: "rgb24-68k", 32: "rgb24",
    64: "pal1", 128: "pal2", 256: "pal4", 512: "pal8",
}


def get(name):
    """Look up a format by name (case insensitive)."""
    key = str(name).lower().replace("_", "-")
    if key not in _FORMATS:
        raise KeyError(
            "unknown pixel format %r; known formats: %s"
            % (name, ", ".join(sorted(set(f.name for f in _FORMATS.values()))))
        )
    return _FORMATS[key]


def names():
    """All canonical format names, in a sensible display order."""
    seen, out = set(), []
    for f in _FORMATS.values():
        if f.name not in seen:
            seen.add(f.name)
            out.append(f)
    return out


def from_jagview_id(value):
    """Map a JagView format bitmask to a format object."""
    return get(JAGVIEW_IDS[int(value)])
