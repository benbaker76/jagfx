"""Decompressors for packed ROM data, plus a brute-force identifier.

Jaguar carts have no standard compression: each studio rolled its own, almost
always some flavour of LZSS or RLE small enough to fit in a GPU routine.  So
rather than hard-coding one game's scheme, this module offers a parameterised
family of codecs and an `identify` sweep that tries them all and ranks the
results by how much they look like real data.
"""

import math
import zlib

# --------------------------------------------------------------------------
# bit / byte readers
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# RLE family
# --------------------------------------------------------------------------

def packbits(data, limit=None):
    """Apple/TIFF PackBits: signed count byte, negative means a run."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n and (limit is None or len(out) < limit):
        c = data[i]
        i += 1
        if c < 128:
            out += data[i:i + c + 1]
            i += c + 1
        elif c > 128:
            if i >= n:
                break
            out += bytes([data[i]]) * (257 - c)
            i += 1
        else:
            break
    return bytes(out)


def rle_byte(data, limit=None, run_flag_high=True, count_bias=1, literal_bias=1):
    """Count-byte RLE: top bit selects run vs literal block."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n and (limit is None or len(out) < limit):
        c = data[i]
        i += 1
        is_run = bool(c & 0x80) == run_flag_high
        count = c & 0x7F
        if is_run:
            if i >= n:
                break
            out += bytes([data[i]]) * (count + count_bias)
            i += 1
        else:
            take = count + literal_bias
            out += data[i:i + take]
            i += take
    return bytes(out)


def rle_word(data, limit=None):
    """16-bit RLE: count word then value word (big endian)."""
    out = bytearray()
    i = 0
    n = len(data)
    while i + 3 < n and (limit is None or len(out) < limit):
        count = (data[i] << 8) | data[i + 1]
        if count == 0:
            break
        i += 2
        if count & 0x8000:
            out += data[i:i + (count & 0x7FFF) * 2]
            i += (count & 0x7FFF) * 2
        else:
            out += data[i:i + 2] * count
            i += 2
    return bytes(out)


# --------------------------------------------------------------------------
# LZSS family
# --------------------------------------------------------------------------

def lzss_ring(data, limit=None, window=4096, len_bits=4, min_match=3,
              fill=0x00, flag_msb=False, literal_is_1=True,
              offset_layout="lo8_hi4"):
    """Okumura-style LZSS with an explicit ring buffer.

    `offset_layout` describes how the two match bytes pack the ring position
    and the length:

    ``lo8_hi4``  b0 = offset low 8, b1 high nibble = offset high 4, low = len
    ``hi4_lo8``  b0 high nibble = offset high 4, b0 low = len, b1 = offset low
    ``be12``     12-bit offset in the top of a big-endian pair, len in the rest
    """
    out = bytearray()
    ring = bytearray([fill]) * window
    rpos = window - min_match - (1 << len_bits) + 1
    if rpos < 0:
        rpos = 0
    i = 0
    n = len(data)
    len_mask = (1 << len_bits) - 1
    while i < n and (limit is None or len(out) < limit):
        flags = data[i]
        i += 1
        for b in range(8):
            if i >= n or (limit is not None and len(out) >= limit):
                break
            bit = (flags >> (7 - b)) & 1 if flag_msb else (flags >> b) & 1
            if bool(bit) == literal_is_1:
                c = data[i]
                i += 1
                out.append(c)
                ring[rpos] = c
                rpos = (rpos + 1) % window
            else:
                if i + 1 >= n:
                    i = n
                    break
                b0, b1 = data[i], data[i + 1]
                i += 2
                if offset_layout == "lo8_hi4":
                    off = b0 | ((b1 >> len_bits) << 8)
                    ln = (b1 & len_mask) + min_match
                elif offset_layout == "hi4_lo8":
                    off = b1 | ((b0 >> len_bits) << 8)
                    ln = (b0 & len_mask) + min_match
                else:  # be12
                    v = (b0 << 8) | b1
                    off = v >> len_bits
                    ln = (v & len_mask) + min_match
                off %= window
                for k in range(ln):
                    c = ring[(off + k) % window]
                    out.append(c)
                    ring[rpos] = c
                    rpos = (rpos + 1) % window
    return bytes(out)


