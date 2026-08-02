"""Heuristics for finding graphics inside a ROM.

Nothing here knows anything about a particular game.  The core observation is
that bitmap data is *vertically self-similar*: if you know the row stride, the
byte at offset i tends to look like the byte at offset i + stride.  Sweeping
every plausible stride and keeping the one that maximises that similarity both
detects that a region is graphics and recovers its width.

Byte comparisons are done by XORing large integers and counting the resulting
zero bytes, which keeps the inner loop inside CPython's C code and makes a
full 2 MB sweep take a couple of seconds without needing numpy.
"""

import math
from collections import Counter

from . import formats


# --------------------------------------------------------------------------
# low level similarity
# --------------------------------------------------------------------------

def match_ratio(data, stride, length=None):
    """Fraction of bytes equal to the byte `stride` positions later."""
    if length is None:
        length = len(data) - stride
    if length <= 0:
        return 0.0
    a = data[:length]
    b = data[stride:stride + length]
    if len(b) < length:
        return 0.0
    x = int.from_bytes(a, "big") ^ int.from_bytes(b, "big")
    return x.to_bytes(length, "big").count(0) / length


def mean_abs_delta(data, stride, step=7):
    """Average |a - b| between bytes `stride` apart, over a subsample.

    Complements `match_ratio`: photographic data rarely repeats bytes exactly
    but still has small vertical differences.
    """
    n = len(data) - stride
    if n <= 0:
        return 255.0
    total = count = 0
    for i in range(0, n, step):
        d = data[i] - data[i + stride]
        total += d if d >= 0 else -d
        count += 1
    return total / max(1, count)


def entropy(data):
    if not data:
        return 0.0
    c = Counter(data)
    n = len(data)
    return -sum((v / n) * math.log2(v / n) for v in c.values())


# --------------------------------------------------------------------------
# stride / width detection
# --------------------------------------------------------------------------

