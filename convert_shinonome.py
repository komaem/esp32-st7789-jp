#!/usr/bin/env python3
"""Convert a Shinonome 16-dot BDF font into files an ESP32 can read.

Input : BDF file(s), e.g. the 16-dot Shinonome fonts (shnmk16.bdf etc.).
Output: font16.bin        -- one glyph per 32 bytes (16 rows x 2 bytes,
                           MSB first), stored in ascending codepoint
                           order
        font_index.bin  -- the sorted codepoints as uint16 LE; this
                           is the index the ESP32 uses. jpfont.py
                           binary-searches it in flash, so looking a
                           character up costs essentially no RAM --
                           important, because a JSON index loaded as a
                           dict would eat a large share of the ESP32's
                           small MicroPython heap at full-font scale.
        font_index.json -- same mapping in JSON, for PC-side tools
                           (verify_font.py) and human inspection only;
                           it does NOT need to be copied to the ESP32.

Why this shape: on the ESP32, jpfont.py seeks straight to
``index * 32`` in font16.bin, so the whole font never has to live in RAM.
That matches the approach discussed for ST7789 Japanese text: convert
on the PC first, then ship a fixed-size binary plus the licence file.

Encoding assumption (documented, not hidden):
  Shinonome BDF glyphs carry a JIS X 0208 code in ENCODING
  (for example, 0x2422 for 'a' in hiragana). This script converts that
  code to Unicode through EUC-JP, which the standard library can do
  without any extra dependency: a JIS 7-bit byte becomes an EUC-JP byte
  by adding 0x80 (so JIS 0x24 0x22 becomes EUC-JP 0xA4 0xA2, i.e. 'あ').
  ASCII codes (< 0x80) pass through as-is.
  A glyph whose code cannot be decoded is skipped and reported.

Full-font mode (the default, and what this project uses since
2026-11-14): every glyph in the BDF is written, so the font covers
JIS Level 1 and Level 2 kanji and the displayable character range is
not restricted. At 32 bytes per glyph the full font is only a few
hundred KB, which fits easily in this board's 16 MB flash, and
jpfont.py reads glyphs on demand so RAM use does not grow.

Subset mode still exists if a future project ever needs it: pass
--chars "text you actually want to display" and only those glyphs
are written.

Licence: Shinonome is distributed as public domain, but keep the
licence/readme file that came with the font next to font16.bin anyway --
especially if you ever distribute the firmware.

Usage (full font):
    python3 convert_shinonome.py shnm16.bdf --out font16.bin --index font_index.json
"""

import argparse
import json
import struct
import sys


def jis_to_char(code):
    """Convert one JIS X 0208 code (e.g. 0x2422) to a Unicode character."""
    if code < 0x80:
        return chr(code)
    row = (code >> 8) & 0xFF
    cell = code & 0xFF
    try:
        return bytes([row + 0x80, cell + 0x80]).decode("euc_jp")
    except (UnicodeDecodeError, ValueError):
        return None


def parse_bdf(path):
    """Yield (encoding, 16x16 glyph as 32 bytes) for each glyph in a BDF."""
    glyphs = []
    encoding = None
    bbx = None
    bitmap = []
    in_bitmap = False
    # The font's bounding box gives the em cell: its top edge sits
    # (height + yoff) above the baseline. Shinonome 16-dot:
    # FONTBOUNDINGBOX 16 16 0 -2, i.e. ascent 14 / descent 2.
    # Glyph rows must be placed against THIS origin -- placing them
    # against the canvas bottom instead shifts every glyph down by
    # the descent and clips its bottom rows (the bug fixed
    # 2026-11-16: kanji lost their bottom ~2 dots on the device).
    ascent = 16
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.strip()
            if line.startswith("FONTBOUNDINGBOX"):
                parts = line.split()
                try:
                    ascent = int(parts[2]) + int(parts[4])
                except (IndexError, ValueError):
                    pass
            elif line.startswith("ENCODING"):
                try:
                    encoding = int(line.split()[1])
                except (IndexError, ValueError):
                    encoding = None
            elif line.startswith("BBX"):
                parts = line.split()
                try:
                    bbx = tuple(int(p) for p in parts[1:5])  # w, h, xoff, yoff
                except ValueError:
                    bbx = None
            elif line == "BITMAP":
                bitmap = []
                in_bitmap = True
            elif line == "ENDCHAR":
                in_bitmap = False
                if encoding is not None and bbx is not None and bitmap:
                    glyphs.append(
                        (encoding, render_16x16(bbx, bitmap, ascent)))
                encoding = None
                bbx = None
                bitmap = []
            elif in_bitmap and line:
                bitmap.append(line)
    return glyphs


