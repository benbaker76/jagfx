"""Turning decoded pixels into PIL images, contact sheets and ROM maps."""

from PIL import Image, ImageDraw

from . import formats


def parse_alpha_spec(spec):
    """Parse an --alpha specification into {index: (alpha, rgb_or_None)}.

    Each comma separated item is ``RANGE[:ALPHA[:RRGGBB]]`` where RANGE is
    ``N`` or ``N-M``, ALPHA is 0-255 (default 0, fully transparent) and the
    optional colour replaces the palette entry.  So ``0`` knocks out the
    background, and ``28-31:102:000000`` turns a pre-darkened shadow ramp into
    40% black - which is what those ramps are imitating in the first place,
    since the hardware cannot blend.
    """
    out = {}
    if not spec:
        return out
    for item in str(spec).split(","):
        item = item.strip()
        if not item:
            continue
        parts = item.split(":")
        rng = parts[0]
        alpha = int(parts[1], 0) if len(parts) > 1 and parts[1] != "" else 0
        colour = None
        if len(parts) > 2 and parts[2]:
            h = parts[2].lstrip("#")
            colour = (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
        if "-" in rng:
            lo, hi = rng.split("-", 1)
            indices = range(int(lo, 0), int(hi, 0) + 1)
        else:
            indices = [int(rng, 0)]
        for i in indices:
            out[i & 0xFF] = (max(0, min(255, alpha)), colour)
    return out


def decode_image(data, width, height, fmt, clut=None, transparent=None,
                 alpha=None, indexed=False):
    """Decode a rectangle of pixels into a PIL image.

    `transparent` names a single palette index to knock out; `alpha` is the
    general form, a mapping of index to (alpha, colour) as produced by
    `parse_alpha_spec`.  Either one makes the result RGBA.

    With `indexed`, a CLUT-based format is written as a palette image instead:
    the original index values are preserved byte for byte with the palette
    attached, which keeps the file small and keeps it useful for anyone who
    wants to recolour or re-import it.  PNG's tRNS chunk carries per-index
    alpha, so transparency survives the round trip.
    """
    pf = formats.get(fmt) if isinstance(fmt, str) else fmt
    npix = width * height

    amap = dict(alpha or {})
    if transparent is not None:
        amap.setdefault(int(transparent) & 0xFF, (0, None))

    if indexed and pf.indexed:
        entries = 1 << pf.bpp
        pal = bytearray(pf._clut_bytes(clut))
        for i, (_, colour) in amap.items():
            if colour and i < entries:
                pal[i * 3:i * 3 + 3] = bytes(colour)
        img = Image.frombytes("P", (width, height), pf.indices(data, npix))
        img.putpalette(bytes(pal))
        if amap:
            img.info["transparency"] = bytes(
                amap[i][0] if i in amap else 255 for i in range(entries))
        return img

    rgb = pf.decode(data, npix, clut)
    img = Image.frombytes("RGB", (width, height), rgb[:npix * 3])

    if not amap or not pf.indexed:
        return img

    idx = pf.indices(data, npix)
    alpha_lut = bytes(amap[i][0] if i in amap else 255 for i in range(256))
    img = img.convert("RGBA")
    img.putalpha(Image.frombytes("L", (width, height), idx.translate(alpha_lut)))

    recolour = {i: c for i, (_, c) in amap.items() if c}
    if recolour:
        px = bytearray(img.tobytes())
        for n, v in enumerate(idx):
            c = recolour.get(v)
            if c:
                o = n * 4
                px[o:o + 3] = bytes(c)
        img = Image.frombytes("RGBA", (width, height), bytes(px))
    return img


def extract(rom, offset, width, height, fmt, clut=None, stride=None,
            transparent=None, alpha=None, indexed=False):
    """Read `height` rows of `width` pixels starting at ROM `offset`.

    `stride` is the distance in bytes between rows; it defaults to a tightly
    packed image but can be larger when a sprite is a window into a wider
    bitmap.
    """
    pf = formats.get(fmt) if isinstance(fmt, str) else fmt
    row_bytes = (width * pf.bpp + 7) // 8
    if stride is None or stride == row_bytes:
        data = rom.slice(offset, row_bytes * height)
        return decode_image(data, width, height, pf, clut, transparent, alpha,
                            indexed)
    rows = b"".join(rom.slice(offset + y * stride, row_bytes) for y in range(height))
    return decode_image(rows, width, height, pf, clut, transparent, alpha,
                        indexed)


def rom_map(rom, fmt, width, start=0, end=None, scale=1, clut=None):
    """Render a whole span of ROM as one tall image.

    This is the fast way to eyeball a cartridge: graphics show up as coherent
    blocks, code as fine noise and empty space as flat colour.
    """
    pf = formats.get(fmt) if isinstance(fmt, str) else fmt
    if end is None:
        end = len(rom)
    row_bytes = (width * pf.bpp + 7) // 8
    height = max(1, (end - start) // row_bytes)
    img = extract(rom, start, width, height, pf, clut)
    if scale != 1:
        img = img.resize((max(1, img.width // scale), max(1, img.height // scale)),
                         Image.NEAREST)
    return img


def map_pages(rom, fmt, width, page_height, start=0, end=None, clut=None):
    """Split `rom_map` into page-sized chunks, yielding (offset, image)."""
    pf = formats.get(fmt) if isinstance(fmt, str) else fmt
    if end is None:
        end = len(rom)
    row_bytes = (width * pf.bpp + 7) // 8
    page_bytes = row_bytes * page_height
    off = start
    while off < end:
        n = min(page_bytes, end - off)
        rows = max(1, n // row_bytes)
        yield off, extract(rom, off, width, rows, pf, clut)
        off += page_bytes


def contact_sheet(images, labels=None, cols=None, pad=4, bg=(24, 24, 28),
                  label_colour=(200, 200, 210)):
    """Tile images into a single sheet with optional captions."""
    if not images:
        return Image.new("RGB", (1, 1), bg)
    # Keep transparency if any tile has it, so sprite sheets stay usable; the
    # sheet background then goes transparent too rather than flattening the
    # cut-outs onto a colour.
    # Palette images cannot be tiled directly; promote them so their
    # transparency survives into the sheet.
    images = [im.convert("RGBA") if im.mode == "P" else im for im in images]
    rgba = any(im.mode == "RGBA" for im in images)
    mode = "RGBA" if rgba else "RGB"
    bg = tuple(bg) + (0,) if rgba else bg
    if cols is None:
        cols = max(1, int(len(images) ** 0.5 + 0.5))
    cell_w = max(im.width for im in images)
    cell_h = max(im.height for im in images)
    text_h = 12 if labels else 0
    rows = (len(images) + cols - 1) // cols
    sheet = Image.new(mode,
                      (cols * (cell_w + pad) + pad,
                       rows * (cell_h + text_h + pad) + pad), bg)
    draw = ImageDraw.Draw(sheet)
    for i, im in enumerate(images):
        cx = pad + (i % cols) * (cell_w + pad)
        cy = pad + (i // cols) * (cell_h + text_h + pad)
        sheet.paste(im, (cx, cy))
        if labels and i < len(labels):
            draw.text((cx, cy + cell_h + 1), str(labels[i]), fill=label_colour)
    return sheet


def add_ruler(img, rom_start, bytes_per_row, step=0x1000, colour=(255, 64, 64),
              text_colour=(255, 200, 0)):
    """Overlay ROM offset gridlines on a map image, for locating finds."""
    out = img.convert("RGB")
    draw = ImageDraw.Draw(out)
    off = (rom_start + step - 1) // step * step
    while True:
        y = (off - rom_start) // bytes_per_row
        if y >= out.height:
            break
        draw.line([(0, y), (out.width, y)], fill=colour)
        draw.text((2, y + 1), "%06X" % off, fill=text_colour)
        off += step
    return out