def stride_profile(data, min_stride=4, max_stride=1024, sample=4096):
    """Score every stride in range; returns a list of (stride, score)."""
    window = data[:sample + max_stride]
    length = min(sample, len(window) - max_stride)
    if length <= 16:
        length = max(16, len(window) // 2)
    out = []
    for s in range(min_stride, max_stride + 1):
        if s + length > len(window):
            break
        out.append((s, match_ratio(window, s, length)))
    return out


def best_strides(data, min_stride=4, max_stride=1024, sample=4096, top=6,
                 fundamental=True):
    """Rank candidate row strides for a block of data.

    Returns a list of dicts with the stride, its raw score and `prominence`,
    the ratio of the score to the median score across all strides.  A stride
    only means something if it stands well clear of the background, so
    prominence is what callers should threshold on.
    """
    prof = stride_profile(data, min_stride, max_stride, sample)
    if not prof:
        return []
    scores = sorted(s for _, s in prof)
    median = scores[len(scores) // 2] or 1e-6
    ranked = sorted(prof, key=lambda t: -t[1])

    chosen = []
    for stride, score in ranked:
        if len(chosen) >= top:
            break
        # Collapse near-duplicates and harmonics onto the smallest stride that
        # explains the data: 640 always scores as well as 320.
        dup = False
        for c in chosen:
            if abs(stride - c["stride"]) <= 1:
                dup = True
                break
            if fundamental:
                lo, hi = min(stride, c["stride"]), max(stride, c["stride"])
                if lo and hi % lo == 0 and score <= c["score"] * 1.02:
                    dup = True
                    break
        if dup:
            continue
        chosen.append({
            "stride": stride,
            "score": score,
            "prominence": score / median,
        })
    return chosen


def widths_for_stride(stride, fmt):
    """Convert a byte stride into a pixel width for a given format."""
    bpp = formats.get(fmt).bpp if isinstance(fmt, str) else fmt.bpp
    bits = stride * 8
    if bits % bpp:
        return None
    return bits // bpp


# --------------------------------------------------------------------------
# region classification
# --------------------------------------------------------------------------

def classify(block):
    """Rough label for a block of ROM: blank, flat, code, audio, gfx, noise."""
    n = len(block)
    if n == 0:
        return "blank", {}
    zeros = block.count(0) / n
    ff = block.count(255) / n
    if zeros > 0.98 or ff > 0.98:
        return "blank", {"zeros": zeros}
    ent = entropy(block)
    uniq = len(set(block))
    adj = match_ratio(block, 1)
    delta1 = mean_abs_delta(block, 1)

    info = {"entropy": ent, "zeros": zeros, "unique": uniq,
            "adjacent": adj, "delta1": delta1}

    if uniq <= 4:
        return "flat", info
    if ent > 7.6 and adj < 0.02 and delta1 > 70:
        return "noise", info          # compressed or encrypted
    # 8-bit PCM: smooth waveform, so tiny consecutive deltas but high entropy.
    if delta1 < 18 and ent > 6.0:
        return "audio", info
    if ent < 7.0 and adj > 0.03:
        return "gfx", info
    return "data", info


def is_code_like(block):
    """Crude 68000 detector: look for a high density of common opcodes on
    even boundaries (rts/nop/jsr/bra/movem and friends)."""
    if len(block) < 64:
        return False
    common = {0x4E75, 0x4E71, 0x4EB9, 0x4EF9, 0x6000, 0x4E56, 0x4E5E,
              0x48E7, 0x4CDF, 0x2F08, 0x205F, 0x6100}
    hits = 0
    for i in range(0, len(block) - 1, 2):
        w = (block[i] << 8) | block[i + 1]
        if w in common:
            hits += 1
    return hits / (len(block) / 2) > 0.02


# --------------------------------------------------------------------------
# the sweep
# --------------------------------------------------------------------------

def sweep(rom, start=0, end=None, window=4096, step=None, min_stride=8,
          max_stride=1024, min_score=0.10, min_prominence=1.8, progress=None):
    """Walk the ROM looking for blocks with a strong row stride.

    Yields raw per-window findings; `merge` turns them into regions.
    """
    if end is None:
        end = len(rom)
    if step is None:
        step = window
    data = rom.data if hasattr(rom, "data") else rom
    off = start
    while off < end:
        block = data[off:min(off + window + max_stride, end)]
        if len(block) < min_stride * 4:
            break
        kind, info = classify(block[:window])
        if progress:
            progress(off, end)
        if kind in ("blank", "flat", "noise", "audio"):
            off += step
            continue
        cands = best_strides(block, min_stride, max_stride,
                             sample=min(window, len(block) - max_stride), top=3)
        if cands:
            best = cands[0]
            if best["score"] >= min_score and best["prominence"] >= min_prominence:
                yield {
                    "offset": off,
                    "window": window,
                    "stride": best["stride"],
                    "score": best["score"],
                    "prominence": best["prominence"],
                    "kind": kind,
                    "alts": cands[1:],
                    "info": info,
                }
        off += step


def merge(findings, gap=0):
    """Coalesce consecutive windows that agree on a stride into regions."""
    regions = []
    for f in findings:
        if regions:
            last = regions[-1]
            contiguous = f["offset"] <= last["offset"] + last["length"] + gap
            if contiguous and f["stride"] == last["stride"]:
                last["length"] = f["offset"] + f["window"] - last["offset"]
                last["score"] = max(last["score"], f["score"])
                last["windows"] += 1
                continue
        regions.append({
            "offset": f["offset"],
            "length": f["window"],
            "stride": f["stride"],
            "score": f["score"],
            "prominence": f["prominence"],
            "kind": f["kind"],
            "windows": 1,
        })
    return regions


def refine_region(rom, region, min_stride=8, max_stride=1024):
    """Re-run stride detection over a whole merged region for a better width,
    then walk outwards to find where the image actually starts and stops."""
    data = rom.data if hasattr(rom, "data") else rom
    off, length = region["offset"], region["length"]
    block = data[off:off + length + max_stride]
    cands = best_strides(block, min_stride, max_stride,
                         sample=min(16384, max(1024, length)), top=4)
    if cands:
        region = dict(region)
        region["stride"] = cands[0]["stride"]
        region["score"] = cands[0]["score"]
        region["prominence"] = cands[0]["prominence"]
        region["alts"] = cands[1:]
    stride = region["stride"]

    # Extend forwards and backwards while rows keep matching.
    def rows_match(a):
        return match_ratio(data[a:a + stride * 2], stride, stride) > 0.05

    lo = off
    while lo - stride >= 0 and rows_match(lo - stride):
        lo -= stride
    hi = off + length
    while hi + stride * 2 <= len(data) and rows_match(hi - stride):
        hi += stride
    region["offset"] = lo
    region["length"] = hi - lo
    return region


# --------------------------------------------------------------------------
# palette hunting
# --------------------------------------------------------------------------

def find_cluts(rom, start=0, end=None, entries=256, step=2, min_score=0.55):
    """Look for CLUT tables: runs of 16-bit values whose decoded colours vary
    smoothly and cover a decent spread of the colour space."""
    data = rom.data if hasattr(rom, "data") else rom
    if end is None:
        end = len(data)
    size = entries * 2
    out = []
    off = start
    while off + size <= end:
        blob = data[off:off + size]
        if blob.count(0) > size * 0.75:
            off += step
            continue
        words = [(blob[i] << 8) | blob[i + 1] for i in range(0, size, 2)]
        uniq = len(set(words))
        if uniq < entries * 0.4:
            off += step
            continue
        # Palettes are usually built from ramps, so consecutive entries differ
        # by a little, and the whole table rarely repeats a value.
        diffs = [abs(words[i + 1] - words[i]) for i in range(len(words) - 1)]
        smooth = sum(1 for d in diffs if d < 0x0900) / len(diffs)
        score = smooth * (uniq / entries)
        if score >= min_score:
            out.append({"offset": off, "entries": entries, "score": score,
                        "unique": uniq, "smooth": smooth})
            off += size
        else:
            off += step
    return out


# --------------------------------------------------------------------------
# pointer tables
# --------------------------------------------------------------------------

def find_pointer_tables(rom, lo=None, hi=None, min_entries=6, start=0, end=None,
                        stride=4, monotonic=True, align=2):
    """Find runs of big-endian 32-bit values that look like data pointers.

    Games almost always keep their graphics behind a table of addresses, so
    these runs are the quickest route from "there are pixels somewhere" to
    "here is every sprite in the game".
    """
    data = rom.data if hasattr(rom, "data") else rom
    n = len(data)
    if end is None:
        end = n
    if lo is None:
        lo = 0
    if hi is None:
        hi = n + (rom.base if hasattr(rom, "base") else 0)

    def u32(o):
        return (data[o] << 24) | (data[o + 1] << 16) | (data[o + 2] << 8) | data[o + 3]

    out = []
    i = start
    while i < end - 4:
        vals = []
        j = i
        while j <= end - 4:
            v = u32(j)
            if not (lo <= v < hi):
                break
            if monotonic and vals and v <= vals[-1]:
                break
            vals.append(v)
            j += stride
        if len(vals) >= min_entries:
            out.append({"offset": i, "count": len(vals), "values": vals})
            i = j
        else:
            i += align
    return out


# --------------------------------------------------------------------------
# fitting a palette to indexed data
# --------------------------------------------------------------------------

def match_clut(indexed, rom, start=0, end=None, step=2, fmt="cry16",
               entries=256, width=None, top=10, min_colours=16,
               pairs=150, baseline=12, progress=None):
    """Find the CLUT in a ROM that makes indexed pixel data look like a picture.

    Extracting 4/8bpp graphics usually leaves you holding the pixels but not
    the palette, and palettes carry no header to search for.  The way in is
    that a *correct* palette makes horizontally adjacent pixels much more
    similar in colour than two pixels picked at random - art is locally smooth.

    Both halves of that comparison matter.  Scoring on adjacent similarity
    alone just elects whichever table is closest to monochrome, since a
    palette that paints everything one colour makes every neighbour identical.
    So the score is a *ratio*: mean colour distance across adjacent pairs
    divided by the mean distance between independently drawn pixels.  A
    washed-out palette shrinks both and lands near 1.0; a correct one is far
    below it.  Lower is better.

    Returns a list of dicts sorted best first.
    """
    data = rom.data if hasattr(rom, "data") else rom
    if end is None:
        end = len(data)
    pf = formats.get(fmt)
    if pf.bpp != 16:
        raise ValueError("CLUT entries must be a 16-bit format, not %s" % fmt)
    table = pf.table()
    size = entries * 2

    if width is None:
        width = 320
    counts = Counter()
    rows = len(indexed) // width
    for y in range(0, rows, 2):
        row = indexed[y * width:(y + 1) * width]
        for x in range(len(row) - 1):
            a, b = row[x], row[x + 1]
            if a != b:
                counts[(a, b)] += 1
    common = counts.most_common(pairs)
    if not common:
        return []
    total = float(sum(c for _, c in common))
    edges = [(a, b, c / total) for (a, b), c in common]

    # Marginal distribution of the indices taking part in those edges; the
    # baseline draws two of them independently.
    marginal = Counter()
    for a, b, w in edges:
        marginal[a] += w / 2
        marginal[b] += w / 2
    hot = [i for i, _ in marginal.most_common(baseline)]
    hot_w = [marginal[i] for i in hot]
    wsum = sum(hot_w) or 1.0
    hot_w = [w / wsum for w in hot_w]

    lut = set(i for e in edges for i in e[:2]) | set(hot)
    lut = sorted(lut)

    out = []
    off = start
    while off + size <= end:
        if progress:
            progress(off, end)
        blob = data[off:off + size]
        col = {}
        for i in lut:
            col[i] = table[(blob[i * 2] << 8) | blob[i * 2 + 1]]
        if len(set(col.values())) < min_colours:
            off += step
            continue

        near = 0.0
        for a, b, w in edges:
            ca, cb = col[a], col[b]
            near += w * (abs(ca[0] - cb[0]) + abs(ca[1] - cb[1])
                         + abs(ca[2] - cb[2]))
        far = 0.0
        for i, wi in zip(hot, hot_w):
            ci = col[i]
            for j, wj in zip(hot, hot_w):
                cj = col[j]
                far += wi * wj * (abs(ci[0] - cj[0]) + abs(ci[1] - cj[1])
                                  + abs(ci[2] - cj[2]))
        if far < 8.0:            # palette too flat to mean anything
            off += step
            continue
        out.append({"offset": off, "cost": near / far, "spread": far,
                    "colours": len(set(col.values()))})
        off += step
    out.sort(key=lambda r: r["cost"])
    return out[:top]


# --------------------------------------------------------------------------
# telling 8bpp indices from 16bpp pixels
# --------------------------------------------------------------------------

def depth_hint(data, sample=1 << 16):
    """Guess whether a blob is one byte per pixel or two.

    In a 16-bit format the two bytes of a pixel mean different things - CRY
    splits into chroma and intensity, RGB into two halves of a packed word -
    so the bytes at even and odd positions have visibly different
    distributions.  In an 8-bit indexed image every byte is the same kind of
    thing, so the two distributions match.

    Returns a dict with the divergence (0 = identical, 1 = disjoint), the
    number of distinct byte values, and a suggested format name.  This
    settles a question that is otherwise very hard to eyeball: 8bpp data
    rendered as 16bpp still shows recognisable shapes at half the width,
    just with nonsense colours.
    """
    view = bytes(data[:sample])
    if len(view) < 64:
        return {"divergence": 1.0, "unique": 0, "suggest": None}
    hi = Counter(view[0::2])
    lo = Counter(view[1::2])
    nh = sum(hi.values()) or 1
    nl = sum(lo.values()) or 1
    keys = set(hi) | set(lo)
    divergence = sum(abs(hi.get(k, 0) / nh - lo.get(k, 0) / nl)
                     for k in keys) / 2
    unique = len(set(view))
    return {"divergence": divergence, "unique": unique,
            "suggest": "pal8" if divergence < 0.15 else "cry16"}


def best_row_stride(blob, min_stride=32, max_stride=1024, divides=True):
    """Pick a display row stride for a blob of pixel data.

    `best_strides` reports the strongest periodicity, which for a sheet of
    small sprites is often the sprite pitch rather than the row width - fine
    for detection, useless for rendering.  This prefers a stride that divides
    the blob evenly, since a complete bitmap is width x height bytes, and
    falls back to the strongest peak if none does.
    """
    cands = best_strides(blob, min_stride, max_stride,
                         sample=min(32768, len(blob)), top=12,
                         fundamental=False)
    if not cands:
        return None
    if divides:
        for c in cands:
            stride = c["stride"]
            if len(blob) % stride:
                continue
            # Reject absurd aspect ratios: a stride that implies an image ten
            # times taller than it is wide is the sprite pitch, not the row.
            rows = len(blob) // stride
            if rows > stride * 10:
                continue
            return stride
    return cands[0]["stride"]
