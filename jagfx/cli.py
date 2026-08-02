"""Command line interface for jagfx."""

import argparse
import json
import os
import sys

from . import compression
from . import formats
from . import render
from . import rom as romlib
from . import scan as scanlib


# --------------------------------------------------------------------------
# argument helpers
# --------------------------------------------------------------------------

def parse_int(text):
    """Accept 1234, 0x4d2, $4d2 or 4d2h."""
    s = str(text).strip().replace("_", "")
    neg = s.startswith("-")
    if neg:
        s = s[1:]
    if s.startswith("$"):
        v = int(s[1:], 16)
    elif s.lower().startswith("0x"):
        v = int(s[2:], 16)
    elif s.lower().endswith("h"):
        v = int(s[:-1], 16)
    else:
        v = int(s, 0)
    return -v if neg else v


class _Offset:
    """An offset that may be a file offset or, with a leading '@', an
    address in the ROM's mapped address space."""

    def __init__(self, text):
        self.text = str(text)
        self.is_address = self.text.startswith("@")
        self.value = parse_int(self.text[1:] if self.is_address else self.text)

    def resolve(self, rom):
        return rom.to_file_offset(self.value) if self.is_address else self.value

    def __repr__(self):
        return self.text


def _open_rom(args):
    return romlib.Rom(args.rom, base=parse_int(args.base))


def _transparent(args):
    t = getattr(args, "transparent", None)
    return None if t is None else parse_int(t)


def _alpha(args):
    return render.parse_alpha_spec(getattr(args, "alpha", None))


def _load_clut(args, rom):
    """Build a palette from whichever source the user asked for."""
    if getattr(args, "clut_file", None):
        return romlib.load_clut_file(args.clut_file, args.clut_format,
                                     args.clut_entries)
    if getattr(args, "clut", None) is not None:
        off = _Offset(args.clut).resolve(rom)
        return romlib.read_clut(rom, off, args.clut_entries, args.clut_format)
    return None


def _ensure_dir(path):
    if path and not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)
    return path


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------

def cmd_formats(args):
    print("%-12s %5s  %s" % ("NAME", "BPP", "DESCRIPTION"))
    for f in formats.names():
        jid = "" if f.jagview_id is None else " [JagView id %d]" % f.jagview_id
        print("%-12s %5d  %s%s" % (f.name, f.bpp, f.desc, jid))
    print("\nCodecs: " + ", ".join(sorted(compression.CODECS)))
    return 0


def cmd_info(args):
    rom = _open_rom(args)
    print("file      : %s" % rom.path)
    print("size      : %d bytes (%#x)" % (len(rom), len(rom)))
    print("base addr : %#x" % rom.base)
    block = args.block
    print("\n%-10s %-9s %-6s %-6s %-6s %s"
          % ("OFFSET", "KIND", "ENTROPY", "ZEROS", "ADJ", "NOTE"))
    off = 0
    prev = None
    while off < len(rom):
        chunk = rom.data[off:off + block]
        kind, info = scanlib.classify(chunk)
        if scanlib.is_code_like(chunk):
            kind = "code"
        if kind != prev or args.verbose:
            print("%-10s %-9s %-6.2f %-6.1f%% %-6.3f %s" % (
                "%06X" % off, kind, info.get("entropy", 0.0),
                info.get("zeros", 0.0) * 100, info.get("adjacent", 0.0),
                "" if kind != prev else ""))
            prev = kind
        off += block
    return 0


def cmd_map(args):
    rom = _open_rom(args)
    clut = _load_clut(args, rom)
    start = _Offset(args.start).resolve(rom)
    end = _Offset(args.end).resolve(rom) if args.end else len(rom)
    _ensure_dir(os.path.dirname(os.path.abspath(args.out)))
    pf = formats.get(args.format)
    row_bytes = (args.width * pf.bpp + 7) // 8

    if args.page_height:
        base, ext = os.path.splitext(args.out)
        n = 0
        for off, img in render.map_pages(rom, pf, args.width, args.page_height,
                                         start, end, clut):
            if args.ruler:
                img = render.add_ruler(img, off, row_bytes, args.ruler)
            if args.scale != 1:
                img = img.resize((img.width * args.scale, img.height * args.scale),
                                 0)
            path = "%s_%06X%s" % (base, off, ext)
            img.save(path)
            print("%s  (%#x..%#x)" % (path, off, off + row_bytes * img.height))
            n += 1
        print("%d page(s)" % n)
        return 0

    img = render.rom_map(rom, pf, args.width, start, end, args.scale, clut)
    if args.ruler:
        img = render.add_ruler(img, start, row_bytes * args.scale, args.ruler)
    img.save(args.out)
    print("%s  %dx%d  (%#x..%#x, %s)" % (args.out, img.width, img.height,
                                         start, end, args.format))
    return 0


class _Buffer:
    """Minimal Rom-alike over a bytes object, so the render helpers can slice
    decompressed data the same way they slice a ROM."""

    def __init__(self, data):
        self.data = data

    def __len__(self):
        return len(self.data)

    def slice(self, off, length):
        if off < 0:
            return b"\0" * length
        chunk = self.data[off:off + length]
        if len(chunk) < length:
            chunk += b"\0" * (length - len(chunk))
        return chunk


