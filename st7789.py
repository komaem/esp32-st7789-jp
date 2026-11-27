"""Minimal pure-Python ST7789 driver for MicroPython, written for
this project (2026-11-14).

Target: ideaspark ESP32 board with integrated 1.9-inch ST7789 LCD
(ASIN B0GZTFV72M). The panel is 170x320 portrait inside the
ST7789's 240x320 GRAM, so the glass sits 35 px in from one edge of
GRAM. The driver carries that geometry in a rotation table -- it is
NOT a generic driver for arbitrary panel sizes.

Why this file exists: the well-known generic pure-Python driver
(st7789py) only accepts 320x240 / 240x240 / 135x240 / 128x128 and
raises ValueError for 320x170, so it cannot drive this panel
landscape out of the box. The C driver (st7789_mpy) accepts any
size but needs custom firmware flashed to the ESP32. This file is
the no-toolchain option that actually fits 170x320: copy it to the
board together with main.py / jpfont.py / font.bin / font_index.bin.

API (matches what main.py and jpfont.py use):
    ST7789(spi, width, height, reset, dc, cs=..., rotation=...,
           xstart=..., ystart=..., backlight=...)
    pixel(x, y, color)                 -- 16-bit RGB565, big-endian
    fill(color)
    fill_rect(x, y, w, h, color)
    blit_buffer(buf, x, y, w, h)       -- buf is RGB565, high byte first
    rotation(r)                        -- 0-3; 1 and 3 are landscape

Offsets: xstart / ystart are EXTRA offsets added on top of the
rotation table (default 0 = use the table). main.py's OFFSET_X /
OFFSET_Y are therefore fine-tuning knobs, not the panel offset.
If the picture is shifted by 35 px, the table -- not the OFFSETs --
is the first suspect; check the rotation value before touching them.

Colour order: default RGB (MADCTL bit 0x08 clear). Verified on
the real panel 2026-11-16: with BGR, red and blue came out
swapped (red bar showed blue, blue bar showed red, yellow and
cyan swapped likewise), so this panel wants RGB order. If a
future panel shows the swap again, construct with
color_order="BGR" instead.

Inversion: default ON (many ST7789 modules need it; without it
colours look washed out / inverted). Pass inversion=False to turn
it off.

RAM: no framebuffer is kept. fill_rect() writes through one
reusable buffer allocated at construction (7,680 bytes, with a
1,280-byte fallback; a 320 px row is 640 bytes) and
blit_buffer() streams the caller's buffer straight to the
display, so the RAM budget in README.md (no ~109 KB
framebuffer) still holds.

Verification status: PC-verified 2026-11-14 (syntax check plus a
mock-SPI harness running main.init_display() and
main.run_display_test() end to end, all CASET/RASET windows inside
GRAM). Real hardware, 2026-11-16: the first tests stayed black
although main.py ran to completion and the backlight (GPIO32)
worked. Root cause found the same day: this panel does not
respond while CS is held low permanently; framing every
transaction with CS (as _write_cmd/_write_data now do) made the
diagnostic fills (red/green/blue/white, full screen) appear at
once. Rotation, offset, colour-order and inversion still need
the on-device check with the full test pattern; if the picture
is wrong, the checklist (FIRST_TEST_CHECKLIST.md) says what to
change first.
"""

import gc
import time

# ST7789 commands
_SWRESET = 0x01
_SLPOUT = 0x11
_COLMOD = 0x3A
_MADCTL = 0x36
_CASET = 0x2A
_RASET = 0x2B
_RAMWR = 0x2C
_INVON = 0x21
_INVOFF = 0x20
_NORON = 0x13
_DISPON = 0x29

_MADCTL_BGR = 0x08

# fill_rect writes the rectangle in chunks of up to this many
# bytes (whole rows at a time) instead of one SPI transaction per
# row.
# History: added 2026-11-17 with a transient 8192-byte chunk
# allocated on every call (per-row writes made a full-screen
# fill cost 170 CS-framed transactions, and the Python-side
# overhead per call dominated the display test's 535 ms). Since
# 2026-11-27 the chunk lives in a reusable buffer allocated
# ONCE at driver construction (target _FILL_BUF_BYTES = 7,680,
# the old chunk's effective payload at full width; fallback
# _FILL_BUF_FALLBACK = 1,280 if the heap cannot serve it even
# after a collect): the per-call allocation could fail with
# MemoryError on a fragmented heap -- e.g. in network-heavy
# applications that churn the heap between fills -- while the
# reused buffer keeps fills allocation-free and at the
# original speed. The byte stream written to the display is
# unchanged.
_FILL_BUF_BYTES = 7680
_FILL_BUF_FALLBACK = 1280

