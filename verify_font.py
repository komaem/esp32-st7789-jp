#!/usr/bin/env python3
"""Verify font16.bin + font_index.json produced by convert_shinonome.py.

Checks, without any device:
  1. font_index.json parses and every value is a valid glyph offset
     (index * 32 <= len(font16.bin) - 32).
  2. font16.bin size is a multiple of 32 bytes.
  3. Every expected character (default: こんにちは) is in the index.
  4. No glyph in the subset is completely blank (all zero bytes),
     which usually means the BDF glyph was not placed on the canvas.
  5. Prints an ASCII-art preview of each glyph so the shapes can be
     eyeballed against the real characters before copying to the ESP32.

Usage:
    python3 verify_font.py font16.bin font_index.json
    python3 verify_font.py font16.bin font_index.json --chars "こんにちは"
Exit code 0 means all checks passed; 1 means a check failed.
"""

import argparse
import json
import struct
import sys

GLYPH_BYTES = 32
GLYPH_SIZE = 16


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bin_path", help="font16.bin from convert_shinonome.py")
    parser.add_argument("index_path",
                        help="font_index.bin (device index) or font_index.json")
    parser.add_argument("--chars", default="こんにちは",
                        help="characters that must be present (default: こんにちは)")
    args = parser.parse_args(argv)

    ok = True

    if args.index_path.endswith(".bin"):
        raw = open(args.index_path, "rb").read()
        if len(raw) % 2 != 0:
            print("FAIL: binary index size %d is odd" % len(raw))
            return 1
        codepoints = struct.unpack("<%dH" % (len(raw) // 2), raw)
        if list(codepoints) != sorted(codepoints):
            print("FAIL: binary index is not sorted ascending")
            return 1
        index = {str(cp): pos for pos, cp in enumerate(codepoints)}
    else:
        with open(args.index_path, "r", encoding="utf-8") as f:
            index = json.load(f)
    data = open(args.bin_path, "rb").read()

    if len(data) % GLYPH_BYTES != 0:
        print("FAIL: font16.bin size %d is not a multiple of %d"
              % (len(data), GLYPH_BYTES))
        ok = False
    else:
        print("font16.bin: %d bytes = %d glyph(s)"
              % (len(data), len(data) // GLYPH_BYTES))

    for key, idx in index.items():
        if not isinstance(idx, int) or idx < 0 \
                or (idx + 1) * GLYPH_BYTES > len(data):
            print("FAIL: index entry %r -> %r is out of range" % (key, idx))
            ok = False

    missing = [c for c in args.chars if str(ord(c)) not in index]
    if missing:
        print("FAIL: missing characters in index: %s" % "".join(missing))
        ok = False
    else:
        print("all %d expected character(s) present: %s"
              % (len(args.chars), args.chars))

    for ch in args.chars:
        key = str(ord(ch))
        if key not in index:
            continue
        off = index[key] * GLYPH_BYTES
        glyph = data[off:off + GLYPH_BYTES]
        if len(glyph) != GLYPH_BYTES or not any(glyph):
            print("FAIL: glyph for %r is missing or blank" % ch)
            ok = False
            continue
        print("\n%s (U+%04X):" % (ch, ord(ch)))
        for row in range(GLYPH_SIZE):
            bits = (glyph[row * 2] << 8) | glyph[row * 2 + 1]
            print("".join("#" if (bits >> (15 - col)) & 1 else "."
                          for col in range(GLYPH_SIZE)))

    print("\nRESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
