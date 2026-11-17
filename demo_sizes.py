"""Multi-size demo: draw the same screen in 20 / 18 / 16 dots.

Run AFTER main.py's own display test works. It reuses main.py's
board configuration and init_display(), so transfer this file
alongside the updated jpfont.py and the font files (font16.bin /
font18.bin / font20.bin / font_index.bin) and run it the same way
as main.py (Thonny run button, or ``import demo_sizes``).

Sizes: 16 is the native Shinonome font; 18 and 20 are downscaled
on the PC from the native 24-dot jiskan24 originals, which keeps
their strokes much cleaner than the earlier upscale-based set.
"""

from main import init_display
from jpfont import JPFont

WIDTH = 320
HEIGHT = 170

BLACK = 0x0000
WHITE = 0xFFFF
RED = 0xF800
GREEN = 0x07E0
YELLOW = 0xFFE0
CYAN = 0x07FF
MAGENTA = 0xF81F


def main():
    display = init_display()
    display.fill(BLACK)

    f20 = JPFont(size=20)
    f18 = JPFont(size=18)
    f16 = JPFont()  # 16 dots

    f20.draw_text_fast(display, "日本語テスト", 8, 6, WHITE, BLACK)
    f18.draw_text_fast(display, "日本語テスト18ドット", 8, 34,
                       YELLOW, BLACK)
    f16.draw_text_fast(display, "日本語テスト16ドット", 8, 60,
                       CYAN, BLACK)
    f20.draw_text_fast(display, "大きな文字20 ABC ｶﾅ", 8, 84,
                       GREEN, BLACK)
    f16.draw_text_fast(display, "16ドットの本文です。", 8, 112,
                       WHITE, BLACK)
    f18.draw_text_fast(display, "18ドットでも本文が読めます ﾄﾞｯﾄ", 8, 136,
                       MAGENTA, BLACK)

    print("multi-size demo drawn")


main()
