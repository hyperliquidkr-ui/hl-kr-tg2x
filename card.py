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


if __name__ == "__main__":
    import sys
    for t in sys.argv[1:] or ["CRUSOE"]:
        open(f"card_{t}.png", "wb").write(ticker_card(t))
