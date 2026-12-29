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
    """여러 티커를 한 장에: 왼쪽에 큰 'trade' 한 번, 오른쪽에 [TICKER]를 세로로 (6개 넘으면 두 칸). PNG 바이트."""
    if len(tickers) == 1:
        return ticker_card(tickers[0])
    tickers = tickers[:12]
    cols = 1 if len(tickers) <= 6 else 2
    rows = -(-len(tickers) // cols)
    big = _font(int(SIZE * 1.45))
    wl = big.getlength("trade")
    margin, gap_lr, col_gap = 90, 36, 50
    avail_w = W - 2 * margin - wl - gap_lr - col_gap * (cols - 1)
    row_h = (H - 140) / rows
    size = min(SIZE, int(row_h * 0.62))
    while True:
        f = _font(size)
        col_ws = [max(f.getlength(f"[{t}]") for t in tickers[c * rows:(c + 1) * rows]) for c in range(cols)]
        if sum(col_ws) <= avail_w or size <= 24:
            break
        size -= 2
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    # 전체 묶음(trade + 티커 목록)을 가로 가운데에
    total = wl + gap_lr + sum(col_ws) + col_gap * (cols - 1)
    x0 = (W - total) / 2
    bt, bb = big.getbbox("H")[1], big.getbbox("H")[3]
    d.text((x0, H / 2 - (bt + bb) / 2), "trade", font=big, fill=WHITE)
    top, bottom = f.getbbox("H")[1], f.getbbox("H")[3]
    gap = min(row_h, (bottom - top) * 1.9)
    y0 = H / 2 - gap * (rows - 1) / 2 - (top + bottom) / 2
    for i, t in enumerate(tickers):
        c, r = divmod(i, rows)
        x = x0 + wl + gap_lr + sum(col_ws[:c]) + col_gap * c
        d.text((x, y0 + r * gap), f"[{t}]", font=f, fill=YELLOW)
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
