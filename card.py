"""trade[XYZ] 거래 지원 알림용 티커 이미지 (trade[TICKER] 카드)."""
import io
import os

from PIL import Image, ImageDraw, ImageFont

W, H = 1200, 675
BG = (31, 47, 70)
WHITE = (245, 241, 232)
YELLOW = (250, 180, 28)
SIZE = 84
FONT_PATHS = [
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", "Inter-Regular.otf"),
    "/usr/share/fonts/opentype/inter/Inter-Regular.otf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def _font(size):
    for p in FONT_PATHS:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def ticker_card(ticker):
    """'trade[TICKER]' 카드를 PNG 바이트로 돌려준다. 긴 티커는 글자를 줄여 폭에 맞춘다."""
    left, right = "trade", f"[{ticker}]"
    size = SIZE
    while True:
        f = _font(size)
        wl, wr = f.getlength(left), f.getlength(right)
        if wl + wr <= W - 160 or size <= 30:
            break
        size -= 4
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    x = (W - (wl + wr)) / 2
    # 대문자 높이 기준으로 세로 가운데
    top, bottom = f.getbbox("H")[1], f.getbbox("H")[3]
    y = H / 2 - (top + bottom) / 2 + 4
    d.text((x, y), left, font=f, fill=WHITE)
    d.text((x + wl, y), right, font=f, fill=YELLOW)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def tickers_card(tickers):
    """여러 티커를 한 장에 넣는다. 6개까지 한 줄씩, 7~12개는 두 칸으로. PNG 바이트."""
    if len(tickers) == 1:
        return ticker_card(tickers[0])
    tickers = tickers[:12]
    cols = 1 if len(tickers) <= 6 else 2
    rows = -(-len(tickers) // cols)
    col_w = (W - 160) / cols - (40 if cols > 1 else 0)
    row_h = (H - 120) / rows
    size = min(SIZE, int(row_h * 0.62))
    while True:
        f = _font(size)
        widest = max(f.getlength("trade") + f.getlength(f"[{t}]") for t in tickers)
        if widest <= col_w or size <= 24:
            break
        size -= 2
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    top, bottom = f.getbbox("H")[1], f.getbbox("H")[3]
    cap = bottom - top
    gap = min(row_h, cap * 1.9)
    y0 = H / 2 - gap * (rows - 1) / 2 - (top + bottom) / 2 + 4
    # 칸마다 "trade"를 세로로 맞추고, 전체 묶음을 화면 가운데에 둔다
    wl = f.getlength("trade")
    col_ws = [max(wl + f.getlength(f"[{t}]") for t in tickers[c * rows:(c + 1) * rows]) for c in range(cols)]
    spacing = 70
    x0 = (W - (sum(col_ws) + spacing * (cols - 1))) / 2
    for i, t in enumerate(tickers):
        c, r = divmod(i, rows)
        x = x0 + sum(col_ws[:c]) + spacing * c
        y = y0 + r * gap
        d.text((x, y), "trade", font=f, fill=WHITE)
        d.text((x + wl, y), f"[{t}]", font=f, fill=YELLOW)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 2 and sys.argv[1] == "--multi":
        open("card_multi.png", "wb").write(tickers_card(sys.argv[2:]))
        raise SystemExit
    import sys
    for t in sys.argv[1:] or ["CRUSOE"]:
        open(f"card_{t}.png", "wb").write(ticker_card(t))