# (madctl, logical width, logical height, gram xstart, gram ystart)
# GRAM is 240x320. The 170 px axis is centred in the 240 px axis,
# hence the 35 px base offset on that axis in every rotation.
# MADCTL values are the generic-driver set: 0x00 / 0x60 / 0xC0 / 0xA0.
_ROTATIONS = (
    (0x00, 170, 320, 35, 0),    # 0: portrait
    (0x60, 320, 170, 0, 35),    # 1: landscape (main.py default)
    (0xC0, 170, 320, 35, 0),    # 2: portrait, inverted
    (0xA0, 320, 170, 0, 35),    # 3: landscape, inverted
)

_SUPPORTED = "170x320 portrait or 320x170 landscape"


class ST7789:
    def __init__(self, spi, width, height, reset=None, dc=None,
                 cs=None, backlight=None, rotation=0,
                 xstart=None, ystart=None, color_order="RGB",
                 inversion=True):
        self._spi = spi
        self._reset = reset
        self._dc = dc
        self._cs = cs
        if self._cs is not None:
            # Idle HIGH. Every transaction is framed with CS
            # (see _write_cmd/_write_data): this panel does not
            # respond at all if CS is simply held low -- found on
            # real hardware 2026-11-16, where CS-held-low attempts
            # (any SPI speed, minimal or extended init) stayed
            # black, and the first CS-framed test lit up at once.
            self._cs.value(1)
        if backlight is not None:
            backlight.value(1)
        # Extra offsets on top of the rotation table (0 = table value).
        self._xoff = 0 if xstart is None else xstart
        self._yoff = 0 if ystart is None else ystart
        self._bgr = str(color_order).upper() != "RGB"
        self._inversion = inversion
        self._rotation = rotation % 4
        madctl, w, h, xs, ys = _ROTATIONS[self._rotation]
        if (width, height) != (w, h):
            raise ValueError(
                "ST7789: %dx%d is not this panel for rotation %d "
                "(want %dx%d, %s)" % (width, height, rotation, w, h,
                                      _SUPPORTED))
        self.width = w
        self.height = h
        self._xstart = xs
        self._ystart = ys
        self._init_display()
        # 2026-11-27: reusable fill buffer, allocated once here
        # (see _FILL_BUF_BYTES) so fill_rect never allocates its
        # chunk in the running, fragmented heap. If the target
        # size cannot be served even after a collect, fall back
        # to the small buffer: fills get slower but stay correct.
        try:
            self._fill_buf = bytearray(_FILL_BUF_BYTES)
        except MemoryError:
            gc.collect()
            try:
                self._fill_buf = bytearray(_FILL_BUF_BYTES)
            except MemoryError:
                self._fill_buf = bytearray(_FILL_BUF_FALLBACK)
        print("st7789: fill buffer %d" % len(self._fill_buf))

    # -- low level -------------------------------------------------

    def _cs_low(self):
        if self._cs is not None:
            self._cs.value(0)

    def _cs_high(self):
        if self._cs is not None:
            self._cs.value(1)

    def _write_cmd(self, cmd):
        self._dc.value(0)
        self._cs_low()
        self._spi.write(bytes([cmd]))
        self._cs_high()
        self._dc.value(1)

    def _write_data(self, data):
        self._cs_low()
        self._spi.write(data)
        self._cs_high()

    def _init_display(self):
        if self._reset is not None:
            self._reset.value(0)
            time.sleep_ms(50)
            self._reset.value(1)
            time.sleep_ms(50)
        self._write_cmd(_SWRESET)
        time.sleep_ms(150)
        self._write_cmd(_SLPOUT)
        time.sleep_ms(120)
        self._write_cmd(_COLMOD)
        self._write_data(bytes([0x55]))  # 16-bit colour (RGB565)
        self._apply_madctl()
        self._write_cmd(_INVON if self._inversion else _INVOFF)
        self._write_cmd(_NORON)
        self._write_cmd(_DISPON)
        time.sleep_ms(10)

    def _apply_madctl(self):
        madctl = _ROTATIONS[self._rotation][0]
        if self._bgr:
            madctl |= _MADCTL_BGR
        self._write_cmd(_MADCTL)
        self._write_data(bytes([madctl]))

    def _set_window(self, x0, y0, x1, y1):
        xs = self._xstart + self._xoff
        ys = self._ystart + self._yoff
        self._write_cmd(_CASET)
        self._write_data(bytes([(xs + x0) >> 8, (xs + x0) & 0xFF,
                                (xs + x1) >> 8, (xs + x1) & 0xFF]))
        self._write_cmd(_RASET)
        self._write_data(bytes([(ys + y0) >> 8, (ys + y0) & 0xFF,
                                (ys + y1) >> 8, (ys + y1) & 0xFF]))
        self._write_cmd(_RAMWR)

    # -- public API ------------------------------------------------

    def rotation(self, rotation=None):
        """Get, or set (and re-apply), the rotation 0-3."""
        if rotation is None:
            return self._rotation
        self._rotation = rotation % 4
        madctl, w, h, xs, ys = _ROTATIONS[self._rotation]
        self.width = w
        self.height = h
        self._xstart = xs
        self._ystart = ys
        self._apply_madctl()

    def pixel(self, x, y, color):
        if 0 <= x < self.width and 0 <= y < self.height:
            self._set_window(x, y, x, y)
            self._write_data(bytes([(color >> 8) & 0xFF, color & 0xFF]))

    def fill(self, color):
        self.fill_rect(0, 0, self.width, self.height, color)

    def fill_rect(self, x, y, w, h, color):
        if w <= 0 or h <= 0:
            return
        # Clip to the screen.
        x0 = max(0, x)
        y0 = max(0, y)
        x1 = min(self.width - 1, x + w - 1)
        y1 = min(self.height - 1, y + h - 1)
        if x1 < x0 or y1 < y0:
            return
        # Write whole rows in chunks from the reusable fill
        # buffer (see _FILL_BUF_BYTES): the controller
        # auto-increments inside the window, so the byte stream
        # on the wire is identical to one-row-at-a-time writes,
        # just segmented into far fewer transactions. The buffer
        # always holds at least one row (the widest row on this
        # panel is 320 px = 640 B < the 1,280 B fallback buffer),
        # so per >= 1; the remainder is written from the buffer's
        # start, which holds the same row pattern.
        row = bytes(((color >> 8) & 0xFF, color & 0xFF)) * (x1 - x0 + 1)
        rows = y1 - y0 + 1
        buf = self._fill_buf
        per = len(buf) // len(row)
        if per < 1:
            per = 1
        if per > rows:
            per = rows
        n = per * len(row)
        for i in range(per):
            buf[i * len(row):(i + 1) * len(row)] = row
        view = memoryview(buf)
        self._set_window(x0, y0, x1, y1)
        left = rows
        while left >= per:
            self._write_data(view[:n])
            left -= per
        if left:
            self._write_data(view[:left * len(row)])

    def blit_buffer(self, buf, x, y, w, h):
        """Write an RGB565 buffer (high byte first) at (x, y).

        The buffer is streamed as-is; jpfont.render_line_rgb565()
        already packs it big-endian. Out-of-bounds edges are clipped
        row by row; the common in-bounds case is a single window
        write.
        """
        if w <= 0 or h <= 0:
            return
        x0 = max(0, x)
        y0 = max(0, y)
        x1 = min(self.width - 1, x + w - 1)
        y1 = min(self.height - 1, y + h - 1)
        if x1 < x0 or y1 < y0:
            return
        if x0 == x and y0 == y and x1 == x + w - 1 and y1 == y + h - 1:
            self._set_window(x0, y0, x1, y1)
            self._write_data(buf)
            return
        # Clipped: one window per row, slicing the matching bytes.
        stride = w * 2
        for row in range(y0, y1 + 1):
            src = (row - y) * stride + (x0 - x) * 2
            self._set_window(x0, row, x1, row)
            self._write_data(buf[src:src + (x1 - x0 + 1) * 2])

    def show(self):
        """No-op: this driver writes straight to the display."""
