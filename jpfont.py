"""Japanese 16-dot text rendering for ESP32 MicroPython + ST7789.

The font files are produced on a PC by convert_shinonome.py:
  font16.bin       -- 32 bytes per glyph (16 rows x 2 bytes, MSB first),
                    stored in ascending codepoint order
  font_index.bin -- the sorted codepoints (uint16 LE); binary-searched
                    in flash, so character lookup needs ~0 RAM

On the device, only one glyph (32 bytes) is read at a time, so even a
large font does not have to fit in RAM, and no index table is loaded
either -- see JPFont's docstring for the full RAM budget. The display
object only needs a ``pixel(x, y, colour)`` method -- that is the
whole adapter surface, so this works with whichever ST7789 driver you
already use. If your driver is a FrameBuffer subclass, ``pixel``
comes with it.

Usage (see main.py for the full wiring example):
    font = JPFont()
    font.draw_text(display, "こんにちは", 10, 10, color=0xFFFF)

Sizes (2026-11-16): the supported set is 16 / 18 / 20 dots.
16 is the native Shinonome font. 18 and 20 are generated on the PC
by DOWNSCALING the native 24-dot jiskan24 originals (JIS X 9052
patterns, see convert_shinonome.py --base-bdf) -- downscaling a
larger designed original keeps strokes far cleaner than upscaling
the 16-dot glyphs did. (An earlier 16/18/24 set built by upscaling
was replaced after on-device review; font24.bin can still be used
by passing bin_path explicitly.) The device only ever blits
fixed-size bitmaps -- no runtime scaling, no extra CPU or RAM
beyond a line buffer that grows with glyph height. All sizes
share ONE index (font_index.bin), because the codepoint set is
identical; only the glyph data file differs. Pick a size per
instance and mix them freely:

    body = JPFont(size=16)        # font16.bin
    head = JPFont(size=20)        # font20.bin
"""

import json

try:
    import framebuf as _framebuf
except ImportError:
    _framebuf = None

# --- Optional viper stamp (native-speed fallback renderer) ----------
# Detection, learned the hard way (2026-11-16/17): do NOT probe with
# "from micropython import viper". On MicroPython v1.29 the
# micropython module has no runtime viper/native objects at all --
# the decorators are compile-time constructs the compiler recognises
# by attribute name (py/compile.c) -- so that import raises
# ImportError even on firmwares whose emitter is fully enabled (the
# ESP32 port enables MICROPY_EMIT_XTENSAWIN; confirmed working on
# the official ESP32_GENERIC v1.29.0 on 2026-11-17). An import-based
# probe therefore silently disabled this path for a day.
#
# The reliable probe: define the stamp via exec (a SyntaxError from
# an emitter-less port is catchable there; the same decorator in
# this module's own source would fail the whole module compile) and
# verify it stamps a known pattern byte-exactly before enabling it.
_STAMP_SRC = """
import micropython

@micropython.viper
def _stamp(buf: ptr8, data: ptr8, base_x: int, width: int,
           size: int, bpr: int, cw: int, fg0: int, fg1: int,
           bg0: int, bg1: int):
    for row in range(size):
        row_off = (row * width + base_x) * 2
        src = row * bpr
        for col in range(cw):
            on = (data[src + col // 8] >> (7 - (col % 8))) & 1
            off = row_off + col * 2
            if on:
                buf[off] = fg0
                buf[off + 1] = fg1
            else:
                buf[off] = bg0
                buf[off + 1] = bg1
"""

_HAVE_VIPER = False
_stamp = None
try:
    _ns = {}
    exec(_STAMP_SRC, _ns)
    _cand = _ns["_stamp"]
    # Probe: 2x2 glyph, bits (1,0 / 0,1), fg=1234 bg=5678.
    _probe = bytearray(8)
    _cand(_probe, bytes((0x80, 0x40)), 0, 2, 2, 1, 2,
          0x12, 0x34, 0x56, 0x78)
    if _probe == bytearray((0x12, 0x34, 0x56, 0x78,
                             0x56, 0x78, 0x12, 0x34)):
        _stamp = _cand
        _HAVE_VIPER = True
    del _probe, _cand, _ns
except Exception:
    _HAVE_VIPER = False
    _stamp = None