def lzss_relative(data, limit=None, len_bits=4, min_match=3, flag_msb=True,
                  literal_is_1=True, big_endian=True, offset_first=True):
    """LZSS where the match offset counts backwards from the current output
    position - the variant most hand-written 68000 depackers use."""
    out = bytearray()
    i = 0
    n = len(data)
    len_mask = (1 << len_bits) - 1
    while i < n and (limit is None or len(out) < limit):
        flags = data[i]
        i += 1
        for b in range(8):
            if i >= n or (limit is not None and len(out) >= limit):
                break
            bit = (flags >> (7 - b)) & 1 if flag_msb else (flags >> b) & 1
            if bool(bit) == literal_is_1:
                out.append(data[i])
                i += 1
            else:
                if i + 1 >= n:
                    i = n
                    break
                v = ((data[i] << 8) | data[i + 1]) if big_endian else \
                    ((data[i + 1] << 8) | data[i])
                i += 2
                if offset_first:
                    off = v >> len_bits
                    ln = (v & len_mask) + min_match
                else:
                    off = v & ((1 << (16 - len_bits)) - 1)
                    ln = (v >> (16 - len_bits)) + min_match
                if off == 0 or off > len(out):
                    return bytes(out)
                src = len(out) - off
                for k in range(ln):
                    out.append(out[src + k])
    return bytes(out)


def _bit_string(data, msb_first=True, word=1):
    """Render bytes as a '0'/'1' string so bit fields can be sliced.

    Python's big-int conversion does this at C speed, which makes bit-oriented
    depacking roughly twenty times faster than shifting a byte at a time.
    """
    if word == 1:
        bits = bin(int.from_bytes(bytes(data), "big"))[2:].zfill(len(data) * 8)
        return bits if msb_first else "".join(
            bits[i:i + 8][::-1] for i in range(0, len(bits), 8))
    chunks = []
    for i in range(0, len(data), word):
        chunk = bytes(data[i:i + word]).ljust(word, b"\0")
        v = bin(int.from_bytes(chunk, "big"))[2:].zfill(word * 8)
        chunks.append(v if msb_first else v[::-1])
    return "".join(chunks)


