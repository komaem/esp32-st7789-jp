"""ST7789 + Japanese text display test for ESP32 MicroPython.

Target board: ideaspark ESP32 development board with integrated
1.9-inch ST7789 LCD (ASIN B0GZTFV72M). The LCD is pre-wired on the
board, so there is no external wiring to do.

Requirements reflected in this file (set 2026-11-14):
  1. Landscape display: logical size 320x170. The panel itself is
     170x320 portrait, so the driver rotation is set to landscape.
  2. Japanese font covers up to JIS Level 2: font16.bin is generated
     from the full Shinonome 16-dot font (no subsetting), so the
     displayable character range is not restricted.
  3. Drawing speed: text is rendered into an RGB565 line buffer and
     transferred in one block (see jpfont.draw_text_fast); solid
     areas use fill_rect; SPI runs at 40 MHz.
  4. Display test: run_display_test() paints the ENTIRE 320x170 area
     -- border, colour bars, a checkerboard, and Japanese text in
     several specified colours -- so you can verify that every part
     of the drawing area works and that specified colours come out
     as specified (watch for red/blue swap, a classic ST7789 issue).

Driver note: this uses the widely used pure-Python ST7789 driver API
-- ST7789(spi, width, height, reset, dc, cs=...). Optional features
(rotation, offsets, backlight) are passed only if the driver accepts
them; if your driver's constructor differs, replace init_display()
only. jpfont.py works with any driver exposing pixel(); its fast
path additionally uses blit_buffer() when the driver provides it.

Files to copy to the ESP32 (e.g. with mpremote):
    main.py, jpfont.py, st7789.py, font16.bin, font_index.bin
  plus the licence/readme file that came with the Shinonome font.
  (st7789.py is the panel-specific driver bundled in this kit;
  without it, `from st7789 import ST7789` fails on the device.)
  (font_index.json is a PC-side by-product for verification; the
  device never loads it -- its index is binary-searched in flash so
  that character lookup costs ~0 RAM. See jpfont.py's RAM budget.)

Generate the font files on your PC first (FULL font, no --chars
subsetting, so JIS Level 1+2 are all covered):
    python3 convert_shinonome.py shnmk16.bdf shnm8x16a.bdf
"""

import time

from machine import Pin, SPI

try:
    from st7789 import ST7789
except ImportError:
    ST7789 = None

from jpfont import JPFont

# ---- CONFIG: matched to the ideaspark ESP32 1.9" LCD board ----
WIDTH = 320          # landscape logical width
HEIGHT = 170         # landscape logical height
ROTATION = 1         # 0-3; 1 or 3 gives landscape on most drivers.
                     # If the image comes out portrait or mirrored,
                     # try the other landscape value (3).
OFFSET_X = 0         # Extra offsets ON TOP of the driver's rotation
OFFSET_Y = 0         # table. The bundled st7789.py already applies
                     # the panel's 35 px GRAM offset (ystart=35 in
                     # landscape, xstart=35 in portrait); leave
                     # these at 0 unless the picture is shifted.
PIN_SCK = 18
PIN_MOSI = 23
PIN_CS = 15
PIN_DC = 2
PIN_RST = 4
PIN_BL = 32          # backlight; set to None if not wired on yours
SPI_ID = 2           # VSPI on classic ESP32
BAUDRATE = 40000000  # 40 MHz, the usual ST7789 ceiling

# RGB565 colours used by the test pattern
WHITE = 0xFFFF
BLACK = 0x0000
RED = 0xF800
GREEN = 0x07E0
BLUE = 0x001F
YELLOW = 0xFFE0
CYAN = 0x07FF
MAGENTA = 0xF81F
GRAY = 0x8410

TEXT = "こんにちは"