GLYPH_BYTES = 32  # 16 x 16 dots, 1 bit per dot (the native size)
GLYPH_SIZE = 16

# Default data file per size, named uniformly font<size>.bin
# (the 16-dot file was renamed from font.bin to font16.bin on
# 2026-11-16 when the other sizes were added; JPFont still opens
# the old name as a fallback, see __init__).
_SIZE_FILES = {16: "font16.bin", 18: "font18.bin", 20: "font20.bin"}

# Glyph-cache budget in BYTES of bitmap data (plus small dict
# overhead). Capping by bytes, not by count, keeps the RAM promise
# ("about 2 KB") true at every size: 64 glyphs at 16-dot,
# 37 at 18-dot (54 B each), 34 at 20-dot (60 B each).
CACHE_BYTES = 2048

# On a cache miss, this many consecutive glyphs are loaded with
# ONE flash read (the extras are cached within the budget above).
# Consecutive codepoints -- kana rows, digits, ASCII runs -- are
# common in real text, so this removes most per-glyph reads.
READAHEAD = 4


class JPFont:
    def __init__(self, bin_path=None, index_path="font_index.bin",
                 size=16, direct_path="font_direct.bin"):
        """Open the font.

        RAM budget, by design (this matters on ESP32, whose
        MicroPython heap is only on the order of 100-160 KB without
        PSRAM, and the application still needs most of it):

        - The index is NOT loaded into RAM. font_index.bin is the
          sorted list of codepoints (uint16 each) and is binary-
          searched in flash: ~13 tiny reads per uncached character,
          0 bytes of tables in RAM. (The older JSON index, loaded as
          a dict, cost roughly 150 bytes per character in CPython
          terms -- at ~7,000 characters that alone could exhaust the
          heap. A .json index path is still accepted for PC-side
          compatibility, but do not use it on the device.)
        - If font_direct.bin is present (128 KB in flash, 0 RAM),
          lookup is a direct index: ONE flash read per character
          instead of the binary search's ~13. Without it, the
          binary search above is used unchanged.
        - Glyph bitmaps are read on demand (32 bytes at 16-dot,
          54 at 18-dot, 60 at 20-dot); a cache miss loads a few
          consecutive glyphs in one read (READAHEAD), because
          neighbouring codepoints often appear together.
        - The glyph cache is capped by bytes (CACHE_BYTES ~2 KB).
        - Rendering allocates one line buffer at a time:
          len(text) x size px wide, size px high, 2 bytes per px
          (a full 320-px line = 10 KB at 16-dot, 12.8 KB at 20-dot),
          freed when the draw call returns.
        """
        if size not in _SIZE_FILES and bin_path is None:
            raise ValueError("no default font file for size %r; "
                             "pass bin_path explicitly" % (size,))
        self.size = size
        self._bpr = (size + 7) // 8          # bytes per glyph row
        self._glyph_bytes = self._bpr * size
        # All-zero glyph: stamping it paints a full background box,
        # which is exactly what a missing glyph means. Used by the
        # viper stamp path (the plain path handles None inline).
        # A bytearray, like all glyph data: framebuf.FrameBuffer
        # requires a writable buffer, and immutable bytes raises
        # TypeError (found on-device, 2026-11-16).
        self._zero_glyph = bytearray(self._glyph_bytes)
        self._cache_max = max(8, CACHE_BYTES // self._glyph_bytes)
        if bin_path is None:
            bin_path = _SIZE_FILES[size]
        try:
            self._bin = open(bin_path, "rb")
        except OSError:
            if size == 16 and bin_path != "font.bin":
                # Pre-rename setups: the 16-dot file was called
                # font.bin before 2026-11-16. Accept it so an
                # unrenamed device keeps working; new transfers
                # should use font16.bin.
                self._bin = open("font.bin", "rb")
            else:
                raise
        self._cache = {}
        if index_path.endswith(".json"):
            with open(index_path, "r", encoding="utf-8") as f:
                self._json_index = json.load(f)
            self._index = None
            self._index_count = 0
            self._direct = None
        else:
            self._json_index = None
            self._index = open(index_path, "rb")
            self._index.seek(0, 2)
            self._index_count = self._index.tell() // 2
            self._index.seek(0)
            # Optional direct index (flash-rich boards): one read
            # per lookup instead of ~13. Absent file = fall back
            # to the binary search, so older transfers keep working.
            self._direct = None
            if direct_path:
                try:
                    self._direct = open(direct_path, "rb")
                except OSError:
                    self._direct = None
        # framebuf fast path, gated by a self-test: render a probe
        # string (full-width, half-width, a combining mark and a
        # missing glyph) both ways and use framebuf only if the
        # buffers come out byte-identical. Firmwares without
        # framebuf, or with different blit semantics, simply keep
        # the plain path -- correctness never depends on speed.
        self._use_fb = False
        if _framebuf is not None:
            try:
                probe = "あAﾄﾞ鷗"
                ok = True
                for fg_c, bg_c in ((0xFFFF, 0x0000), (0x1234, 0xABCD)):
                    if (self._render_fb(probe, fg_c, bg_c)
                            != self._render_plain(probe, fg_c, bg_c)):
                        ok = False
                        break
                self._use_fb = ok
            except Exception:
                self._use_fb = False

    def _find(self, char):
        """Glyph index for char, or None.

        With font_direct.bin: a single flash read at offset
        codepoint*2 (0xFFFF marks an absent glyph). Otherwise:
        binary search over font_index.bin in flash.
        """
        cp = ord(char)
        if self._direct is not None:
            if cp > 0xFFFF:
                return None
            f = self._direct
            f.seek(cp * 2)
            data = f.read(2)
            if len(data) < 2:
                return None
            val = data[0] | (data[1] << 8)
            return None if val == 0xFFFF else val
        lo = 0
        hi = self._index_count - 1
        f = self._index
        while lo <= hi:
            mid = (lo + hi) // 2
            f.seek(mid * 2)
            data = f.read(2)
            if len(data) < 2:
                return None
            val = data[0] | (data[1] << 8)
            if val == cp:
                return mid
            if val < cp:
                lo = mid + 1
            else:
                hi = mid - 1
        return None

    def _bit(self, data, row, col):
        """One dot of a glyph bitmap (MSB-first rows)."""
        return (data[row * self._bpr + col // 8] >> (7 - col % 8)) & 1

    def glyph(self, char):
        """Return the bitmap for one character, or None.

        The bitmap is a bytearray (not bytes): framebuf.FrameBuffer
        requires a writable buffer even for a read-only source.
        Indexing it works exactly like bytes.
        """
        data = self._cache.get(char)
        if data is not None:
            return data
        if self._json_index is not None:
            idx = self._json_index.get(str(ord(char)))
            if idx is None:
                return None
            self._bin.seek(idx * self._glyph_bytes)
            data = bytearray(self._bin.read(self._glyph_bytes))
            if len(data) != self._glyph_bytes:
                return None
            if len(self._cache) >= self._cache_max:
                self._cache.clear()
            self._cache[char] = data
            return data
        idx = self._find(char)
        if idx is None:
            return None
        if len(self._cache) >= self._cache_max:
            self._cache.clear()
        # One flash read for this glyph plus the next few:
        # consecutive codepoints (kana rows, digits, ASCII runs)
        # tend to be used together, and the extras stay inside
        # the existing byte-capped cache budget.
        n = min(READAHEAD, self._index_count - idx,
                self._cache_max - len(self._cache))
        if n < 1:
            n = 1
        self._bin.seek(idx * self._glyph_bytes)
        block = self._bin.read(n * self._glyph_bytes)
        if len(block) < self._glyph_bytes:
            return None
        data = None
        for j in range(len(block) // self._glyph_bytes):
            piece = bytearray(block[j * self._glyph_bytes:
                                    (j + 1) * self._glyph_bytes])
            if j == 0:
                key = char
                data = piece
            else:
                self._index.seek((idx + j) * 2)
                raw = self._index.read(2)
                if len(raw) < 2:
                    break
                key = chr(raw[0] | (raw[1] << 8))
            if key not in self._cache:
                self._cache[key] = piece
        return data

    def char_width(self, char):
        """Advance width of one character in pixels.

        Printable ASCII (0x20-0x7E) and half-width katakana
        (U+FF61-U+FF9D) are half-width: their glyphs live in the
        LEFT half of the stored cell, so they advance size // 2.
        The half-width voiced marks (U+FF9E / U+FF9F) advance 0:
        they are combining marks, drawn over the previous
        character (see render_line_rgb565). Everything else is
        full-width and advances size. (Until 2026-11-16 every
        character advanced a full cell, which left half-width text
        looking stretched out with a gap after each letter.)
        """
        o = ord(char)
        if 0x20 <= o <= 0x7E or 0xFF61 <= o <= 0xFF9D:
            return self.size // 2
        if o in (0xFF9E, 0xFF9F):
            return 0
        return self.size

    def _is_combining(self, char):
        return ord(char) in (0xFF9E, 0xFF9F)

    def text_width(self, text):
        """Total advance width of a string in pixels."""
        # Plain loop instead of sum(... for c in text): the
        # generator expression creates a generator object on
        # every call (measured at 128 bytes per call on an
        # ESP32). On the original ESP32's small, easily
        # fragmented heap, per-call waste like this is worth
        # removing even when it is not itself a failure.
        w = 0
        for c in text:
            w += self.char_width(c)
        return w

    def draw_char(self, display, char, x, y, color, background=None):
        """Draw one character at (x, y). Unknown chars become a blank."""
        data = self.glyph(char)
        for row in range(self.size):
            for col in range(self.char_width(char)):
                on = self._bit(data, row, col) if data else 0
                if on:
                    display.pixel(x + col, y + row, color)
                elif background is not None:
                    display.pixel(x + col, y + row, background)

    def render_line_rgb565(self, text, color, background=0x0000):
        """Render one line of text into an RGB565 byte buffer.

        Returns (buffer, width_px, height_px). Rendering into RAM
        first is what makes fast drawing possible: the whole line
        can then be pushed to the display in a single block
        transfer instead of hundreds of per-pixel calls over SPI.
        Half-width characters take only their half of the line, so
        width_px is the sum of the per-character advances.

        Implementation: framebuf blits when available AND verified
        by the __init__ self-test, else the plain stamp loop
        (_render_plain, with a viper variant on firmwares that
        have the emitter). All paths produce identical buffers.
        """
        if self._use_fb:
            return self._render_fb(text, color, background)
        return self._render_plain(text, color, background)

    def _render_fb(self, text, color, background):
        """render_line_rgb565 via framebuf blits (C speed).

        The glyph bitmaps are already MONO_HLSB framebuffers in
        all but name, and a 2-entry palette maps bit 0/1 to the
        background/foreground colours. framebuf stores RGB565
        little-endian while the display driver expects big-endian
        bytes, so the palette colours are byte-swapped on the way
        in -- the values round-trip through the palette and land
        in the buffer in the driver's byte order.

        Half-width glyphs are blitted as their full stored cell:
        their right half is all background, and the next
        character's blit repaints that region, so the result
        matches the plain path pixel for pixel (this is what the
        __init__ self-test verifies). Combining marks keep the
        plain foreground-only overlay.
        """
        fb = _framebuf
        size = self.size
        width = self.text_width(text)
        if width == 0:
            return b"", 0, size
        fg = bytes(((color >> 8) & 0xFF, color & 0xFF))
        buf = bytearray(width * size * 2)
        line = fb.FrameBuffer(buf, width, size, fb.RGB565)
        pal = fb.FrameBuffer(bytearray(4), 2, 1, fb.RGB565)
        pal.pixel(0, 0, ((background & 0xFF) << 8) | (background >> 8))
        pal.pixel(1, 0, ((color & 0xFF) << 8) | (color >> 8))
        base_x = 0
        for char in text:
            cw = self.char_width(char)
            data = self.glyph(char)
            if cw == 0:
                mx = base_x - 5
                if mx < 0:
                    mx = 0
                if data:
                    for row in range(size):
                        row_off = row * width * 2
                        for col in range(size // 2):
                            if self._bit(data, row, col):
                                off = row_off + (mx + col) * 2
                                if off + 1 < len(buf):
                                    buf[off] = fg[0]
                                    buf[off + 1] = fg[1]
                continue
            glyph_fb = fb.FrameBuffer(
                data if data else self._zero_glyph,
                size, size, fb.MONO_HLSB)
            line.blit(glyph_fb, base_x, 0, -1, pal)
            base_x += cw
        return buf, width, size  # 2026-11-28: bytes() copy removed; callers stream the bytearray as-is

    def _render_plain(self, text, color, background=0x0000):
        """Render one line of text into an RGB565 byte buffer.

        Returns (buffer, width_px, height_px). Rendering into RAM
        first is what makes fast drawing possible: the whole line
        can then be pushed to the display in a single block
        transfer instead of hundreds of per-pixel calls over SPI.
        Half-width characters take only their half of the line, so
        width_px is the sum of the per-character advances.

        Speed: the per-glyph stamp is the hot loop. When the
        MicroPython viper emitter is available it runs as native
        code (_stamp, a transliteration of the plain loop); on
        CPython / ports without viper the identical plain loop
        runs. (A byte-expansion + slice-assignment version was
        tried on 2026-11-16: faster on CPython but SLOWER on the
        ESP32 -- MicroPython slice operations allocate -- and its
        doubled transient allocation caused MemoryError at
        18 dots. It was reverted the same day; see bench_text.py.)
        """
        size = self.size
        width = self.text_width(text)
        fg = bytes(((color >> 8) & 0xFF, color & 0xFF))
        bg = bytes(((background >> 8) & 0xFF, background & 0xFF))
        buf = bytearray(width * size * 2)
        base_x = 0
        for char in text:
            cw = self.char_width(char)
            data = self.glyph(char)
            if cw == 0:
                # Combining voiced mark: overlay it on the previous
                # character, foreground pixels only (writing the
                # background would erase the kana under it). The
                # mark's ink is ~5 px wide at the left of its cell;
                # starting 5 px before the cursor puts it at the
                # previous kana's top-right at every size.
                mx = base_x - 5
                if mx < 0:
                    mx = 0
                if data:
                    for row in range(size):
                        row_off = row * width * 2
                        for col in range(size // 2):
                            if self._bit(data, row, col):
                                off = row_off + (mx + col) * 2
                                if off + 1 < len(buf):
                                    buf[off] = fg[0]
                                    buf[off + 1] = fg[1]
                continue
            if _HAVE_VIPER:
                _stamp(buf, data if data else self._zero_glyph, base_x,
                       width, size, self._bpr, cw,
                       fg[0], fg[1], bg[0], bg[1])
            else:
                for row in range(size):
                    row_off = row * width * 2
                    for col in range(cw):
                        on = self._bit(data, row, col) if data else 0
                        px = fg if on else bg
                        off = row_off + (base_x + col) * 2
                        buf[off] = px[0]
                        buf[off + 1] = px[1]
            base_x += cw
        return buf, width, size  # 2026-11-28: bytes() copy removed; callers stream the bytearray as-is

    def draw_text_fast(self, display, text, x, y, color,
                       background=0x0000):
        """Draw one line using the fastest transfer available.

        Preference order:
          1. display.blit_buffer(buf, x, y, w, h) -- one SPI block
             transfer for the whole line (st7789py-style drivers).
          2. display.pixel(...) fallback -- correct on any driver,
             just slower.
        """
        buf, width, height = self.render_line_rgb565(
            text, color, background)
        if hasattr(display, "blit_buffer"):
            display.blit_buffer(buf, x, y, width, height)
            return x + width, y
        # Fallback: repaint from the same buffer, pixel by pixel.
        for row in range(height):
            for col in range(width):
                off = (row * width + col) * 2
                display.pixel(x + col, y + row,
                              (buf[off] << 8) | buf[off + 1])
        return x + width, y

    def draw_text(self, display, text, x, y, color, background=None,
                  wrap_width=None):
        """Draw text left to right, wrapping at wrap_width if given."""
        cx, cy = x, y
        for char in text:
            if char == "\n":
                cx = x
                cy += self.size
                continue
            cw = self.char_width(char)
            if cw == 0:
                # Combining voiced mark: foreground only, over the
                # previous character (same placement as
                # render_line_rgb565).
                data = self.glyph(char)
                if data:
                    mx = cx - 5
                    if mx < x:
                        mx = x
                    for row in range(self.size):
                        for col in range(self.size // 2):
                            if self._bit(data, row, col):
                                display.pixel(mx + col, cy + row,
                                              color)
                continue
            if wrap_width is not None and cx + cw > x + wrap_width:
                cx = x
                cy += self.size
            self.draw_char(display, char, cx, cy, color, background)
            cx += cw
        return cx, cy