def lz_bitstream(data, limit=None, msb_first=True, word=1, literal_is_1=True,
                 off_bits=13, len_bits=4, min_match=3, lit_bits=8,
                 offset_first=True, window=8192, ring_start=1,
                 stop_on_zero=True, strict=None, report=None):
    """Bit-oriented LZ77/LZSS: one flag bit, then a literal or a back reference.

    This is the shape almost every hand-rolled Jaguar depacker takes, because
    the GPU shifts bits cheaply.  Two addressing modes are supported, and
    getting the choice wrong is subtle - both consume the bitstream
    identically, so the output comes out the right *length* either way and
    only the copied bytes are wrong:

    ``window=0``
        The offset is a back-distance from the current output position.

    ``window=N``
        Classic LZSS.  Output is mirrored into an N-byte ring buffer as it is
        produced, and the offset is an *absolute index into that ring*, not a
        distance.  `ring_start` is the initial write position.  With
        `stop_on_zero`, an offset of 0 terminates the stream.

    The defaults describe the scheme Sensible Soccer's `.lzj` graphics use:
    8 KB ring, 13-bit absolute offset, 4-bit length biased by 3, literals
    flagged with a 1 bit, MSB first.  `jagfx findcodec` searches the parameter
    space when a ROM uses something else.
    """
    if limit is not None:
        # Every output byte costs at least one flag bit plus eight literal
        # bits, so 1.2x the output limit (plus slack for one final token) is
        # always enough input.  Converting only that much keeps a sweep over a
        # whole ROM from re-encoding the entire tail at every offset.
        need = int(limit * 1.2) + 16
        if need < len(data):
            data = data[:need]
    bs = _bit_string(data, msb_first, word)
    n = len(bs)
    out = bytearray()
    append = out.append
    p = 0
    lit = "1" if literal_is_1 else "0"
    token = off_bits + len_bits

    ring = bytearray(window) if window else None
    mask = window - 1 if window and not (window & (window - 1)) else 0
    wpos = ring_start % window if window else 0
    wrapped = False
    matches = odd = 0

    while p + 1 + lit_bits <= n and (limit is None or len(out) < limit):
        if bs[p] == lit:
            p += 1
            c = int(bs[p:p + lit_bits], 2)
            p += lit_bits
            append(c)
            if ring is not None:
                ring[wpos] = c
                wpos = (wpos + 1) & mask if mask else (wpos + 1) % window
                if wpos == 0:
                    wrapped = True
            continue
        p += 1
        if p + token > n:
            break
        if offset_first:
            off = int(bs[p:p + off_bits], 2)
            ln = int(bs[p + off_bits:p + token], 2) + min_match
        else:
            ln = int(bs[p:p + len_bits], 2) + min_match
            off = int(bs[p + len_bits:p + token], 2)
        p += token
        if ring is not None:
            if off == 0 and stop_on_zero:
                break
            if strict is not None and not wrapped:
                # A match reaching past the ring write position is reading
                # bytes that have never been written.  Compressors do emit
                # these to spell out runs of the ring's fill value, so it is
                # not an error - but at a *wrong* start offset nearly every
                # match looks like this, which makes the rate a cheap way to
                # reject bogus stream positions during a sweep.
                matches += 1
                if off + ln - 1 >= wpos:
                    odd += 1
                if matches >= 16 and odd > matches * strict:
                    break
            for _ in range(ln):
                c = ring[off]
                append(c)
                ring[wpos] = c
                if mask:
                    wpos = (wpos + 1) & mask
                    off = (off + 1) & mask
                else:
                    wpos = (wpos + 1) % window
                    off = (off + 1) % window
                if wpos == 0:
                    wrapped = True
        else:
            if off == 0 or off > len(out):
                break
            src = len(out) - off
            for k in range(ln):
                append(out[src + k])
    if report is not None:
        report["consumed"] = (p + 7) // 8
    return bytes(out)


def zlib_raw(data, limit=None):
    try:
        return zlib.decompress(data)
    except zlib.error:
        try:
            return zlib.decompressobj(-15).decompress(data)
        except zlib.error:
            return b""


# --------------------------------------------------------------------------
# registry
# --------------------------------------------------------------------------

CODECS = {
    "packbits": packbits,
    "rle": rle_byte,
    "rle-word": rle_word,
    "lzss": lzss_ring,
    "lzss-rel": lzss_relative,
    "lz-bits": lz_bitstream,
    "zlib": zlib_raw,
    "none": lambda data, limit=None, **kw: data[:limit] if limit else data,
}


def decompress(name, data, limit=None, **kwargs):
    if name not in CODECS:
        raise KeyError("unknown codec %r; known: %s"
                       % (name, ", ".join(sorted(CODECS))))
    return CODECS[name](data, limit=limit, **kwargs)


# --------------------------------------------------------------------------
# brute-force identification
# --------------------------------------------------------------------------

