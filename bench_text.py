"""On-device text-rendering benchmark + correctness check.

Times JPFont.render_line_rgb565 against an inline copy of the
original per-pixel algorithm, using the same JPFont instance,
and verifies both produce byte-identical buffers (this is what
validates the viper stamp path on the device). Also reports
whether the direct index (font_direct.bin) is active.

Background: the full display test in main.py is dominated by
screen fills, so its total barely moves when only text rendering
gets faster; this benchmark isolates the text part. A previous
byte-expansion version measured SLOWER here and ran out of
memory at 18 dots -- this bench is how that was found.

Run in Thonny after transferring jpfont.py (+ font_direct.bin).
"""

import gc
import time

from jpfont import JPFont


def old_render(font, text, color, background=0x0000):
    """The original per-pixel render_line_rgb565."""
    size = font.size
    width = font.text_width(text)
    fg = bytes(((color >> 8) & 0xFF, color & 0xFF))
    bg = bytes(((background >> 8) & 0xFF, background & 0xFF))
    buf = bytearray(width * size * 2)
    base_x = 0
    for char in text:
        cw = font.char_width(char)
        data = font.glyph(char)
        if cw == 0:
            mx = base_x - 5
            if mx < 0:
                mx = 0
            if data:
                for row in range(size):
                    row_off = row * width * 2
                    for col in range(size // 2):
                        if font._bit(data, row, col):
                            off = row_off + (mx + col) * 2
                            if off + 1 < len(buf):
                                buf[off] = fg[0]
                                buf[off + 1] = fg[1]
            continue
        for row in range(size):
            row_off = row * width * 2
            for col in range(cw):
                on = font._bit(data, row, col) if data else 0
                px = fg if on else bg
                off = row_off + (base_x + col) * 2
                buf[off] = px[0]
                buf[off + 1] = px[1]
        base_x += cw
    return bytes(buf), width, size


LINE = "日本語のテキスト表示速度テストです。ABC 0123 ｶﾀｶﾅ"
REPEAT = 10

for size in (16, 18, 20):
    try:
        font = JPFont(size=size)
        mode = "direct" if font._direct is not None else "binary-search"
        a = font.render_line_rgb565(LINE, 0xFFFF, 0x0000)
        b = old_render(font, LINE, 0xFFFF, 0x0000)
        print("size %d (%s): outputs identical: %s"
              % (size, mode, a == b))
        gc.collect()
        t0 = time.ticks_ms()
        for _ in range(REPEAT):
            font.render_line_rgb565(LINE, 0xFFFF, 0x0000)
        t_new = time.ticks_diff(time.ticks_ms(), t0)
        gc.collect()
        t0 = time.ticks_ms()
        for _ in range(REPEAT):
            old_render(font, LINE, 0xFFFF, 0x0000)
        t_old = time.ticks_diff(time.ticks_ms(), t0)
        print("size %d (%s): new %.2f ms/line, old %.2f ms/line"
              % (size, mode, t_new / REPEAT, t_old / REPEAT))
        del font
    except MemoryError:
        print("size %d: MemoryError (mem_free: %d)" % (size, gc.mem_free()))
    gc.collect()
print("mem_free:", gc.mem_free())
