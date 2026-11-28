# esp32-st7789-jp

ideaspark ESP32 開発ボード（1.9 インチ ST7789 LCD 一体型）で、MicroPython から
日本語テキストを表示するためのキットです。パネル専用ドライバ、JIS 第二水準まで
カバーするビットマップフォント、RAM を抑えた高速テキスト描画を含みます。

- 対象ボード: ideaspark ESP32（ESP32-WROOM-32、16MB フラッシュ、ST7789 170×320 LCD 内蔵）
- 表示: 横長 320×170（ドライバの回転設定で横長化）
- フォント: 16 ドットを同梱。18／20 ドットは生成手順を用意（下記）

## 特徴

- **全文字フォント**: 東雲フォントを全グリフ変換し、JIS 第一・第二水準漢字を含む
  7,037 字をサブセットなしで収録
- **低 RAM**: 文字インデックスはフラッシュ上に置き、直接インデックス（または
  二分探索）で参照。全面フレームバッファ（約 109KB）は持たず、描画は行バッファのみ。
  実測では表示テスト後の保持ヒープは約 21.8KB、空きは約 140KB
- **高速描画**: framebuf の blit とパレットによるテキスト描画（スタンプ方式）
  を主経路とし、使えない環境では viper によるドット単位描画、さらに通常の
  Python によるドット単位描画へ自動で切り替わる 3 段構え。フォントを使い
  始めるときに一度だけ見本文字列で出力一致を確認し、一致した場合だけ
  スタンプ方式を使う。表示内容はどの段でも同じで、変わるのは描画速度だけ。
  実測（ms/行）: スタンプ方式 16ドット 66.60／18ドット 65.40／20ドット 74.60、
  viper 使用 66.40／66.60／74.20、viper 無し 340.20／412.90／501.60。
  ドライバの塗りつぶしは複数行チャンク転送。
  全面表示テストは 328 ms（スタンプ方式で計測。main.py のテスト描画内容での値で、描画内容が変われば大きく変動する。初期実装 781 ms）
- **パネル専用ドライバ**: 汎用ドライバが受け付けない 320×170 形状（GRAM 上の
  35px オフセット）に合わせた純 Python ドライバを同梱

## ファイル

| ファイル | 内容 |
|---|---|
| `main.py` | 表示テスト（全面カラー＋日本語）。CONFIG にボード設定入り |
| `st7789.py` | このパネル専用の ST7789 ドライバ（純 Python） |
| `jpfont.py` | 日本語テキスト描画（16／18／20 ドット、半角英数・半角カナ対応） |
| `font16.bin` | 16 ドットフォントデータ（7,037 字） |
| `font_index.bin` | 文字インデックス（二分探索用、全サイズ共通） |
| `font_direct.bin` | 直接インデックス（任意。無い場合は二分探索に自動切替） |
| `convert_shinonome.py` | PC 側のフォント変換ツール（BDF → .bin） |
| `verify_font.py` | 生成フォントの PC 側検証ツール |
| `demo_sizes.py` | 16／18／20 ドットの表示デモ |
| `bench_text.py` | 実機でのテキスト描画ベンチマーク |
| `FONT_LICENSE.txt` | 東雲フォントのライセンス（Public Domain） |

## 使い方

1. `main.py`、`st7789.py`、`jpfont.py`、`font16.bin`、`font_index.bin`
   （任意で `font_direct.bin`）を ESP32 に転送する
2. `main.py` を実行すると、全面カラーの表示テストが表示される

ピン割り当てはボード内蔵配線の通り、main.py の CONFIG に設定済みです
（SCK=18 / MOSI=23 / CS=15 / DC=2 / RST=4 / BL=32、SPI 40MHz）。

自分のアプリから使う場合:

```python
from jpfont import JPFont
font = JPFont(size=16)            # 16 / 18 / 20
font.draw_text_fast(display, "こんにちは世界", 8, 8, 0xFFFF, background=0x0000)
```

`display` は `fill_rect` と `blit_buffer` を持つドライバオブジェクトです。

## ドライバ API（st7789.py）

ドライバは文字表示専用ではなく、点・矩形・画像バッファの描画にも使えます。
フレームバッファを持たない即時描画方式で、呼び出した描画はそのまま画面に
反映されます（`show()` は互換のための空関数です）。

色はすべて 16 ビット RGB565 の整数（例: 赤 `0xF800`、緑 `0x07E0`、青 `0x001F`、
白 `0xFFFF`、黒 `0x0000`）。座標は論理画面の左上が原点で、x が右、y が下です。

### コンストラクタ

```python
ST7789(spi, width, height, reset=None, dc=None, cs=None, backlight=None,
       rotation=0, xstart=None, ystart=None, color_order="RGB",
       inversion=True)
```

- `width` / `height`: 論理サイズ。`rotation` に対応する値でなければ
  `ValueError`（0／2 は 170×320、1／3 は 320×170）
- `backlight`: 指定すると初期化時に HIGH（点灯）にする
- `xstart` / `ystart`: 回転テーブル値への追加オフセット（通常は不要）
- `color_order`: `"RGB"`（既定、このパネル用）または `"BGR"`
- `inversion`: 色反転の有効化（既定 True、このパネルでは必要）
- 属性 `width` / `height`: 現在の論理サイズ（回転に追随）

