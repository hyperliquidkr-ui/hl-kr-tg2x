"""Bounded file fallback for X photos in admin previews only."""
import io
import time
from urllib.parse import urlsplit

import requests
from PIL import Image, ImageOps

MAX_BYTES = 12 * 1024 * 1024


class PhotoError(Exception):
    pass


def download(url):
    try:
        u = urlsplit(url)
    except ValueError:
        raise PhotoError("사진 주소 오류") from None
    if u.scheme != "https" or u.netloc != "pbs.twimg.com" or not u.path.startswith("/media/"):
        raise PhotoError("X 원본 사진 주소가 아니어서 직접 다운로드 제외")
    data = bytearray()
    deadline = time.monotonic() + 16
    try:
        with requests.get(url, stream=True, timeout=(4, 6), allow_redirects=False) as r:
            if r.status_code != 200:
                raise PhotoError(f"X 사진 다운로드 HTTP {r.status_code}")
            for chunk in r.iter_content(65536):
                if time.monotonic() > deadline:
                    raise PhotoError("X 사진 다운로드 시간 초과")
                if len(data) + len(chunk) > MAX_BYTES:
                    raise PhotoError("원본 사진 12MB 초과")
                data.extend(chunk)
    except requests.RequestException:
        raise PhotoError("X 사진 다운로드 연결 실패") from None
    return bytes(data)


def prepare(url):
    raw = download(url)
    try:
        with Image.open(io.BytesIO(raw), formats=['JPEG', 'PNG', 'WEBP']) as im:
            w, h = im.size
            if w*h > 24_000_000 or max(w,h) > 20*min(w,h) or getattr(im,'is_animated',False):
                raise PhotoError("지원 범위를 벗어난 크기·비율 또는 움직이는 이미지")
            im.load()
            if im.format == 'JPEG' and im.mode == 'RGB' and w+h <= 10000 and len(raw) < 9_000_000:
                return raw
            im = ImageOps.exif_transpose(im)
            im.thumbnail((3200,3200))
            rgba = im.convert('RGBA')
            rgb = Image.new('RGB', im.size, 'white')
            rgb.paste(rgba, mask=rgba.getchannel('A'))
            for quality in (92, 80, 65):
                buf = io.BytesIO()
                rgb.save(buf, 'JPEG', quality=quality, subsampling=0)
                if buf.tell() < 9_000_000:
                    return buf.getvalue()
    except (Image.DecompressionBombError, OSError, ValueError, SyntaxError, OverflowError):
        raise PhotoError("이미지 형식 또는 디코딩 오류") from None
    raise PhotoError("JPEG 변환 후에도 용량 초과")