def _variants():
    """Every codec configuration `identify` will try."""
    out = [("packbits", {}), ("rle-word", {}), ("zlib", {})]
    for high in (True, False):
        for cb in (1, 2, 3):
            out.append(("rle", {"run_flag_high": high, "count_bias": cb}))
    for layout in ("lo8_hi4", "hi4_lo8", "be12"):
        for msb in (False, True):
            for lit1 in (True, False):
                for fill in (0x00, 0x20):
                    out.append(("lzss", {"offset_layout": layout,
                                         "flag_msb": msb,
                                         "literal_is_1": lit1,
                                         "fill": fill}))
    for msb in (True, False):
        for lit1 in (True, False):
            for be in (True, False):
                for offfirst in (True, False):
                    for mm in (2, 3):
                        out.append(("lzss-rel", {"flag_msb": msb,
                                                 "literal_is_1": lit1,
                                                 "big_endian": be,
                                                 "offset_first": offfirst,
                                                 "min_match": mm}))
    for msb in (True, False):
        for lit1 in (True, False):
            for ob in (8, 10, 11, 12, 13, 14, 16):
                for lb in (3, 4, 5, 6):
                    for mm in (1, 2, 3):
                        # Ring-buffer and back-distance addressing consume the
                        # bitstream identically and so give identically sized
                        # output; only the copied bytes differ.  Both have to
                        # be tried or the wrong one silently looks right.
                        for win in (1 << ob, 0):
                            out.append(("lz-bits",
                                        {"msb_first": msb, "word": 1,
                                         "literal_is_1": lit1, "off_bits": ob,
                                         "len_bits": lb, "min_match": mm,
                                         "window": win}))
    return out


def _match_ratio(data, stride, length):
    if length <= 64 or stride + length > len(data):
        return 0.0
    x = int.from_bytes(data[:length], "big") ^ \
        int.from_bytes(data[stride:stride + length], "big")
    return x.to_bytes(length, "big").count(0) / length