### メソッド

| メソッド | 仕様 |
|---|---|
| `pixel(x, y, color)` | 1 ドットを描く。画面外の座標は無視される |
| `fill(color)` | 全画面を 1 色で塗る |
| `fill_rect(x, y, w, h, color)` | 矩形を塗る。画面端はクリッピングされ、画面外のみ・`w`/`h` が 0 以下なら何もしない。内部では複数行を最大 8KB のチャンクで転送する |
| `blit_buffer(buf, x, y, w, h)` | RGB565 バッファ（上位バイト先行、行優先、`w*h*2` バイト）を `(x, y)` に描く。画像やスプライト、事前レンダリングした図形の表示に使える。端がはみ出す場合は行ごとにクリッピングされる |
| `rotation(r)` | 引数なしで現在の回転（0〜3）を返す。引数ありで向きを切り替え、`width` / `height` も更新される。0: 縦 170×320、1: 横 320×170、2: 縦（反転）、3: 横（反転） |
| `show()` | 何もしない（即時描画のためフラッシュ不要）。他ドライバ向けコードとの互換用 |

使用例（図形と画像バッファ）:

```python
display.fill(0x0000)                       # 全画面を黒でクリア
display.fill_rect(10, 10, 100, 40, 0xF800) # 赤い矩形
display.pixel(319, 169, 0xFFFF)            # 右下に白点
display.blit_buffer(img, 0, 0, 320, 170)   # RGB565 画像を全画面表示
```

## フォント 18／20 ドットの生成

18／20 ドットの漢字は jiskan24（JIS X 9052 の標準 24 ドットパターン）由来で、
再配布条件が明確でないため、バイナリは同梱していません。変換ツールと手順を
公開していますので、素材フォントを入手のうえ各自で生成してください
（生成結果が本プロジェクトの実機検証済みファイルと一致することを確認済みです）。

必要な素材:

- 東雲フォント 0.9.11（xfonts-shinonome、Public Domain）
  Ubuntu 公式アーカイブの `xfonts-shinonome_0.9.11.orig.tar.gz` から
  `bdf/` 内の shnmk16.bdf、shnm8x16a.bdf、shnm8x16r.bdf、shnm9x18a.bdf、
  shnm9x18r.bdf を使用
- jiskan24.bdf（X.Org font-jis-misc-1.0.3 に収録）

生成コマンド（素材 BDF と同じフォルダで実行）:

```sh
# 16 ドット（同梱の font16.bin もこの手順で生成）
python3 convert_shinonome.py --kana-bdf shnm8x16r.bdf --out font16.bin shnmk16.bdf shnm8x16a.bdf

# 18 ドット
python3 convert_shinonome.py --size 18 --base-bdf jiskan24.bdf --latin-bdf shnm9x18a.bdf --latin-dy 0 --kana-bdf shnm8x16r.bdf --kana-native-bdf shnm9x18r.bdf --out font18.bin shnmk16.bdf shnm8x16a.bdf

# 20 ドット
python3 convert_shinonome.py --size 20 --base-bdf jiskan24.bdf --threshold 0.32 --latin-bdf shnm9x18a.bdf --latin-dy 0 --latin-scale-from 18 --kana-bdf shnm8x16r.bdf --kana-native-bdf shnm9x18r.bdf --kana-scale-from 18 --out font20.bin shnmk16.bdf shnm8x16a.bdf
```

生成された `font18.bin` / `font20.bin` を ESP32 に転送すれば、
`JPFont(size=18)` / `JPFont(size=20)` で使えます。インデックスは全サイズ共通です。

## 実装上の注意（このパネル固有）

- **CS は通信ごとに区切る**: CS を下げっぱなしにするとこのパネルは一切応答せず
  真っ黒になります。ドライバは全トランザクションを CS でフレーミングしています
- **色順は RGB**: BGR 設定では赤と青が入れ替わります
- DC に使われている GPIO2 はストラッピングピンのため、扱いに注意してください

## 変更履歴

- 2026-11-28: `jpfont.py` の描画関数（`_render_plain` / `_render_fb`）が
  描画のたびに結果バッファ全体の複製（`bytes(buf)`）を作っていたのをやめ、
  バッファ（bytearray）をそのまま返すようにしました。描画1回ごとの確保が
  減り、ヒープの断片化が進みにくくなります。呼び出し側は bytearray のまま
  ドライバへ渡せます。描画結果のバイト列は従来と同一です
- 2026-11-27: `st7789.py` の `fill_rect` が使う書き込みバッファを、呼び出しの
  たびに確保する方式から、ドライバ生成時に一度だけ確保して使い回す方式に変更
  しました。従来の方式では、ヒープが断片化した状態（ネットワークを多用する
  アプリなど）で確保に失敗し、MemoryError になることがありました。
  ディスプレイへ書き込むバイト列は従来と同一です

## ライセンス

- コード（`*.py`）: MIT License（`LICENSE` を参照）
- `font16.bin` 等の東雲フォント由来データ: Public Domain
  （`FONT_LICENSE.txt` を参照。再配布・変換・組み込みが自由です）
- 18／20 ドットの生成に使う jiskan24 は X.Org の配布物です。出典と条件は
  X.Org の font-jis-misc パッケージを確認してください