def _packed_slice(args, rom, off):
    """Decompressed bytes at `off`, or None when no codec was asked for."""
    codec = getattr(args, "codec", None)
    if not codec or codec == "none":
        return None
    opts = json.loads(args.codec_options) if args.codec_options else {}
    src = rom.data[off:off + args.packed_size] if args.packed_size \
        else rom.data[off:]
    return compression.decompress(codec, src, limit=args.unpack_limit, **opts)


def cmd_extract(args):
    rom = _open_rom(args)
    clut = _load_clut(args, rom)
    off = _Offset(args.offset).resolve(rom)
    pf = formats.get(args.format)
    blob = _packed_slice(args, rom, off)
    height = args.height
    if height is None:
        row_bytes = (args.width * pf.bpp + 7) // 8
        avail = len(blob) if blob is not None else len(rom) - off
        height = max(1, avail // row_bytes)
        height = min(height, args.max_height)
    tr = _transparent(args)
    if blob is not None:
        img = render.decode_image(blob, args.width, height, pf, clut, tr,
                                  _alpha(args), args.indexed)
    else:
        img = render.extract(rom, off, args.width, height, pf, clut,
                             args.stride, tr, _alpha(args), args.indexed)
    if args.scale != 1:
        img = img.resize((img.width * args.scale, img.height * args.scale), 0)
    _ensure_dir(os.path.dirname(os.path.abspath(args.out)))
    img.save(args.out)
    print("%s  %dx%d  %s  @%#x" % (args.out, img.width, img.height,
                                   args.format, off))
    return 0


def cmd_tiles(args):
    """Slice fixed-size tiles or sprite frames into a sheet or separate files.

    Tiles are either consecutive blocks of bytes, or - with --sheet-width -
    windows cut out of a wider bitmap, which is how tile sets are usually
    stored.
    """
    rom = _open_rom(args)
    clut = _load_clut(args, rom)
    off = _Offset(args.offset).resolve(rom)
    pf = formats.get(args.format)
    tile_row = (args.width * pf.bpp + 7) // 8
    images, labels = [], []

    # With a codec, unpack once and cut tiles out of the result; offsets in the
    # labels then refer to the unpacked buffer, not the ROM.
    blob = _packed_slice(args, rom, off)
    origin = off
    if blob is not None:
        rom = _Buffer(blob)
        off = 0
    off += getattr(args, "skip", 0)

    if args.sheet_width:
        sheet_row = (args.sheet_width * pf.bpp + 7) // 8
        cols = max(1, args.sheet_width // args.width)
        count = args.count
        if count is None:
            rows = max(1, (len(rom) - off) // (sheet_row * args.height))
            count = min(cols * rows, 4096)
        for i in range(count):
            o = off + (i // cols) * sheet_row * args.height \
                + (i % cols) * tile_row
            images.append(render.extract(rom, o, args.width, args.height, pf,
                                         clut, sheet_row, _transparent(args),
                                         _alpha(args), args.indexed))
            labels.append("%06X" % (o + (origin if blob is not None else 0)))
        if args.cols is None:
            args.cols = cols
    else:
        tile_bytes = args.stride if args.stride else tile_row * args.height
        count = args.count
        if count is None:
            count = min(max(1, (len(rom) - off) // tile_bytes), 4096)
        for i in range(count):
            o = off + i * tile_bytes
            images.append(render.extract(rom, o, args.width, args.height, pf,
                                         clut, None, _transparent(args),
                                         _alpha(args), args.indexed))
            labels.append("%06X" % (o + (origin if blob is not None else 0)))
    if args.split:
        _ensure_dir(args.split)
        written = skipped = 0
        for img, lab in zip(images, labels):
            if args.skip_blank:
                ex = img.convert("RGB").getextrema()
                if all(lo == hi for lo, hi in ex):
                    skipped += 1
                    continue
            img.save(os.path.join(args.split, "tile_%s.png" % lab))
            written += 1
        note = " (%d blank skipped)" % skipped if skipped else ""
        print("%d tiles -> %s%s" % (written, args.split, note))
        return 0
    if len(images) == 1 and not args.labels:
        sheet = images[0]
    else:
        sheet = render.contact_sheet(images, labels if args.labels else None,
                                     cols=args.cols)
    if args.scale != 1:
        sheet = sheet.resize((sheet.width * args.scale, sheet.height * args.scale), 0)
    _ensure_dir(os.path.dirname(os.path.abspath(args.out)))
    sheet.save(args.out)
    print("%s  %d tiles of %dx%d" % (args.out, len(images), args.width, args.height))
    return 0


def cmd_bookmarks(args):
    rom = _open_rom(args) if args.rom else None
    marks = romlib.read_bookmarks(args.file, height=args.height)
    if args.filter:
        needle = args.filter.lower()
        marks = [m for m in marks if needle in m.name.lower()]
    if not args.out:
        print("%-38s %-10s %-6s %-10s" % ("NAME", "OFFSET", "WIDTH", "FORMAT"))
        for m in marks:
            print("%-38s %-10s %-6d %-10s" % (m.name, "%06X" % m.offset,
                                              m.width, m.format))
        return 0
    if rom is None:
        print("error: extracting bookmarks needs a ROM (pass it positionally)",
              file=sys.stderr)
        return 2
    _ensure_dir(args.out)
    clut = _load_clut(args, rom)
    for m in marks:
        img = render.extract(rom, m.offset, m.width, m.height, m.format, clut)
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in m.name)
        path = os.path.join(args.out, "%s_%06X.png" % (safe.strip("_"), m.offset))
        img.save(path)
        print("%s  %dx%d %s" % (path, m.width, m.height, m.format))
    return 0


def cmd_scan(args):
    rom = _open_rom(args)
    start = _Offset(args.start).resolve(rom)
    end = _Offset(args.end).resolve(rom) if args.end else len(rom)

    def progress(off, total):
        if args.quiet:
            return
        pct = (off - start) * 100 // max(1, end - start)
        sys.stderr.write("\rscanning %06X (%d%%)" % (off, pct))
        sys.stderr.flush()

    findings = list(scanlib.sweep(rom, start, end, window=args.window,
                                  step=args.step, min_stride=args.min_stride,
                                  max_stride=args.max_stride,
                                  min_score=args.min_score,
                                  min_prominence=args.min_prominence,
                                  progress=progress))
    if not args.quiet:
        sys.stderr.write("\r" + " " * 40 + "\r")
    regions = scanlib.merge(findings, gap=args.gap)
    regions = [r for r in regions if r["length"] >= args.min_size]
    if args.refine:
        regions = [scanlib.refine_region(rom, r, args.min_stride, args.max_stride)
                   for r in regions]
    regions.sort(key=lambda r: -r["length"])
    if args.limit:
        regions = regions[:args.limit]
    regions.sort(key=lambda r: r["offset"])

    fmt_list = args.formats.split(",") if args.formats else [args.format]
    rows = []
    for r in regions:
        widths = []
        for fname in fmt_list:
            w = scanlib.widths_for_stride(r["stride"], fname)
            if w and args.min_width <= w <= args.max_width:
                widths.append("%s:%d" % (fname, w))
        if not widths:
            continue
        rows.append((r, widths))

    if args.json:
        out = [{"offset": r["offset"], "length": r["length"],
                "stride": r["stride"], "score": round(r["score"], 4),
                "prominence": round(r["prominence"], 3),
                "kind": r["kind"], "widths": w} for r, w in rows]
        print(json.dumps(out, indent=2))
        return 0

    print("%-10s %-10s %-7s %-6s %-6s %-7s %s" % (
        "OFFSET", "SIZE", "STRIDE", "SCORE", "PROM", "KIND", "WIDTHS"))
    for r, widths in rows:
        print("%-10s %-10s %-7d %-6.3f %-6.2f %-7s %s" % (
            "%06X" % r["offset"], "%#x" % r["length"], r["stride"],
            r["score"], r["prominence"], r["kind"], " ".join(widths)))
    print("\n%d region(s)" % len(rows))
    if args.bookmarks:
        marks = []
        for r, _ in rows:
            fname = fmt_list[0]
            w = scanlib.widths_for_stride(r["stride"], fname)
            if not w or not (args.min_width <= w <= args.max_width):
                continue
            marks.append(romlib.Bookmark(
                "%s %06X w%d" % (rom.name.split(".")[0][:24], r["offset"], w),
                r["offset"], w, fname))
        romlib.write_bookmarks(args.bookmarks, marks)
        print("wrote %d bookmark(s) to %s (open it with JagView)"
              % (len(marks), args.bookmarks))
    if args.carve:
        _ensure_dir(args.carve)
        clut = _load_clut(args, rom)
        pf = formats.get(fmt_list[0])
        n = 0
        for r, _ in rows:
            w = scanlib.widths_for_stride(r["stride"], pf)
            if not w or not (args.min_width <= w <= args.max_width):
                continue
            h = max(1, r["length"] // r["stride"])
            h = min(h, args.max_height)
            img = render.extract(rom, r["offset"], w, h, pf, clut)
            path = os.path.join(args.carve, "%06X_%dx%d_%s.png"
                                % (r["offset"], w, h, pf.name))
            img.save(path)
            n += 1
        print("carved %d image(s) into %s" % (n, args.carve))
    return 0


def cmd_widths(args):
    rom = _open_rom(args)
    off = _Offset(args.offset).resolve(rom)
    data = rom.slice(off, args.size)
    cands = scanlib.best_strides(data, args.min_stride, args.max_stride,
                                 sample=min(args.size, 16384), top=args.top,
                                 fundamental=not args.harmonics)
    hint = scanlib.depth_hint(data)
    print("byte depth : even/odd divergence %.3f over %d distinct values "
          "-> looks like %s\n"
          % (hint["divergence"], hint["unique"], hint["suggest"]))
    fmt_list = args.formats.split(",")
    print("%-8s %-7s %-7s %s" % ("STRIDE", "SCORE", "PROM", "WIDTH PER FORMAT"))
    for c in cands:
        widths = []
        for f in fmt_list:
            w = scanlib.widths_for_stride(c["stride"], f)
            if w:
                widths.append("%s:%d" % (f, w))
        print("%-8d %-7.3f %-7.2f %s" % (c["stride"], c["score"],
                                         c["prominence"], " ".join(widths)))
    if args.preview:
        clut = _load_clut(args, rom)
        pf = formats.get(fmt_list[0])
        images, labels = [], []
        for c in cands:
            w = scanlib.widths_for_stride(c["stride"], pf)
            if not w:
                continue
            h = min(args.preview_height, max(1, args.size // c["stride"]))
            images.append(render.extract(rom, off, w, h, pf, clut))
            labels.append("w=%d" % w)
        if images:
            sheet = render.contact_sheet(images, labels, cols=len(images))
            sheet.save(args.preview)
            print("\npreview -> %s" % args.preview)
    return 0


def cmd_clut(args):
    rom = _open_rom(args)
    if args.offset:
        off = _Offset(args.offset).resolve(rom)
        clut = romlib.read_clut(rom, off, args.entries, args.format)
        if args.out:
            romlib.write_clut_file(clut, args.out,
                                   name="%s %s @%#x" % (rom.name, args.format, off),
                                   transparent=_transparent(args))
            print("%s  %d entries from %#x" % (args.out, len(clut), off))
        else:
            for i, c in enumerate(clut):
                print("%3d  #%02X%02X%02X" % (i, c[0], c[1], c[2]))
        return 0
    start = _Offset(args.start).resolve(rom)
    end = _Offset(args.end).resolve(rom) if args.end else len(rom)
    hits = scanlib.find_cluts(rom, start, end, args.entries, args.step,
                              args.min_score)
    print("%-10s %-8s %-8s %s" % ("OFFSET", "SCORE", "UNIQUE", "SMOOTH"))
    for h in hits[:args.limit]:
        print("%-10s %-8.3f %-8d %.3f" % ("%06X" % h["offset"], h["score"],
                                          h["unique"], h["smooth"]))
    print("\n%d candidate palette(s)" % len(hits))
    if args.dump:
        _ensure_dir(args.dump)
        for h in hits[:args.limit]:
            clut = romlib.read_clut(rom, h["offset"], args.entries, args.format)
            romlib.write_clut_file(clut, os.path.join(
                args.dump, "clut_%06X%s" % (h["offset"], args.dump_ext)))
        print("dumped to %s" % args.dump)
    return 0


def _read_indexed(args, rom):
    """Pixel data for palette matching: either a file or a ROM slice,
    optionally run through a decompressor first."""
    if args.data:
        with open(args.data, "rb") as fh:
            return fh.read()
    off = _Offset(args.offset).resolve(rom)
    raw = rom.slice(off, args.size) if args.size else rom.data[off:]
    if args.codec and args.codec != "none":
        opts = json.loads(args.options) if args.options else {}
        raw = compression.decompress(args.codec, raw, limit=args.limit, **opts)
    return raw


def cmd_matchclut(args):
    rom = _open_rom(args)
    data = _read_indexed(args, rom)
    if args.bpp == 4:
        data = formats.get("pal4").indices(data, len(data) * 2)
    print("%d bytes of indexed data, assuming width %d" % (len(data), args.width))
    start = _Offset(args.start).resolve(rom)
    end = _Offset(args.end).resolve(rom) if args.end else len(rom)

    def progress(off, total):
        if not args.quiet:
            sys.stderr.write("\rmatching %06X" % off)
            sys.stderr.flush()

    hits = scanlib.match_clut(data, rom, start, end, args.step, args.format,
                              args.entries, args.width, args.top,
                              progress=progress)

    if not args.quiet:
        sys.stderr.write("\r" + " " * 30 + "\r")
    print("%-10s %-10s %-9s %s" % ("OFFSET", "COST", "SPREAD", "COLOURS"))
    for h in hits:
        print("%-10s %-10.4f %-9.0f %d" % ("%06X" % h["offset"], h["cost"],
                                           h["spread"], h["colours"]))
    if args.preview and hits:
        pf = "pal4" if args.bpp == 4 else "pal8"
        height = min(args.max_height, max(1, len(data) // args.width))
        images, labels = [], []
        for h in hits:
            clut = romlib.read_clut(rom, h["offset"], args.entries, args.format)
            src = data if args.bpp == 8 else data
            images.append(render.decode_image(src, args.width, height, pf, clut))
            labels.append("%06X" % h["offset"])
        sheet = render.contact_sheet(images, labels, cols=min(4, len(images)))
        sheet.save(args.preview)
        print("\npreview -> %s" % args.preview)
    return 0


def cmd_findcodec(args):
    rom = _open_rom(args)
    off = _Offset(args.offset).resolve(rom)
    size = args.size if args.size else min(len(rom) - off, 1 << 17)
    data = rom.slice(off, size)
    skip = tuple(parse_int(s) for s in args.skip.split(",")) if args.skip else (0,)
    results = compression.identify(data, limit=args.limit, top=args.top,
                                   skip=skip, pictures=not args.no_pictures,
                                   min_size=args.min_size)
    if not results:
        print("no codec produced plausible output at %#x" % off)
        return 1
    print("%-9s %-5s %-9s %-7s %-7s %s"
          % ("CODEC", "SKIP", "SIZE", "SCORE", "STRIDE", "OPTIONS"))
    for r in results:
        print("%-9s %-5d %-9d %-7.3f %-7d %s"
              % (r["codec"], r["skip"], r["size"], r["score"], r["stride"],
                 json.dumps(r["options"], sort_keys=True)))
    if args.preview:
        clut = _load_clut(args, rom)
        pf = formats.get(args.format)
        images, labels = [], []
        for r in results[:args.preview_count]:
            w = args.width or scanlib.widths_for_stride(r["stride"] or 320, pf) or 320
            row = (w * pf.bpp + 7) // 8
            h = min(args.max_height, max(1, len(r["output"]) // row))
            images.append(render.decode_image(r["output"], w, h, pf, clut))
            labels.append("%s w=%d" % (r["codec"], w))
        sheet = render.contact_sheet(images, labels, cols=min(4, len(images)))
        sheet.save(args.preview)
        print("\npreview -> %s" % args.preview)
    if args.out:
        _ensure_dir(os.path.dirname(os.path.abspath(args.out)))
        with open(args.out, "wb") as fh:
            fh.write(results[0]["output"])
        print("best result written to %s" % args.out)
    return 0


def cmd_streams(args):
    rom = _open_rom(args)
    start = _Offset(args.start).resolve(rom)
    end = _Offset(args.end).resolve(rom) if args.end else len(rom)
    opts = json.loads(args.options) if args.options else {}

    def progress(off, total):
        if not args.quiet:
            pct = (off - start) * 100 // max(1, end - start)
            sys.stderr.write("\rsweeping %06X (%d%%)" % (off, pct))
            sys.stderr.flush()

    hits = compression.find_streams(rom.data, start, end, args.codec, opts,
                                    min_output=args.min_output,
                                    limit=args.limit, step=args.step,
                                    align=args.align, strict=args.strict,
                                    progress=progress)
    if not args.quiet:
        sys.stderr.write("\r" + " " * 40 + "\r")
    print("%-10s %-10s %-10s %-7s %s"
          % ("OFFSET", "PACKED", "UNPACKED", "STRIDE", "SCORE"))
    for h in hits:
        print("%-10s %-10d %-10d %-7d %.3f"
              % ("%06X" % h["offset"], h.get("consumed", 0), h["size"],
                 h["stride"], h["score"]))
    print("\n%d stream(s)" % len(hits))
    if args.out:
        _ensure_dir(args.out)
        clut = _load_clut(args, rom)
        pf = formats.get(args.format)
        for h in hits:
            blob = compression.decompress(args.codec, rom.data[h["offset"]:end],
                                          limit=args.limit, **opts)
            with open(os.path.join(args.out, "%06X.bin" % h["offset"]), "wb") as fh:
                fh.write(blob)
            stride = h["stride"]
            if not args.width:
                stride = scanlib.best_row_stride(blob) or stride
            w = args.width or scanlib.widths_for_stride(stride, pf) or 320
            row = (w * pf.bpp + 7) // 8
            ht = max(1, len(blob) // row)
            img = render.decode_image(blob, w, ht, pf, clut,
                                      _transparent(args), _alpha(args),
                                      args.indexed)
            img.save(os.path.join(args.out, "%06X_%dx%d.png" % (h["offset"], w, ht)))
        print("unpacked %d stream(s) into %s" % (len(hits), args.out))
    return 0


def cmd_ptrtable(args):
    rom = _open_rom(args)
    lo = _Offset(args.lo).value if args.lo else None
    hi = _Offset(args.hi).value if args.hi else None
    start = _Offset(args.start).resolve(rom)
    end = _Offset(args.end).resolve(rom) if args.end else len(rom)
    tables = scanlib.find_pointer_tables(rom, lo, hi, args.min_entries,
                                         start, end, args.stride,
                                         not args.unsorted)
    for t in tables[:args.limit]:
        vals = t["values"]
        spread = vals[-1] - vals[0]
        print("%06X  n=%-4d  %06X..%06X  (span %#x)"
              % (t["offset"], t["count"], vals[0], vals[-1], spread))
        if args.show:
            for i in range(0, min(len(vals), args.show), 8):
                print("        " + " ".join("%06X" % v for v in vals[i:i + 8]))
    print("\n%d table(s)" % len(tables))
    return 0


def cmd_unpack(args):
    rom = _open_rom(args)
    off = _Offset(args.offset).resolve(rom)
    size = args.size if args.size else len(rom) - off
    data = rom.slice(off, size)

    if args.codec == "auto":
        results = compression.identify(data, limit=args.limit, top=args.top)
        if not results:
            print("no codec produced plausible output")
            return 1
        print("%-10s %-6s %-9s %-7s %s" % ("CODEC", "SKIP", "SIZE", "SCORE",
                                           "OPTIONS"))
        for r in results:
            print("%-10s %-6d %-9d %-7.3f %s"
                  % (r["codec"], r["skip"], r["size"], r["score"],
                     json.dumps(r["options"], sort_keys=True)))
        best = results[0]
        blob = best["output"]
        chosen = best["codec"]
    else:
        opts = json.loads(args.options) if args.options else {}
        blob = compression.decompress(args.codec, data[args.skip:],
                                    limit=args.limit, **opts)
        chosen = args.codec
        print("%s -> %d bytes" % (chosen, len(blob)))

    if args.out:
        _ensure_dir(os.path.dirname(os.path.abspath(args.out)))
        with open(args.out, "wb") as fh:
            fh.write(blob)
        print("wrote %d bytes to %s" % (len(blob), args.out))
    if args.preview:
        clut = _load_clut(args, rom)
        pf = formats.get(args.format)
        row = (args.width * pf.bpp + 7) // 8
        h = min(args.max_height, max(1, len(blob) // row))
        img = render.decode_image(blob, args.width, h, pf, clut,
                                  _transparent(args), _alpha(args),
                                  args.indexed)
        img.save(args.preview)
        print("preview -> %s (%dx%d %s)" % (args.preview, args.width, h, pf.name))
    return 0


# --------------------------------------------------------------------------
# parser
# --------------------------------------------------------------------------

def _add_clut_opts(p):
    p.add_argument("--clut", help="ROM offset of a 16-bit palette to use")
    p.add_argument("--clut-file", help="palette file (raw 16-bit, .pal or .gpl)")
    p.add_argument("--clut-format", default="cry16",
                   help="pixel format of CLUT entries (default: cry16)")
    p.add_argument("--clut-entries", type=int, default=256,
                   help="number of palette entries to read (default: 256)")


def build_parser():
    ap = argparse.ArgumentParser(
        prog="jagfx",
        description="Extract and hunt for Atari Jaguar graphics in ROM images.")
    ap.add_argument("--base", default="0",
                    help="CPU address the ROM's first byte maps to "
                         "(default: 0; cartridges are usually 0x800000). "
                         "Offsets written as @ADDR are resolved through this.")
    sub = ap.add_subparsers(dest="command")

    p = sub.add_parser("formats", help="list pixel formats and codecs")
    p.set_defaults(func=cmd_formats)

    p = sub.add_parser("info", help="summarise what lives where in a ROM")
    p.add_argument("rom")
    p.add_argument("--block", type=parse_int, default=0x1000,
                   help="analysis block size (default: 0x1000)")
    p.add_argument("-v", "--verbose", action="store_true",
                   help="print every block, not just transitions")
    p.set_defaults(func=cmd_info)

    p = sub.add_parser("map", help="render a whole ROM as one image to eyeball")
    p.add_argument("rom")
    p.add_argument("-o", "--out", default="map.png")
    p.add_argument("-f", "--format", default="cry16")
    p.add_argument("-w", "--width", type=parse_int, default=256)
    p.add_argument("--start", default="0")
    p.add_argument("--end")
    p.add_argument("--scale", type=int, default=1,
                   help="downscale factor for the single-image form")
    p.add_argument("--page-height", type=parse_int,
                   help="split into pages of this many rows")
    p.add_argument("--ruler", type=parse_int, nargs="?", const=0x1000,
                   help="overlay offset gridlines every N bytes")
    _add_clut_opts(p)
    p.set_defaults(func=cmd_map)

    p = sub.add_parser("extract", help="extract one image at a known offset")
    p.add_argument("rom")
    p.add_argument("offset")
    p.add_argument("-o", "--out", default="out.png")
    p.add_argument("-f", "--format", default="cry16")
    p.add_argument("-w", "--width", type=parse_int, required=True)
    p.add_argument("-H", "--height", type=parse_int)
    p.add_argument("--stride", type=parse_int,
                   help="bytes per row if rows are not tightly packed")
    p.add_argument("--scale", type=int, default=1)
    p.add_argument("--max-height", type=parse_int, default=2048)
    p.add_argument("-c", "--codec",
                   help="decompress at this offset before decoding pixels")
    p.add_argument("--codec-options", help="JSON dict of codec options")
    p.add_argument("--packed-size", type=parse_int,
                   help="limit how many packed bytes to feed the codec")
    p.add_argument("--unpack-limit", type=parse_int, default=1 << 21,
                   help="stop decompressing after this many bytes")
    _add_clut_opts(p)
    p.add_argument("--transparent",
                   help="palette index to render as transparent "
                        "(sprite sheets normally use 0)")
    p.add_argument("--alpha",
                   help="alpha map: comma separated RANGE[:ALPHA[:RRGGBB]] "
                        "items, e.g. 0,28-31:102:000000 for a knocked-out "
                        "background plus 40%% black shadows")
    p.add_argument("--indexed", action="store_true",
                   help="write a palette PNG holding the original "
                        "indices instead of RGB, with transparency in "
                        "tRNS (CLUT formats only)")
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("tiles", help="slice fixed-size tiles or sprite frames")
    p.add_argument("rom")
    p.add_argument("offset")
    p.add_argument("-o", "--out", default="tiles.png")
    p.add_argument("-f", "--format", default="pal8")
    p.add_argument("-w", "--width", type=parse_int, required=True)
    p.add_argument("-H", "--height", type=parse_int, required=True)
    p.add_argument("-n", "--count", type=parse_int)
    p.add_argument("--stride", type=parse_int,
                   help="bytes per tile if tiles are padded")
    p.add_argument("--sheet-width", type=parse_int,
                   help="treat the source as a bitmap this many pixels wide "
                        "and cut tiles out of it as a grid")
    p.add_argument("--skip", type=parse_int, default=0,
                   help="bytes to skip into the (unpacked) data before tile 0")
    p.add_argument("-c", "--codec",
                   help="decompress at this offset before cutting tiles")
    p.add_argument("--codec-options", help="JSON dict of codec options")
    p.add_argument("--packed-size", type=parse_int,
                   help="limit how many packed bytes to feed the codec")
    p.add_argument("--unpack-limit", type=parse_int, default=1 << 21,
                   help="stop decompressing after this many bytes")
    p.add_argument("--cols", type=parse_int)
    p.add_argument("--labels", action="store_true", help="caption each tile")
    p.add_argument("--split", help="write one PNG per tile into this directory")
    p.add_argument("--skip-blank", action="store_true",
                   help="with --split, do not write tiles that are a single "
                        "flat colour (empty cells in a sprite grid)")
    p.add_argument("--scale", type=int, default=1)
    _add_clut_opts(p)
    p.add_argument("--transparent",
                   help="palette index to render as transparent "
                        "(sprite sheets normally use 0)")
    p.add_argument("--alpha",
                   help="alpha map: comma separated RANGE[:ALPHA[:RRGGBB]] "
                        "items, e.g. 0,28-31:102:000000 for a knocked-out "
                        "background plus 40%% black shadows")
    p.add_argument("--indexed", action="store_true",
                   help="write a palette PNG holding the original "
                        "indices instead of RGB, with transparency in "
                        "tRNS (CLUT formats only)")
    p.set_defaults(func=cmd_tiles)

    p = sub.add_parser("bookmarks", help="read a JagView bookmarks.txt")
    p.add_argument("rom", nargs="?")
    p.add_argument("-F", "--file", default="bookmarks.txt")
    p.add_argument("-o", "--out", help="directory to extract into")
    p.add_argument("--filter", help="only bookmarks whose name contains this")
    p.add_argument("-H", "--height", type=parse_int, default=240,
                   help="rows to extract per bookmark (default: 240)")
    _add_clut_opts(p)
    p.set_defaults(func=cmd_bookmarks)

    p = sub.add_parser("scan", help="hunt for bitmap data automatically")
    p.add_argument("rom")
    p.add_argument("--start", default="0")
    p.add_argument("--end")
    p.add_argument("--window", type=parse_int, default=0x1000)
    p.add_argument("--step", type=parse_int)
    p.add_argument("--min-stride", type=parse_int, default=8)
    p.add_argument("--max-stride", type=parse_int, default=1024)
    p.add_argument("--min-score", type=float, default=0.10)
    p.add_argument("--min-prominence", type=float, default=1.8)
    p.add_argument("--min-size", type=parse_int, default=0x800)
    p.add_argument("--gap", type=parse_int, default=0)
    p.add_argument("--min-width", type=parse_int, default=8)
    p.add_argument("--max-width", type=parse_int, default=1024)
    p.add_argument("-f", "--format", default="pal8")
    p.add_argument("--formats", help="comma separated formats to report widths for")
    p.add_argument("--refine", action="store_true",
                   help="re-detect stride and grow each region to its edges")
    p.add_argument("--limit", type=parse_int)
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--carve", help="write every hit as a PNG into this directory")
    p.add_argument("--bookmarks",
                   help="write the hits as a JagView-compatible bookmarks.txt")
    p.add_argument("--max-height", type=parse_int, default=1024)
    _add_clut_opts(p)
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("widths", help="guess the row width at a given offset")
    p.add_argument("rom")
    p.add_argument("offset")
    p.add_argument("--size", type=parse_int, default=0x4000)
    p.add_argument("--min-stride", type=parse_int, default=4)
    p.add_argument("--max-stride", type=parse_int, default=1024)
    p.add_argument("--top", type=parse_int, default=8)
    p.add_argument("--harmonics", action="store_true",
                   help="do not collapse multiples onto the smallest stride")
    p.add_argument("--formats", default="pal4,pal8,cry16,rgb16")
    p.add_argument("--preview", help="write a side-by-side PNG of each guess")
    p.add_argument("--preview-height", type=parse_int, default=200)
    _add_clut_opts(p)
    p.set_defaults(func=cmd_widths)

    p = sub.add_parser("clut", help="find or dump palettes")
    p.add_argument("rom")
    p.add_argument("--offset", help="dump the palette at this offset")
    p.add_argument("--start", default="0")
    p.add_argument("--end")
    p.add_argument("-f", "--format", default="cry16")
    p.add_argument("--entries", type=parse_int, default=256)
    p.add_argument("--step", type=parse_int, default=2)
    p.add_argument("--min-score", type=float, default=0.55)
    p.add_argument("--limit", type=parse_int, default=40)
    p.add_argument("-o", "--out",
                   help="write the palette here; the extension picks the "
                        "format - .txt Paint.NET, .pal JASC, .gpl GIMP, "
                        ".png swatch grid")
    p.add_argument("--transparent",
                   help="index to write with alpha 00 (.txt only)")
    p.add_argument("--dump", help="directory for every candidate palette")
    p.add_argument("--dump-ext", default=".png",
                   help="extension, and so format, for --dump (default: .png)")
    p.set_defaults(func=cmd_clut)

    p = sub.add_parser("matchclut",
                       help="find the palette that best fits indexed pixels")
    p.add_argument("rom")
    p.add_argument("--data", help="indexed pixel data from a file")
    p.add_argument("--offset", default="0",
                   help="take the pixels from the ROM at this offset instead")
    p.add_argument("--size", type=parse_int)
    p.add_argument("-c", "--codec", default="none",
                   help="decompress the ROM slice with this codec first")
    p.add_argument("--options", help="JSON dict of codec options")
    p.add_argument("--limit", type=parse_int, default=1 << 20)
    p.add_argument("-w", "--width", type=parse_int, default=320,
                   help="row width of the pixel data (default: 320)")
    p.add_argument("--bpp", type=int, default=8, choices=(4, 8))
    p.add_argument("--start", default="0", help="first palette offset to try")
    p.add_argument("--end")
    p.add_argument("--step", type=parse_int, default=2)
    p.add_argument("-f", "--format", default="cry16",
                   help="pixel format of the CLUT entries (default: cry16)")
    p.add_argument("--entries", type=parse_int, default=256)
    p.add_argument("--top", type=parse_int, default=10)
    p.add_argument("--preview", help="render the pixels with each candidate")
    p.add_argument("--max-height", type=parse_int, default=512)
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_matchclut)

    p = sub.add_parser("findcodec",
                       help="work out how a blob is compressed by trying everything")
    p.add_argument("rom")
    p.add_argument("offset")
    p.add_argument("--size", type=parse_int)
    p.add_argument("--skip", help="comma separated header sizes to try (default: 0)")
    p.add_argument("--limit", type=parse_int, default=1 << 20)
    p.add_argument("--min-size", type=parse_int, default=1024)
    p.add_argument("--top", type=parse_int, default=10)
    p.add_argument("--no-pictures", action="store_true",
                   help="rank by generic plausibility instead of row structure")
    p.add_argument("-o", "--out", help="write the best result here")
    p.add_argument("--preview", help="render the top results as a PNG")
    p.add_argument("--preview-count", type=parse_int, default=6)
    p.add_argument("-f", "--format", default="pal8")
    p.add_argument("-w", "--width", type=parse_int,
                   help="force a width instead of using the detected stride")
    p.add_argument("--max-height", type=parse_int, default=512)
    _add_clut_opts(p)
    p.set_defaults(func=cmd_findcodec)

    p = sub.add_parser("streams",
                       help="sweep a ROM for packed blobs a codec can decode")
    p.add_argument("rom")
    p.add_argument("--start", default="0")
    p.add_argument("--end")
    p.add_argument("-c", "--codec", default="lz-bits")
    p.add_argument("--options", help="JSON dict of codec options")
    p.add_argument("--min-output", type=parse_int, default=0x2000,
                   help="ignore offsets that unpack to less than this")
    p.add_argument("--limit", type=parse_int, default=1 << 20)
    p.add_argument("--step", type=parse_int, default=1)
    p.add_argument("--align", type=parse_int, default=1,
                   help="only try offsets that are a multiple of this "
                        "(packed blobs are usually phrase aligned, so 8)")
    p.add_argument("--strict", type=float, default=0.8,
                   help="reject a ring-buffer start when more than this "
                        "fraction of its early matches read unwritten ring "
                        "bytes (0 disables the check)")
    p.add_argument("-o", "--out", help="unpack every hit into this directory")
    p.add_argument("-f", "--format", default="pal8")
    p.add_argument("-w", "--width", type=parse_int)
    p.add_argument("--quiet", action="store_true")
    _add_clut_opts(p)
    p.add_argument("--transparent",
                   help="palette index to render as transparent "
                        "(sprite sheets normally use 0)")
    p.add_argument("--alpha",
                   help="alpha map: comma separated RANGE[:ALPHA[:RRGGBB]] "
                        "items, e.g. 0,28-31:102:000000 for a knocked-out "
                        "background plus 40%% black shadows")
    p.add_argument("--indexed", action="store_true",
                   help="write a palette PNG holding the original "
                        "indices instead of RGB, with transparency in "
                        "tRNS (CLUT formats only)")
    p.set_defaults(func=cmd_streams)

    p = sub.add_parser("ptrtable", help="find tables of ROM pointers")
    p.add_argument("rom")
    p.add_argument("--start", default="0")
    p.add_argument("--end")
    p.add_argument("--lo", help="lowest plausible pointer value")
    p.add_argument("--hi", help="highest plausible pointer value")
    p.add_argument("--min-entries", type=parse_int, default=6)
    p.add_argument("--stride", type=parse_int, default=4)
    p.add_argument("--unsorted", action="store_true",
                   help="do not require entries to increase")
    p.add_argument("--limit", type=parse_int, default=60)
    p.add_argument("--show", type=parse_int, default=0,
                   help="also print this many entries of each table")
    p.set_defaults(func=cmd_ptrtable)

    p = sub.add_parser("unpack", help="decompress a blob, or work out how")
    p.add_argument("rom")
    p.add_argument("offset")
    p.add_argument("--size", type=parse_int)
    p.add_argument("-c", "--codec", default="auto")
    p.add_argument("--options", help="JSON dict of codec options")
    p.add_argument("--skip", type=parse_int, default=0,
                   help="header bytes to skip before the packed stream")
    p.add_argument("--limit", type=parse_int, default=1 << 20,
                   help="stop after this many output bytes")
    p.add_argument("--top", type=parse_int, default=10)
    p.add_argument("-o", "--out", help="write the decompressed bytes here")
    p.add_argument("--preview", help="also render the result as a PNG")
    p.add_argument("-f", "--format", default="pal8")
    p.add_argument("-w", "--width", type=parse_int, default=320)
    p.add_argument("--max-height", type=parse_int, default=512)
    _add_clut_opts(p)
    p.add_argument("--transparent",
                   help="palette index to render as transparent "
                        "(sprite sheets normally use 0)")
    p.add_argument("--alpha",
                   help="alpha map: comma separated RANGE[:ALPHA[:RRGGBB]] "
                        "items, e.g. 0,28-31:102:000000 for a knocked-out "
                        "background plus 40%% black shadows")
    p.add_argument("--indexed", action="store_true",
                   help="write a palette PNG holding the original "
                        "indices instead of RGB, with transparency in "
                        "tRNS (CLUT formats only)")
    p.set_defaults(func=cmd_unpack)

    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    if not getattr(args, "command", None):
        ap.print_help()
        return 1
    return args.func(args)