def image_likeness(blob, min_stride=8, max_stride=768, sample=20000):
    """Peak row-stride self-similarity in a blob, as (score, stride).

    Real bitmap data repeats vertically at exactly one stride - its row width.
    """
    if len(blob) < 2048:
        return 0.0, 0
    view = blob[:sample + max_stride]
    length = min(sample, len(view) - max_stride)
    if length <= 64:
        length = max(64, len(view) // 2)
    best, best_stride = 0.0, 0
    for s in range(min_stride, max_stride + 1, 2):
        r = _match_ratio(view, s, length)
        if r > best:
            best, best_stride = r, s
    return best, best_stride


def _entropy(blob, sample=65536):
    view = blob[:sample]
    if not view:
        return 8.0
    counts = [0] * 256
    for b in view:
        counts[b] += 1
    n = len(view)
    h = 0.0
    for c in counts:
        if c:
            p = c / n
            h -= p * math.log2(p)
    return h


def picture_score(blob, min_stride=8, max_stride=768, sample=20000):
    """How much a blob looks like decoded artwork rather than decoded noise.

    Three things have to hold at once.  The bytes must repeat at some row
    stride; that stride should divide the blob evenly, because a full bitmap is
    width x height bytes; and the byte distribution must *not* be uniform - a
    depacker fed the wrong parameters happily chews through its input and emits
    something that uses all 256 values evenly, which is the giveaway.  Flat
    output is rejected outright, since a solid block of one byte trivially
    repeats at every stride.

    Returns (score, stride).
    """
    if len(blob) < 2048:
        return 0.0, 0
    counts = [0] * 256
    view = blob[:65536]
    for b in view:
        counts[b] += 1
    if max(counts) / len(view) > 0.9:
        return 0.0, 0

    window = blob[:sample + max_stride]
    length = min(sample, len(window) - max_stride)
    if length <= 64:
        length = max(64, len(window) // 2)
    total = len(blob)
    best, best_stride = 0.0, 0
    for s in range(min_stride, max_stride + 1, 2):
        r = _match_ratio(window, s, length)
        if total % s:
            r *= 0.6
        if r > best:
            best, best_stride = r, s
    if best <= 0:
        return 0.0, 0
    return best * max(0.0, 1.0 - _entropy(blob) / 8.0), best_stride


def plausibility(blob, src_len):
    """Score how much a decompression result looks like real ROM data.

    Rewards expansion, penalises degenerate output (all one byte, or a short
    result that means the decoder desynchronised immediately).
    """
    if len(blob) < max(64, src_len // 4):
        return 0.0
    counts = [0] * 256
    for b in blob[:65536]:
        counts[b] += 1
    n = min(len(blob), 65536)
    top = max(counts) / n
    uniq = sum(1 for c in counts if c)
    if top > 0.97:
        return 0.0
    ratio = len(blob) / max(1, src_len)
    # A believable packer expands somewhere between 1.1x and 8x.
    ratio_score = 1.0 if 1.1 <= ratio <= 8.0 else max(0.0, 1.0 - abs(ratio - 2) / 8)
    variety = min(1.0, uniq / 64)
    return ratio_score * variety * (1.0 - top)


def identify(data, limit=1 << 20, top=10, skip=(0, 2, 4, 6, 8), pictures=True,
             min_size=1024):
    """Try every codec variant at several start offsets and rank the results.

    `skip` covers blobs that begin with a small header such as an uncompressed
    size, which is very common.  With `pictures` set, candidates are ranked by
    how strongly the output repeats at a fixed row stride, which is a far
    better signal than output length alone when hunting for graphics.
    """
    results = []
    for off in skip:
        chunk = data[off:]
        if len(chunk) < 32:
            continue
        for name, kw in _variants():
            try:
                blob = decompress(name, chunk, limit=limit, **kw)
            except Exception:
                continue
            if len(blob) < min_size:
                continue
            score = plausibility(blob, len(chunk))
            stride = 0
            if pictures:
                # Row structure alone would crown any decoder that emits a long
                # run of one byte, so temper it with the variety term: a real
                # picture repeats *and* uses more than a couple of values.
                pic, stride = picture_score(blob)
                score = pic if pic > 0 else score * 0.001
            if score > 0:
                results.append({"codec": name, "options": kw, "skip": off,
                                "score": score, "size": len(blob),
                                "stride": stride, "output": blob})
    results.sort(key=lambda r: -r["score"])
    # Keep the search honest: identical output from different parameters is
    # reported once, under the first (simplest) configuration that found it.
    seen, unique = set(), []
    for r in results:
        key = (r["size"], hash(r["output"][:4096]))
        if key in seen:
            continue
        seen.add(key)
        unique.append(r)
        if len(unique) >= top:
            break
    return unique


def find_streams(data, start=0, end=None, codec="lz-bits", options=None,
                 min_output=4096, limit=1 << 20, step=1, align=1,
                 strict=0.8, progress=None):
    """Sweep a range looking for offsets where `codec` decodes a lot of data.

    Packed blobs have no magic number, so the way to find them is to try
    depacking everywhere and keep the offsets that produce a long, coherent
    result.  Streams are reported non-overlapping: once one decodes, the sweep
    resumes after the bytes it consumed.
    """
    if end is None:
        end = len(data)
    options = dict(options or {})
    hits = []
    probe = min(limit, max(4096, min_output // 4))
    off = start - (start % align) if align > 1 else start
    while off < end:
        if progress:
            progress(off, end)
        # Cheap probe first: a wrong start position desynchronises within a few
        # tokens, so only offsets that survive a short decode are worth the
        # cost of a full one.
        probe_opts = dict(options)
        if strict is not None and codec == "lz-bits" \
                and probe_opts.get("window", 8192):
            probe_opts["strict"] = strict
        if len(decompress(codec, data[off:end], limit=probe, **probe_opts)) < probe:
            off += step * align if align > 1 else step
            continue
        report = {}
        blob = decompress(codec, data[off:end], limit=limit,
                          **dict(options, report=report))
        if len(blob) >= min_output:
            pic, stride = picture_score(blob)
            consumed = report.get("consumed", len(blob) // 4)
            hits.append({"offset": off, "size": len(blob), "score": pic,
                         "stride": stride, "consumed": consumed})
            # Resume just past the bytes this stream actually used, so blobs
            # packed back to back are all found rather than swallowed.
            step_on = max(align, consumed - (consumed % align) if align > 1
                          else consumed)
            off += step_on
        else:
            off += step * align if align > 1 else step
    return hits