def render_16x16(bbx, bitmap_rows, ascent):
    """Place a glyph's bitmap rows onto a 16x16 canvas (32 bytes)."""
    width, height, xoff, yoff = bbx
    canvas = bytearray(32)
    # BDF rows run top-to-bottom; canvas row 0 is the top of the em
    # cell, which is `ascent` px above the baseline. The glyph's top
    # edge is (yoff + height) above the baseline, so its first row
    # lands at canvas row ascent - (yoff + height). For Shinonome's
    # full-cell glyphs (BBX 16 16 0 -2, ascent 14) that is row 0:
    # the bitmap maps 1:1 onto the canvas, nothing clipped.
    top = ascent - yoff - height
    for r, hexrow in enumerate(bitmap_rows[:height]):
        try:
            bits = int(hexrow, 16)
        except ValueError:
            continue
        # Shift the row's bits into place: bit (width-1-i) of the row
        # lands at canvas column (xoff + i).
        canvas_row = top + r
        if not 0 <= canvas_row < 16:
            continue
        for i in range(width):
            if bits >> (width - 1 - i) & 1:
                col = xoff + i
                if 0 <= col < 16:
                    canvas[canvas_row * 2 + col // 8] |= 1 << (7 - col % 8)
    return bytes(canvas)


def scale_bitmap(canvas, size, src_size=16, threshold=0.5):
    """Scale a src_size x src_size glyph canvas to size x size.

    Packed MSB-first in and out. Scaling happens here, on the PC,
    at conversion time -- that is the whole point: the device still
    just blits fixed-size bitmaps, so runtime cost and RAM stay the
    same shape as the 16-dot path (only the line buffer grows, in
    proportion to the glyph height).

    Method: area-coverage scaling. Each target pixel covers a
    rectangle of the source; its value is the covered fraction of
    set source pixels, thresholded at ``threshold`` of the covered
    area. 0.5 suits upscaling; DOWNSCALING from the jiskan24
    originals uses ~0.30, because their 1-dot strokes would
    otherwise fall under the threshold and break up.
    """
    bpr = (size + 7) // 8
    src_bpr = (src_size + 7) // 8
    out = bytearray(bpr * size)
    step = float(src_size) / size
    for ty in range(size):
        sy0 = ty * step
        sy1 = sy0 + step
        for tx in range(size):
            sx0 = tx * step
            sx1 = sx0 + step
            cover = 0.0
            sy = int(sy0)
            while sy < sy1 and sy < src_size:
                oy = min(sy1, sy + 1) - max(sy0, sy)
                if oy > 0:
                    sx = int(sx0)
                    while sx < sx1 and sx < src_size:
                        ox = min(sx1, sx + 1) - max(sx0, sx)
                        if ox > 0:
                            bit = (canvas[sy * src_bpr + sx // 8]
                                   >> (7 - sx % 8)) & 1
                            cover += bit * ox * oy
                        sx += 1
                sy += 1
            if cover >= threshold * step * step:
                out[ty * bpr + tx // 8] |= 1 << (7 - tx % 8)
    return bytes(out)


def parse_bdf_cell(path, cell):
    """Parse a BDF whose glyphs live on a cell x cell canvas.

    Returns {codepoint (int): packed canvas bytes}. Used for the
    jiskan24 originals (24x24 cell, JIS X 0208 encodings, same
    jis_to_char mapping as Shinonome). The placement origin is the
    font's FONT_ASCENT property when present -- jiskan24's
    FONTBOUNDINGBOX y-offset does not follow the usual sign
    convention, but its FONT_ASCENT (22) + FONT_DESCENT (2) add up
    to the 24-dot cell exactly.
    """
    glyphs = {}
    encoding = None
    bbx = None
    bitmap = []
    in_bitmap = False
    ascent = None
    with open(path, "r", encoding="ascii", errors="replace") as f:
        for raw in f:
            line = raw.strip()
            if line.startswith("FONT_ASCENT"):
                try:
                    ascent = int(line.split()[1])
                except (IndexError, ValueError):
                    pass
            elif line.startswith("ENCODING"):
                encoding = int(line.split()[1])
            elif line.startswith("BBX"):
                bbx = tuple(int(p) for p in line.split()[1:5])
            elif line == "BITMAP":
                bitmap = []
                in_bitmap = True
            elif line == "ENDCHAR":
                in_bitmap = False
                if encoding is not None and bbx is not None and bitmap:
                    char = jis_to_char(encoding)
                    if char is not None:
                        w, h, xoff, yoff = bbx
                        top = (ascent or cell) - yoff - h
                        bpr = (cell + 7) // 8
                        canvas = bytearray(bpr * cell)
                        for r, hexrow in enumerate(bitmap[:h]):
                            cy = top + r
                            if not 0 <= cy < cell:
                                continue
                            bits = int(hexrow, 16)
                            nbits = len(hexrow) * 4
                            for i in range(w):
                                if (bits >> (nbits - 1 - i)) & 1:
                                    cx = xoff + i
                                    if 0 <= cx < cell:
                                        canvas[cy * bpr + cx // 8] |= (
                                            1 << (7 - cx % 8))
                        glyphs.setdefault(ord(char), bytes(canvas))
                encoding = None
                bbx = None
                bitmap = []
            elif in_bitmap and line:
                bitmap.append(line)
    return glyphs


def _vfit(px, src_h, dst_h, thr=0.4):
    """Coverage-scale a pixel grid vertically from src_h to dst_h rows."""
    w = len(px[0])
    out = [[0] * w for _ in range(dst_h)]
    step = src_h / dst_h
    for ty in range(dst_h):
        sy0, sy1 = ty * step, (ty + 1) * step
        for tx in range(w):
            cover = 0.0
            sy = int(sy0)
            while sy < sy1 and sy < src_h:
                oy = min(sy1, sy + 1) - max(sy0, sy)
                if px[sy][tx]:
                    cover += oy
                sy += 1
            if cover >= thr * step:
                out[ty][tx] = 1
    return out


def parse_latin_bdf(path, cell, dy=1, fit=False):
    """Parse an ASCII BDF (ENCODING is the codepoint itself).

    Returns {codepoint (int): packed canvas bytes on a cell x cell
    canvas}. Used for native half-width Latin fonts (X11 misc
    10x20; Shinonome 9x18a), which are much cleaner at 18/20 dots
    than upscaling an 8x16. The glyph is placed at the left of the
    cell (matching how the Shinonome half-width glyphs sit in
    their cell) and shifted down by ``dy`` rows toward the
    jiskan24-derived kanji baseline.

    The X11 fonts carry 4 rows of descent where the kanji cell
    only has ~2, so a plain shift clips descenders (dy=2 lost a
    full row; even dy=1 loses the lowest dot of g/j/p/q/y at
    20 dots). With ``fit=True`` the glyph is instead compressed
    vertically by coverage scaling from the full design height
    to (cell - dy) rows and placed at dy: descenders survive
    whole, at the cost of a ~5% vertical squash.
    """
    glyphs = {}
    encoding = None
    bbx = None
    bitmap = []
    in_bitmap = False
    ascent = None
    with open(path, "r", encoding="ascii", errors="replace") as f:
        for raw in f:
            line = raw.strip()
            if line.startswith("FONT_ASCENT"):
                try:
                    ascent = int(line.split()[1])
                except (IndexError, ValueError):
                    pass
            elif line.startswith("ENCODING"):
                encoding = int(line.split()[1])
            elif line.startswith("BBX"):
                bbx = tuple(int(p) for p in line.split()[1:5])
            elif line == "BITMAP":
                bitmap = []
                in_bitmap = True
            elif line == "ENDCHAR":
                in_bitmap = False
                if (encoding is not None and 0x20 <= encoding < 0x7F
                        and bbx is not None and bitmap):
                    w, h, xoff, yoff = bbx
                    top = (ascent or cell) - yoff - h
                    # Native placement on a cell-high grid (no dy yet).
                    px = [[0] * cell for _ in range(cell)]
                    for r, hexrow in enumerate(bitmap[:h]):
                        cy = top + r
                        if not 0 <= cy < cell:
                            continue
                        bits = int(hexrow, 16)
                        nbits = len(hexrow) * 4
                        for i in range(w):
                            if (bits >> (nbits - 1 - i)) & 1:
                                cx = xoff + i
                                if 0 <= cx < cell:
                                    px[cy][cx] = 1
                    if fit:
                        px = [[0] * cell for _ in range(dy)] + _vfit(
                            px, cell, cell - dy)
                    elif dy:
                        px = [[0] * cell for _ in range(dy)] + px[:cell - dy]
                    bpr = (cell + 7) // 8
                    canvas = bytearray(bpr * cell)
                    for r in range(cell):
                        for c in range(cell):
                            if px[r][c]:
                                canvas[r * bpr + c // 8] |= (
                                    1 << (7 - c % 8))
                    glyphs.setdefault(encoding, bytes(canvas))
                encoding = None
                bbx = None
                bitmap = []
            elif in_bitmap and line:
                bitmap.append(line)
    return glyphs


# Hand-tuned pixel additions for individual Latin glyphs, in
# placed-cell coordinates (row, col). (The X11 9x18 '8' needed its
# diagonal-only lower corners filled; the 18-dot Latin source was
# later switched to Shinonome 9x18a, whose '8' already has those
# pixels, so no patches are currently active.)
LATIN_PATCHES = {}


def kana_to_char(encoding):
    """JIS X 0201 kana encoding (0xA1-0xDF) -> half-width kana char."""
    if 0xA1 <= encoding <= 0xDF:
        return chr(0xFF61 + encoding - 0xA1)
    return None


def parse_kana_native_bdf(path, cell, dy=0):
    """Parse a sized JIS X 0201 kana BDF (e.g. Shinonome 9x18r).

    Returns {codepoint (int): packed canvas bytes on a cell x cell
    canvas}, glyphs placed at the left of the cell like the Latin
    ones, using the file's own FONT_ASCENT. Only the kana range
    (0xA1-0xDF -> U+FF61-U+FF9F) is taken; the Roman part of these
    files is not used.
    """
    glyphs = {}
    encoding = None
    bbx = None
    bitmap = []
    in_bitmap = False
    ascent = None
    with open(path, "r", encoding="ascii", errors="replace") as f:
        for raw in f:
            line = raw.strip()
            if line.startswith("FONT_ASCENT"):
                try:
                    ascent = int(line.split()[1])
                except (IndexError, ValueError):
                    pass
            elif line.startswith("ENCODING"):
                encoding = int(line.split()[1])
            elif line.startswith("BBX"):
                bbx = tuple(int(p) for p in line.split()[1:5])
            elif line == "BITMAP":
                bitmap = []
                in_bitmap = True
            elif line == "ENDCHAR":
                in_bitmap = False
                char = kana_to_char(encoding) if encoding is not None else None
                if char is not None and bbx is not None and bitmap:
                    w, h, xoff, yoff = bbx
                    top = (ascent or cell) - yoff - h + dy
                    bpr = (cell + 7) // 8
                    canvas = bytearray(bpr * cell)
                    for r, hexrow in enumerate(bitmap[:h]):
                        cy = top + r
                        if not 0 <= cy < cell:
                            continue
                        bits = int(hexrow, 16)
                        nbits = len(hexrow) * 4
                        for i in range(w):
                            if (bits >> (nbits - 1 - i)) & 1:
                                cx = xoff + i
                                if 0 <= cx < cell:
                                    canvas[cy * bpr + cx // 8] |= (
                                        1 << (7 - cx % 8))
                    glyphs.setdefault(ord(char), bytes(canvas))
                encoding = None
                bbx = None
                bitmap = []
            elif in_bitmap and line:
                bitmap.append(line)
    return glyphs


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bdf", nargs="+",
                        help="input BDF file(s) (Shinonome 16-dot). "
                             "Shinonome splits kana / kanji / latin "
                             "into separate BDF files; pass them all "
                             "and their glyphs are merged.")
    parser.add_argument("--out", default="font16.bin", help="output font binary")
    parser.add_argument("--index", default="font_index.json",
                        help="output index JSON (PC-side use / verify)")
    parser.add_argument("--bin-index", default="font_index.bin",
                        help="output binary index (the one the ESP32 "
                             "actually uses: sorted uint16 codepoints, "
                             "binary-searched in flash, ~0 RAM)")
    parser.add_argument("--direct-index", default="font_direct.bin",
                        help="output direct index: one uint16 slot "
                             "per BMP codepoint (0xFFFF = absent), "
                             "so jpfont.py finds a glyph with ONE "
                             "flash read instead of a binary search. "
                             "128 KB of flash, 0 RAM. Pass an empty "
                             "string to skip")
    parser.add_argument("--chars", default=None,
                        help="only keep these characters (subset font)")
    parser.add_argument("--size", type=int, default=16,
                        help="target glyph size in dots (16 = native; "
                             "other sizes are scaled by scale_bitmap). "
                             "The codepoint set is identical for every "
                             "size, so one font_index.bin serves all.")
    parser.add_argument("--base-bdf", default=None,
                        help="a larger native BDF to scale DOWN from "
                             "(e.g. font-src/jiskan24.bdf) instead of "
                             "scaling the 16-dot glyphs up. Characters "
                             "the base font lacks (mainly half-width "
                             "Latin) fall back to the Shinonome glyphs.")
    parser.add_argument("--base-cell", type=int, default=24,
                        help="cell size of --base-bdf (default 24)")
    parser.add_argument("--threshold", type=float, default=None,
                        help="area-coverage threshold for scaling "
                             "from --base-bdf (default: 0.30 when "
                             "downscaling, 0.5 otherwise)")
    parser.add_argument("--latin-bdf", default=None,
                        help="a native half-width Latin BDF whose "
                             "printable-ASCII glyphs replace the "
                             "upscaled Shinonome ones (e.g. "
                             "font-src/9x18.bdf for 18 dots, "
                             "font-src/10x20.bdf for 20 dots; both "
                             "are X11 misc fonts, public domain)")
    parser.add_argument("--latin-dy", type=int, default=1,
                        help="vertical shift in rows when placing "
                             "--latin-bdf glyphs, toward the kanji "
                             "baseline (default 1; 2 clips descenders)")
    parser.add_argument("--latin-fit", action="store_true",
                        help="compress --latin-bdf glyphs vertically "
                             "to (size - latin-dy) rows instead of "
                             "shifting, so deep descenders (X11 "
                             "10x20 has 4) are not clipped")
    parser.add_argument("--latin-scale-from", type=int, default=None,
                        help="parse --latin-bdf at this native cell "
                             "size and coverage-scale the glyphs to "
                             "--size; keeps one design family across "
                             "sizes (e.g. Shinonome 9x18a at 18, "
                             "scaled to 20)")
    parser.add_argument("--kana-bdf", default=None,
                        help="a 16-dot JIS X 0201 kana BDF (e.g. "
                             "shnm8x16r.bdf); its kana range joins "
                             "the glyph pool, adding half-width "
                             "katakana (U+FF61-U+FF9F) to the font")
    parser.add_argument("--kana-native-bdf", default=None,
                        help="a sized JIS X 0201 kana BDF placed "
                             "natively (e.g. shnm9x18r.bdf for "
                             "18 dots) instead of scaling the "
                             "16-dot kana")
    parser.add_argument("--kana-scale-from", type=int, default=None,
                        help="parse --kana-native-bdf at this native "
                             "cell size and coverage-scale the kana "
                             "to --size (e.g. 9x18r at 18 scaled to "
                             "20 is cleaner than scaling the 16-dot "
                             "kana up by 1.25x)")
    args = parser.parse_args(argv)

    wanted = set(args.chars) if args.chars else None
    glyphs = {}  # codepoint (int) -> 32 glyph bytes
    skipped = 0
    for bdf_path in args.bdf:
        for encoding, glyph in parse_bdf(bdf_path):
            char = jis_to_char(encoding)
            if char is None:
                skipped += 1
                continue
            if ord(char) < 0x20:
                # Control codes are not displayable; skip them.
                continue
            if wanted is not None and char not in wanted:
                continue
            glyphs.setdefault(ord(char), glyph)

    if args.kana_bdf:
        # Half-width katakana join the pool as 16-dot glyphs; at
        # 16 dots they are native, at other sizes they are scaled
        # (or replaced by --kana-native-bdf glyphs below).
        for encoding, glyph in parse_bdf(args.kana_bdf):
            char = kana_to_char(encoding)
            if char is not None:
                glyphs.setdefault(ord(char), glyph)

    base = {}
    if args.base_bdf:
        base = parse_bdf_cell(args.base_bdf, args.base_cell)
    latin = {}
    if args.latin_bdf:
        if args.latin_scale_from:
            native = parse_latin_bdf(args.latin_bdf,
                                     args.latin_scale_from,
                                     dy=args.latin_dy)
            latin = {cp: scale_bitmap(b, args.size,
                                      src_size=args.latin_scale_from,
                                      threshold=0.35)
                     for cp, b in native.items()}
        else:
            latin = parse_latin_bdf(args.latin_bdf, args.size,
                                    dy=args.latin_dy, fit=args.latin_fit)
    kana_native = {}
    if args.kana_native_bdf:
        if args.kana_scale_from:
            native = parse_kana_native_bdf(args.kana_native_bdf,
                                           args.kana_scale_from)
            kana_native = {
                cp: scale_bitmap(b, args.size,
                                 src_size=args.kana_scale_from,
                                 threshold=0.35)
                for cp, b in native.items()}
        else:
            kana_native = parse_kana_native_bdf(args.kana_native_bdf,
                                                args.size)

    # Glyphs are stored in ascending codepoint order. The binary
    # index is then just the sorted codepoint list itself: the
    # position found by binary search IS the glyph index, so the
    # device needs no lookup table in RAM at all.
    codepoints = sorted(glyphs)
    out = bytearray()
    from_base = 0
    from_latin = 0
    from_kana = 0
    for cp in codepoints:
        if cp in kana_native:
            out += kana_native[cp]
            from_kana += 1
        elif cp in latin:
            glyph = latin[cp]
            patch = LATIN_PATCHES.get((args.size, chr(cp)))
            if patch:
                bpr = (args.size + 7) // 8
                buf = bytearray(glyph)
                for r, c in patch:
                    buf[r * bpr + c // 8] |= 1 << (7 - c % 8)
                glyph = bytes(buf)
            out += glyph
            from_latin += 1
        elif cp in base:
            thr = args.threshold
            if thr is None:
                thr = 0.30 if args.size < args.base_cell else 0.5
            out += scale_bitmap(base[cp], args.size,
                                src_size=args.base_cell, threshold=thr)
            from_base += 1
        elif args.size == 16:
            out += glyphs[cp]
        else:
            out += scale_bitmap(glyphs[cp], args.size)
    if base:
        print("glyphs from base font: %d / %d (rest: Shinonome "
              "fallback)" % (from_base, len(codepoints)))
    if latin:
        print("glyphs from latin font: %d" % from_latin)
    if kana_native:
        print("glyphs from native kana font: %d" % from_kana)
    index = {str(cp): pos for pos, cp in enumerate(codepoints)}

    with open(args.out, "wb") as f:
        f.write(out)
    with open(args.bin_index, "wb") as f:
        f.write(struct.pack("<%dH" % len(codepoints), *codepoints))
    if args.direct_index:
        direct = [0xFFFF] * 0x10000
        for pos, cp in enumerate(codepoints):
            if cp < 0x10000:
                direct[cp] = pos
        with open(args.direct_index, "wb") as f:
            f.write(struct.pack("<65536H", *direct))
        print("wrote direct index (65536 slots) to %s"
              % args.direct_index)
    with open(args.index, "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, sort_keys=True)

    print("wrote %d glyphs (%d bytes) to %s" % (len(index), len(out), args.out))
    print("wrote binary index for %d characters to %s"
          % (len(codepoints), args.bin_index))
    print("wrote index for %d characters to %s" % (len(index), args.index))
    if wanted is not None:
        missing = sorted(set(wanted) - {chr(int(k)) for k in index})
        if missing:
            print("WARNING: not found in BDF: %s" % "".join(missing))
    if skipped:
        print("skipped %d undecodable glyph(s)" % skipped)
    return 0


if __name__ == "__main__":
    sys.exit(main())
