"""Atari Jaguar CRY (Cyan-Red-Intensity) colour space.

A CRY pixel is 16 bits, big-endian::

    bit 15..12  Cyan   (4 bits)
    bit 11..8   Red    (4 bits)
    bit  7..0   Intensity / luminance (8 bits)

The high byte indexes a 256-entry chroma table giving the fully-lit R/G/B of
that hue; the low byte scales it.  The tables below were lifted verbatim from
JagView 1.0 so that output matches it byte for byte (they are the standard
Atari tables published in the Jaguar developer docs).
"""

_CRY_R = bytes.fromhex(
    "000000000000000000000000000000002222222222222222222222222222130044444444"
    "4444444444444444402b150066666666666666666666665f472f17008787878787878787"
    "878787684e341a00a9a9a9a9a9a9a9a9a9aa8d7155381c00cbcbcbcbcbcbcbcbcbcb997a"
    "5b3d1e00edededededededede6c5a48362412000fffffffffffffffff7d6b59473523111"
    "ffffffffffffffffffebccad8f705133ffffffffffffffffffffe3c6aa8d7155ffffffff"
    "fffffffffffff9dfc5ab9177fffffffffffffffffffffff8e0c8b199ffffffffffffffff"
    "fffffffffce6d0bbfffffffffffffffffffffffffffff0ddffffffffffffffffffffffff"
    "ffffffff"
)

_CRY_G = bytes.fromhex(
    "00112233445566778899aabbccddeeff001326394d6073869aadc0d3e7faffff00152b40"
    "566b8196acc1d7ecffffffff00172f475f778ea6bed6eeffffffffff001a344e68829cb6"
    "d0eaffffffffffff001c3855718daac6e2ffffffffffffff001e3d5b8599b7d6f4ffffff"
    "ffffffff0020416283a4c5e6ffffffffffffffff0020416283a4c5e6ffffffffffffffff"
    "001e3d5b8599b7d6f4ffffffffffffff001c3855718daac6e2ffffffffffffff001a344e"
    "68829cb6d0eaffffffffffff00172f475f778ea6bed6eeffffffffff00152b40566b8196"
    "acc1d7ecffffffff001326394d6073869aadc0d3e7faffff00112233445566778899aabb"
    "ccddeeff"
)

_CRY_B = bytes.fromhex(
    "fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff0ddffffffff"
    "fffffffffffffffffce6d0bbfffffffffffffffffffffff8e0c8b199ffffffffffffffff"
    "fffff9dfc5ab9177ffffffffffffffffffffe3c6aa8d7155ffffffffffffffffffebccad"
    "8f705133fffffffffffffffff7d6b59473523111edededededededede6c5a48362412000"
    "cbcbcbcbcbcbcbcbcbcb997a5b3d1e00a9a9a9a9a9a9a9a9a9aa8d7155381c0087878787"
    "87878787878787684e341a0066666666666666666666665f472f17004444444444444444"
    "44444444402b150022222222222222222222222222221300000000000000000000000000"
    "00000000"
)


CRY_R, CRY_G, CRY_B = _CRY_R, _CRY_G, _CRY_B


def cry_to_rgb(chroma: int, intensity: int) -> tuple:
    """Convert one CRY pixel to an (r, g, b) triple."""
    return (
        _CRY_R[chroma] * intensity // 255,
        _CRY_G[chroma] * intensity // 255,
        _CRY_B[chroma] * intensity // 255,
    )