def init_display():
    if ST7789 is None:
        raise RuntimeError(
            "st7789 driver not found on the device. "
            "Copy a pure-Python st7789.py driver to the ESP32, "
            "or adjust init_display() for your driver.")
    spi = SPI(SPI_ID, baudrate=BAUDRATE,
              sck=Pin(PIN_SCK), mosi=Pin(PIN_MOSI))
    reset = Pin(PIN_RST, Pin.OUT) if PIN_RST is not None else None
    dc = Pin(PIN_DC, Pin.OUT)
    cs = Pin(PIN_CS, Pin.OUT) if PIN_CS is not None else None
    backlight = Pin(PIN_BL, Pin.OUT) if PIN_BL is not None else None
    if backlight is not None:
        backlight.value(1)
    # Pass the optional settings only if this driver accepts them.
    # Try the full set first, then drop unsupported keywords one
    # group at a time -- keeping `rotation` as long as possible.
    # (The old code retried with NO optional keywords at all, so a
    # driver such as st7789py -- which accepts rotation/backlight
    # but not xstart/ystart -- silently lost rotation=1 and came up
    # portrait, while main.py still draws a 320-wide landscape test.)
    candidates = [
        {"rotation": ROTATION, "xstart": OFFSET_X,
         "ystart": OFFSET_Y, "backlight": backlight},
        {"rotation": ROTATION, "backlight": backlight},
        {"rotation": ROTATION},
        {},
    ]
    last_error = None
    display = None
    for kwargs in candidates:
        kwargs = {k: v for k, v in kwargs.items() if v is not None}
        try:
            display = ST7789(spi, WIDTH, HEIGHT, reset, dc, cs=cs, **kwargs)
            break
        except (TypeError, ValueError) as exc:
            # TypeError: driver does not accept that keyword set.
            # ValueError: driver rejects this size (e.g. st7789py
            # only allows 320x240/240x240/135x240/128x128, so it
            # refuses 320x170). Either way, try the next candidate;
            # if none works, the last error is raised below.
            last_error = exc
    if display is None:
        raise last_error
    # Some drivers take rotation only via a method, not the
    # constructor; re-asserting the same value is a no-op for
    # drivers that already accepted it as a keyword.
    rotate = getattr(display, "rotation", None)
    if callable(rotate):
        try:
            rotate(ROTATION)
        except Exception:
            pass
    return display


def fill_rect(display, x, y, w, h, color):
    """Solid rectangle, using the fastest method the driver offers."""
    if hasattr(display, "fill_rect"):
        display.fill_rect(x, y, w, h, color)
    elif hasattr(display, "blit_buffer"):
        row = bytes(((color >> 8) & 0xFF, color & 0xFF)) * w
        buf = row * h
        display.blit_buffer(buf, x, y, w, h)
    else:
        for yy in range(y, y + h):
            for xx in range(x, x + w):
                display.pixel(xx, yy, color)


def fill_all(display, color):
    if hasattr(display, "fill"):
        display.fill(color)
    else:
        fill_rect(display, 0, 0, WIDTH, HEIGHT, color)


def run_display_test(display, font):
    """Paint the whole 320x170 area; check colours and edges by eye."""
    start = time.ticks_ms()

    # 1) Full-area background + 1px border on the very edge, so any
    #    dead margin or offset error is visible immediately.
    fill_all(display, BLACK)
    fill_rect(display, 0, 0, WIDTH, 1, WHITE)            # top edge
    fill_rect(display, 0, HEIGHT - 1, WIDTH, 1, WHITE)   # bottom edge
    fill_rect(display, 0, 0, 1, HEIGHT, WHITE)           # left edge
    fill_rect(display, WIDTH - 1, 0, 1, HEIGHT, WHITE)   # right edge

    # 2) Colour bars across the full width (y=4..35): each bar must
    #    show its specified colour; red/blue swap shows up here.
    bars = (WHITE, RED, GREEN, BLUE, YELLOW, CYAN, MAGENTA, GRAY)
    bar_w = (WIDTH - 8) // len(bars)
    for i, color in enumerate(bars):
        fill_rect(display, 4 + i * bar_w, 4, bar_w - 2, 32, color)

    # 3) Japanese text in specified colours, spread over the area.
    #    draw_text_fast renders each line into a buffer and blits it
    #    in one transfer, which is the fast path.
    lines = (
        ("こんにちは世界", WHITE),
        ("日本語テスト１２３", RED),
        ("漢字カバー範囲", GREEN),
        ("青黄シアンマゼンタ", BLUE),
        ("第二水準まで対応", YELLOW),
    )
    y = 44
    for text, color in lines:
        font.draw_text_fast(display, text, 8, y, color, background=BLACK)
        y += 18
    # One yellow line re-drawn in cyan/magenta would be wrong; the
    # last two rows below repeat short text in single colours at the
    # bottom corners so colour checks reach the screen edges too.
    font.draw_text_fast(display, "左下", 8, HEIGHT - 20, CYAN,
                        background=BLACK)
    font.draw_text_fast(display, "右下", WIDTH - 40, HEIGHT - 20,
                        MAGENTA, background=BLACK)

    # 4) Checkerboard strip along the bottom (y=HEIGHT-36..-22 is
    #    left to text; use the right-middle gap instead): 8x8 cells.
    cell = 8
    for row in range(2):
        for col in range(8):
            color = WHITE if (row + col) % 2 == 0 else BLACK
            fill_rect(display, WIDTH - 8 - 8 * cell + col * cell,
                      44 + row * cell, cell, cell, color)

    elapsed = time.ticks_diff(time.ticks_ms(), start)
    print("display test drawn in %d ms" % elapsed)
    # If your driver needs an explicit flush, call it here, e.g.:
    # display.show()


def main():
    display = init_display()
    font = JPFont()
    run_display_test(display, font)


if __name__ == "__main__":
    main()
