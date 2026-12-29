"""Telegram 공지 채널 → X(트위터) 미러 봇 (관리자 DM 승인 후 게시).

GitHub Actions에서 5분마다 실행되고, 한 번 실행되면 RUN_SECS 동안 텔레그램을
long polling 하면서 바로바로 반응한다.

1. 채널에 새 공지가 올라오면 관리자 DM으로 원문을 전달하고 [게시]/[건너뛰기] 버튼을 보낸다.
2. 관리자가 [게시]를 누르면 그 공지를 X에 올린다.

처리한 업데이트는 텔레그램 offset으로 확인하므로 별도의 상태 저장이 필요 없다.
버튼에는 채널 메시지 번호만 담고, 게시할 때 원문을 다시 가져와 쓴다.
(텔레그램은 확인되지 않은 업데이트를 24시간 보관한다.)
"""

import base64
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests
from requests_oauthlib import OAuth1

TG_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TG_CHAT_ID = re.sub(r"^(https?://)?t\.me/", "@", os.environ["TELEGRAM_CHAT_ID"].strip())
if TG_CHAT_ID and not TG_CHAT_ID.startswith(("@", "-")) and not TG_CHAT_ID.isdigit():
    TG_CHAT_ID = "@" + TG_CHAT_ID  # '@' 없이 채널 아이디만 넣은 경우
# 승인 요청을 받을 사람의 텔레그램 숫자 ID. 봇에게 /start를 보내면 봇이 알려준다.
TG_ADMIN_ID = os.environ.get("TELEGRAM_ADMIN_ID", "").strip()
DRY_RUN = os.environ.get("DRY_RUN", "").strip().lower() in ("1", "true", "yes")
# X Premium 계정이면 25000, 아니면 280 (한글은 1글자를 2로 계산하므로 약 140자)
MAX_WEIGHT = int(os.environ.get("X_MAX_WEIGHT") or 280)
# 한 번 실행될 때 텔레그램을 기다리는 시간(초). cron 간격(5분)보다 조금 짧게.
RUN_SECS = 0 if DRY_RUN else int(os.environ.get("RUN_SECS") or 240)
# 앨범(사진 여러 장)이 올라가는 도중이면 일부만 잡힐 수 있어서 잠시 기다렸다 처리한다.
ALBUM_SETTLE_SECS = 20

TG_API = f"https://api.telegram.org/bot{TG_TOKEN}"
X_API = "https://api.x.com/2"


# ---------------------------------------------------------------- Telegram

def http(method, url, **kw):
    """일시적인 네트워크 끊김(Connection reset 등)은 잠시 뒤 두 번까지 다시 시도한다."""
    for attempt in range(3):
        try:
            return requests.request(method, url, **kw)
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))


def tg(method, **params):
    r = http("POST", f"{TG_API}/{method}", json=params, timeout=params.get("timeout", 0) + 30)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method} 실패: {data.get('description')}")
    return data["result"]


SEND_ERRORS = []
APPROVAL_FAILS = {}  # 공지방 글별 승인 요청 실패 횟수
LOOP = {"offset": None, "updates": 0, "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}  # 텔레그램 전송 실패 기록 (watch-state에 저장해 로그 없이도 원인을 볼 수 있게)


def note_error(where, e):
    SEND_ERRORS.append(f"{time.strftime('%m-%d %H:%M', time.gmtime())} {where}: {str(e)[:300]}")
    del SEND_ERRORS[:-10]


def tg_quiet(method, **params):
    try:
        return tg(method, **params)
    except Exception as e:
        print(f"  (무시) {e}")
        if method.startswith("send"):
            note_error(method, e)


def tg_download(file_id):
    path = tg("getFile", file_id=file_id)["file_path"]
    r = requests.get(f"https://api.telegram.org/file/bot{TG_TOKEN}/{path}", timeout=60)
    r.raise_for_status()
    return r.content


def is_target(chat):
    # 숫자 ID(-100...) 또는 공개 채널 아이디(@이름) 둘 다 허용
    if TG_CHAT_ID.startswith("@"):
        return (chat.get("username") or "").lower() == TG_CHAT_ID[1:].lower()
    return str(chat["id"]) == TG_CHAT_ID


def with_hidden_links(text, entities):
    """'여기를 클릭' 같은 숨은 링크(text_link)는 X에서 사라지므로 뒤에 (URL)을 붙인다."""
    links = [e for e in entities or [] if e["type"] == "text_link"]
    if not links:
        return text
    # 텔레그램 offset은 UTF-16 단위다.
    b = text.encode("utf-16-le")
    for e in sorted(links, key=lambda e: e["offset"], reverse=True):
        start, end = e["offset"] * 2, (e["offset"] + e["length"]) * 2
        if b[start:end].decode("utf-16-le").strip() == e["url"]:
            continue
        b = b[:end] + f" ({e['url']})".encode("utf-16-le") + b[end:]
    return b.decode("utf-16-le")


def post_text(msg):
    if "text" in msg:
        return with_hidden_links(msg["text"], msg.get("entities"))
    if "caption" in msg:
        return with_hidden_links(msg["caption"], msg.get("caption_entities"))
    return ""


# 공지방 글 끝의 커뮤니티 링크 푸터. X에는 빼고 올린다.
#   🌧Hyperliquid_KR
#   공지방 | 채팅방 | X | 웹사이트 (숨은 링크가 펼쳐지면 '공지방 (https://t.me/...) | ...')
FOOTER_RE = re.compile(r"\s*(?:\n[^\n]*Hyperliquid_KR[^\n]*)?\n[^\n]*공지방[^\n]*채팅방[^\n]*\s*$")


def strip_footer(text):
    return FOOTER_RE.sub("", "\n" + text).strip()


def has_content(msgs):
    return any(strip_footer(post_text(m)) or m.get("photo") for m in msgs)


# ---------------------------------------------------------------- X

def x_auth():
    return OAuth1(
        os.environ["X_API_KEY"],
        os.environ["X_API_SECRET"],
        os.environ["X_ACCESS_TOKEN"],
        os.environ["X_ACCESS_TOKEN_SECRET"],
    )


class DuplicateTweet(Exception):
    pass


def x_upload_image(content, auth):
    r = requests.post(
        f"{X_API}/media/upload",
        auth=auth,
        files={"media": ("image.jpg", content, "image/jpeg")},
        data={"media_category": "tweet_image", "media_type": "image/jpeg"},
        timeout=120,
    )
    if r.status_code >= 300:
        raise RuntimeError(f"X 이미지 업로드 실패 ({r.status_code}): {r.text}")
    return r.json()["data"]["id"]


def x_upload_video(content, auth, mime="video/mp4"):
    """영상·GIF(텔레그램은 GIF를 mp4로 바꿔 둔다)를 X에 나눠 올리고 처리 완료까지 기다린다."""
    def check(r, step):
        if r.status_code >= 300:
            raise RuntimeError(f"X 영상 업로드 {step} 실패 ({r.status_code}): {r.text[:300]}")
        return r.json() if r.text else {}

    init = check(requests.post(f"{X_API}/media/upload/initialize", auth=auth, timeout=60, json={
        "media_type": mime, "total_bytes": len(content), "media_category": "tweet_video"}), "시작")
    media_id = init["data"]["id"]
    step = 4 * 1024 * 1024
    for i, off in enumerate(range(0, len(content), step)):
        check(requests.post(f"{X_API}/media/upload/{media_id}/append", auth=auth, timeout=120,
                            files={"media": ("chunk", content[off:off + step], "application/octet-stream")},
                            data={"segment_index": str(i)}), "전송")
    info = check(requests.post(f"{X_API}/media/upload/{media_id}/finalize", auth=auth, timeout=60), "마무리")
    info = (info.get("data") or {}).get("processing_info")
    for _ in range(40):  # 영상 처리(인코딩)가 끝날 때까지 최대 몇 분 기다린다
        if not info or info.get("state") == "succeeded":
            return media_id
        if info.get("state") == "failed":
            raise RuntimeError(f"X 영상 처리 실패: {info.get('error')}")
        time.sleep(max(1, int(info.get("check_after_secs", 3))))
        status = check(requests.get(f"{X_API}/media/upload", auth=auth, timeout=30,
                                    params={"command": "STATUS", "media_id": media_id}), "상태 확인")
        info = (status.get("data") or {}).get("processing_info")
    raise RuntimeError("X 영상 처리가 너무 오래 걸립니다")


def x_tweet(text, auth, media_ids=None, reply_to=None, quote_id=None):
    body = {"text": text}
    if media_ids:
        body["media"] = {"media_ids": media_ids}
    if reply_to:
        body["reply"] = {"in_reply_to_tweet_id": reply_to}
    if quote_id:
        body["quote_tweet_id"] = quote_id
    r = requests.post(f"{X_API}/tweets", auth=auth, json=body, timeout=30)
    if r.status_code == 403 and "duplicate" in r.text.lower():
        raise DuplicateTweet(r.text)
    if r.status_code >= 300:
        detail = r.text.lower()
        if quote_id and r.status_code == 403 and "only reply to or quote" in detail:
            raise QuoteFailed("QUOTE_DENIED")
        if "maximum of one cashtag" in detail:
            raise RuntimeError("CASHTAG_LIMIT")
        raise RuntimeError(f"HTTP {r.status_code}")
    return r.json()["data"]["id"]


# ---------------------------------------------------------------- 글자 수 계산 / 나누기

# X는 링크를 길이와 상관없이 23으로 센다. 도메인만 쓴 링크도 잡도록 넓게 매칭한다
# (넉넉하게 세는 쪽은 안전하다).
URL_RE = re.compile(r"(?:https?://|www\.)\S+|\b(?:[\w-]+\.)+[a-zA-Z]{2,}(?:/\S*)?")


def _char_weight(ch):
    c = ord(ch)
    if c <= 4351 or 8192 <= c <= 8205 or 8208 <= c <= 8223 or 8242 <= c <= 8247:
        return 1
    return 2  # 한글, 한자, 이모지 등


def weight(s):
    total, pos = 0, 0
    for m in URL_RE.finditer(s):
        total += sum(map(_char_weight, s[pos:m.start()])) + 23
        pos = m.end()
    return total + sum(map(_char_weight, s[pos:]))


def split_text(text, limit, seps=("\n\n", "\n", " ")):
    """문단 → 줄 → 단어 → 글자 순으로 가능한 큰 단위로 나눈다."""
    text = text.strip()
    if not text:
        return []
    if weight(text) <= limit:
        return [text]
    if not seps:
        out, cur = [], ""
        for ch in text:
            if weight(cur + ch) > limit:
                out.append(cur)
                cur = ch
            else:
                cur += ch
        return out + [cur]
    sep, rest = seps[0], seps[1:]
    out, cur = [], ""
    for part in text.split(sep):
        cand = part if not cur else cur + sep + part
        if weight(cand) <= limit:
            cur = cand
            continue
        if weight(part) <= limit:
            out.append(cur)
            cur = part
        else:
            # 너무 긴 덩어리는 앞 내용과 이어서 더 작은 단위로 나눠 앞 트윗을 꽉 채운다
            sub = split_text(cand, limit, rest)
            out.extend(sub[:-1])
            cur = sub[-1] if sub else ""
    if cur:
        out.append(cur)
    return [c.strip() for c in out if c.strip()]


# ---------------------------------------------------------------- X 게시

# 공지 끝의 원문 X 링크. X에는 링크 대신 원문 인용으로 올린다 (링크가 들어간 글은 X 요금이 훨씬 비쌈).
X_STATUS_RE = re.compile(r"https?://(?:www\.)?(?:x|twitter)\.com/\w+/status/(\d+)\S*")


def split_quote(text):
    """마지막 원문 X 링크를 본문에서 빼고 (본문, 인용할 글 번호)를 돌려준다. 없으면 (본문, None)."""
    links = list(X_STATUS_RE.finditer(text))
    if not links:
        return text, None
    m = links[-1]
    rest = (text[:m.start()] + text[m.end():]).strip()
    return re.sub(r"\n{3,}", "\n\n", rest), m.group(1)


# 달러 금액과 링크는 그대로 둔다. 두 번째 티커부터 기호만 제거하고 관리자에게 다시 확인한다.
SYMBOL = re.compile(r"https?://\S+|www\.\S+|(?<![A-Za-z0-9_])\$[A-Za-z][A-Za-z0-9_]*", re.I | re.ASCII)


def x_copy(msgs):
    original = "\n".join(t for t in (strip_footer(post_text(m)) for m in msgs) if t)
    count = 0

    def replace(match):
        nonlocal count
        token = match.group()
        if not token.startswith("$"):
            return token
        count += 1
        return token if count == 1 else token[1:]

    final = SYMBOL.sub(replace, original)
    if final == original:
        return final, ""
    media = []
    for msg in msgs:
        item = msg.get("video") or msg.get("animation") or (msg.get("photo") or [{}])[-1]
        media.append(item.get("file_unique_id") or item.get("file_id"))
    data = json.dumps([original, final, media, MAX_WEIGHT], ensure_ascii=False).encode()
    return final, hashlib.sha256(data).hexdigest()[:20]


def confirm_copy(btn, ids, dm, final, fingerprint):
    data = encode_ids(ids)
    if len(f"fix{fingerprint}:{data}") > 64:
        if ids != list(range(ids[0], ids[-1] + 1)):
            raise ValueError("앨범 번호 확인 필요")
        data = f"{ids[0]}-{ids[-1]}"
    if dm and len(f"fix{fingerprint}:{data};{dm}") <= 64:
        data += ";" + dm
    preview = ("X용 수정안입니다. 첫 종목 기호만 유지했습니다. 공지방 원문은 유지됩니다. "
               "마지막 X 링크는 인용으로 올리고, 인용 권한이 거절된 경우에만 링크로 올립니다.\n\n" + final)
    # Stay under Telegram's message limit even for pairs of UTF-16 units.
    while len(preview) > 1900:
        tg("sendMessage", chat_id=TG_ADMIN_ID, text=preview[:1900], disable_web_page_preview=True)
        preview = preview[1900:]
    tg("editMessageText", chat_id=TG_ADMIN_ID, message_id=btn["message_id"],
       text=preview, disable_web_page_preview=True, reply_markup={"inline_keyboard": [[
           {"text": "수정안으로 X에 게시", "callback_data": f"fix{fingerprint}:{data}"},
           {"text": "건너뛰기", "callback_data": f"no:{data}"},
       ]]})


def mirror(msgs, auth, approved=""):
    """수정한 X 문구는 별도의 승인을 받아야 전송할 수 있다."""
    full, fingerprint = x_copy(msgs)
    if fingerprint != approved:
        raise ValueError("수정안 승인 필요")
    text, quote_id = split_quote(full)
    photos = [m["photo"][-1]["file_id"] for m in msgs if m.get("photo")][:4]
    # X는 사진과 영상을 한 트윗에 섞을 수 없어서, 영상·GIF가 있으면 그 하나만 붙인다
    video = next((m.get("video") or m.get("animation") for m in msgs if m.get("video") or m.get("animation")), None)
    skipped = [k for m in msgs for k in ("document", "poll") if k in m]
    if skipped:
        print(f"  ! 지원하지 않는 첨부({', '.join(skipped)})는 빼고 올립니다")
    chunks = split_text(text if quote_id else full, MAX_WEIGHT) or [""]

    print(f"  트윗 {len(chunks)}개, 사진 {len(photos)}장, 영상 {'있음' if video else '없음'}, 인용: {quote_id or '없음'}")
    for i, c in enumerate(chunks):
        print(f"  --- [{i + 1}] (weight {weight(c)}/{MAX_WEIGHT})")
    if DRY_RUN:
        return None, None

    media_ids, media_note = [], ""
    if video:
        try:
            media_ids = [x_upload_video(tg_download(video["file_id"]), auth, video.get("mime_type") or "video/mp4")]
        except Exception as e:  # 영상이 실패하면 사진(있으면)이나 글만이라도 올린다
            print(f"  ! 영상 첨부 실패: {e}")
            note_error("X 영상 첨부", e)
            media_note = ", 영상 첨부 실패"
    if not media_ids:
        media_ids = [x_upload_image(tg_download(f), auth) for f in photos]
    if quote_id:
        try:
            first = post_thread(chunks, auth, media_ids, quote_id)
            mode = "원문 인용" + media_note
        except QuoteFailed as e:
            # 인용 게시가 막혀 있으면 원래대로 원문 링크를 넣어 올린다
            print(f"  ! 인용 게시 실패, 링크 포함으로 다시 올립니다: {e}")
            first = post_thread(split_text(full, MAX_WEIGHT) or [""], auth, media_ids)
            mode = "링크 포함 — 인용 게시가 거부됨" + media_note
    else:
        first = post_thread(chunks, auth, media_ids)
        mode = "일반" + media_note
    return (f"https://x.com/i/status/{first}", mode) if first else (None, None)


class QuoteFailed(Exception):
    pass


def post_thread(chunks, auth, media_ids, quote_id=None):
    """나눠진 글을 스레드로 올리고 첫 트윗 번호를 돌려준다. 이미 올라간 내용이면 None."""
    first = reply_to = None
    for i, chunk in enumerate(chunks):
        try:
            if i == 0 and quote_id:
                reply_to = x_tweet(chunk, auth, media_ids, quote_id=quote_id)
            else:
                reply_to = x_tweet(chunk, auth, media_ids if i == 0 else None, reply_to)
            first = first or reply_to
            print(f"  ✓ 게시됨: https://x.com/i/status/{reply_to}", flush=True)
        except DuplicateTweet:
            print("  - 이미 올라간 내용이라 건너뜁니다")
            if i == 0 and len(chunks) == 1:
                return None
            raise RuntimeError("PARTIAL_THREAD")
        except Exception as exc:
            if first:
                raise RuntimeError("PARTIAL_THREAD") from exc
            raise
    return first


# ---------------------------------------------------------------- 승인 흐름

def encode_ids(ids):
    s = ",".join(map(str, ids))
    return s if len(s) <= 60 else f"{ids[0]}-{ids[-1]}"  # callback_data는 64바이트 제한


def decode_ids(s):
    if "-" in s:
        a, b = map(int, s.split("-"))
        return list(range(a, b + 1))
    return [int(x) for x in s.split(",")]


def ask_approval(msgs):
    ids = [m["message_id"] for m in msgs]
    print(f"[새 공지 #{ids[0]}] 관리자에게 승인 요청", flush=True)
    if DRY_RUN:
        return
    fwd = tg("forwardMessages", chat_id=TG_ADMIN_ID, from_chat_id=msgs[0]["chat"]["id"], message_ids=ids)
    data = encode_ids(ids)
    # 버튼을 누르면 DM에서 지울 수 있게, 전달된 메시지 위치(첫 번호+개수)도 버튼에 담는다
    dm = f";{fwd[0]['message_id']}+{len(fwd)}" if fwd else ""
    if len(f"ok:{data}{dm}") <= 64:
        data += dm
    tg("sendMessage", chat_id=TG_ADMIN_ID,
       text="⬆️ 위 공지를 X(트위터)에 올릴까요?",
       reply_markup={"inline_keyboard": [[
           {"text": "✅ X에 게시", "callback_data": f"ok:{data}"},
           {"text": "❌ 건너뛰기", "callback_data": f"no:{data}"},
       ]]})
    print(f"[승인 요청 전송 완료 #{ids[0]}]", flush=True)


def fetch_posts(ids):
    """채널 원문을 관리자 DM으로 잠깐 전달해 내용을 읽고 바로 지운다."""
    msgs = []
    for i in ids:
        try:
            m = tg("forwardMessage", chat_id=TG_ADMIN_ID, from_chat_id=TG_CHAT_ID,
                   message_id=i, disable_notification=True)
        except RuntimeError as e:
            if "not found" in str(e).lower():
                continue  # 원본이 지워졌거나 앨범 번호 범위에 없는 메시지
            raise
        msgs.append(m)
        tg_quiet("deleteMessage", chat_id=TG_ADMIN_ID, message_id=m["message_id"])
    return msgs


# 봇이 직접 공지방에 올린 글. 혹시 channel_post로 다시 들어와도 승인 요청을 두 번 보내지 않게 한다.
PUBLISHED = set()


def delete_dm(ids):
    """처리가 끝난 메시지를 DM에서 지워 대화방을 깔끔하게 유지한다."""
    ids = sorted({i for i in ids if i})
    if ids:
        tg_quiet("deleteMessages", chat_id=TG_ADMIN_ID, message_ids=ids)


def toast(cq, text):
    tg_quiet("answerCallbackQuery", callback_query_id=cq["id"], text=text)


def handle_publish(cq, action, ids):
    """트렌드 리포트 초안의 [공지방에 게시]/[건너뛰기] 버튼."""
    btn = cq.get("message") or {}
    preview = ids + [btn.get("message_id")]

    def set_buttons(row):
        tg_quiet("editMessageReplyMarkup", chat_id=TG_ADMIN_ID, message_id=btn.get("message_id"),
                 reply_markup={"inline_keyboard": [row] if row else []})

    if action == "skip":
        toast(cq, "건너뛰었습니다")
        delete_dm(preview)
        return True

    # An album has a separate confirmation message, so only accept albums
    # created by the four-link composer. Never silently change approved text.
    if action == "album4":
        if not ids or btn.get("message_id") in ids:
            toast(cq, "앨범 초안을 다시 확인해 주세요.")
            return True
    else:
        from trends import has_footer_links
        if btn.get("message_id") not in ids or not has_footer_links(btn):
            toast(cq, "이전 푸터이거나 링크 확인 불가. 새 초안을 만들어 승인해 주세요.")
            return True

    set_buttons(None)  # 버튼이 공지방 글에 같이 복사되지 않게 먼저 뗀다
    try:
        posted = tg("copyMessages", chat_id=TG_CHAT_ID, from_chat_id=TG_ADMIN_ID, message_ids=ids)
        channel = tg("getChat", chat_id=TG_CHAT_ID)
    except Exception as e:
        print(f"  ✗ {e}")
        toast(cq, "⚠️ 공지방 게시 실패")
        tg_quiet("editMessageReplyMarkup", chat_id=TG_ADMIN_ID, message_id=btn.get("message_id"),
                 reply_markup=btn.get("reply_markup"))
        tg_quiet("sendMessage", chat_id=TG_ADMIN_ID,
                 text=f"⚠️ 공지방 게시 실패 — 버튼을 다시 누르면 재시도합니다\n\n{str(e)[:500]}\n\n"
                      "봇에게 공지방 '메시지 게시' 권한이 있는지 /status 로 확인해 주세요.")
        return False
    PUBLISHED.update(p["message_id"] for p in posted)
    first = posted[0]["message_id"]
    toast(cq, "✅ 공지방에 게시했습니다")
    delete_dm(preview)
    print(f"  ✓ 공지방 게시: #{first}", flush=True)
    # 이어서 X 게시 승인 요청
    ask_approval([{"message_id": p["message_id"], "chat": {"id": channel["id"]}} for p in posted])
    return True


def handle_callback(cq, auth):
    btn = cq.get("message") or {}
    if str(cq["from"]["id"]) != TG_ADMIN_ID:
        tg_quiet("answerCallbackQuery", callback_query_id=cq["id"], text="권한이 없습니다")
        return True
    action, _, data = (cq.get("data") or "").partition(":")
    if action == "noop" or not data:
        tg_quiet("answerCallbackQuery", callback_query_id=cq["id"])
        return True
    data, _, dm = data.partition(";")
    ids = decode_ids(data)
    if action in ("pub", "album4", "skip"):
        print(f"[공지방 게시 응답: {action}]")
        return True if DRY_RUN else handle_publish(cq, action, ids)
    if action not in ("ok", "no") and not re.fullmatch("fix[0-9a-f]{20}", action):
        toast(cq, "지원하지 않는 요청입니다")
        return True
    label = "수정안 확인" if action.startswith("fix") else action
    print(f"[승인 응답: {label} #{ids[0]}]", flush=True)
    if DRY_RUN:
        return True

    # 승인 요청 메시지 + 그 위에 전달된 공지 (처리 후 DM에서 지운다)
    first, _, count = dm.partition("+")
    request = [btn.get("message_id")] + (
        list(range(int(first), int(first) + int(count))) if first.isdigit() and count.isdigit() else [])

    if action == "no":
        print(f"[X 건너뜀 #{ids[0]}]", flush=True)
        toast(cq, "건너뛰었습니다")
        delete_dm(request)
        return True

    try:
        msgs = fetch_posts(ids)
        if not msgs:
            print(f"[원문 미확인 #{ids[0]}]", flush=True)
            toast(cq, "채널에서 원본 공지를 찾을 수 없어 건너뛰었습니다")
            delete_dm(request)
            return True
        final, fingerprint = x_copy(msgs)
        if fingerprint and action != "fix" + fingerprint:
            confirm_copy(btn, ids, dm, final, fingerprint)
            print(f"[수정안 승인 대기 #{ids[0]}]", flush=True)
            toast(cq, "수정안을 확인해 주세요")
            return True
        if not fingerprint and action != "ok":
            toast(cq, "원문이 변경되어 게시하지 않았습니다")
            tg_quiet("editMessageText", chat_id=TG_ADMIN_ID, message_id=btn["message_id"],
                     text="원문이 변경되어 이 수정안의 승인을 중단했습니다.")
            return True
        # Remove this approval before any upload. A repeated callback cannot
        # successfully remove the same keyboard again.
        tg("editMessageReplyMarkup", chat_id=TG_ADMIN_ID, message_id=btn["message_id"],
           reply_markup={"inline_keyboard": []})
        url, mode = mirror(msgs, auth, fingerprint)
        outcome = url if url else "duplicate"
        print(f"[X 결과 #{ids[0]}] {outcome}", flush=True)
    except Exception as e:
        # Do not expose transport details or invite a blind retry after an uncertain POST.
        reason = str(e)
        if not re.fullmatch(r"HTTP [0-9]{3}|PARTIAL_THREAD|CASHTAG_LIMIT", reason):
            reason = "UNCONFIRMED"
        print(f"  ✗ X 게시 실패 {reason}", flush=True)
        toast(cq, "⚠️ X 게시 결과 확인 필요")
        tg_quiet("editMessageText", chat_id=TG_ADMIN_ID, message_id=btn.get("message_id"),
                 text=f"⚠️ 공지 #{ids[0]}의 X 게시 결과를 확인하세요. 중복 방지를 위해 재전송을 보류했습니다.\n{reason}")
        return False
    toast(cq, f"✅ X에 게시했습니다 ({mode})" if url else "이미 X에 올라간 내용입니다")
    delete_dm(request)
    return True


def status_report():
    """설정 점검 결과. 로그를 보지 않아도 무엇이 문제인지 알 수 있게 한다."""
    lines = [f"• 채널 설정값: {TG_CHAT_ID or '(비어 있음)'}"]
    try:
        chat = tg("getChat", chat_id=TG_CHAT_ID)
        lines.append(f"• 채널 찾음: {chat.get('title')} ✅")
        me = tg("getMe")
        member = tg("getChatMember", chat_id=TG_CHAT_ID, user_id=me["id"])
        if member["status"] in ("administrator", "creator"):
            lines.append(f"• 봇(@{me['username']})이 채널 관리자 ✅")
            if member.get("can_post_messages") is False:
                lines.append("• 공지방 '메시지 게시' 권한 없음 ❌ → 채널 관리자 설정에서 봇에게 게시 권한을 켜 주세요")
            else:
                lines.append("• 공지방 '메시지 게시' 권한 ✅")
        else:
            lines.append(f"• 봇(@{me['username']})이 채널 관리자가 아닙니다 ❌ → 채널 관리자로 추가해 주세요")
    except Exception as e:
        lines.append(f"• 채널 확인 실패 ❌ ({e})\n  → 봇이 채널 관리자인지, TELEGRAM_CHAT_ID가 맞는지 확인해 주세요")
    lines.append("• 공지 초안: 공지방 | 채팅방 | X | 웹사이트 (고정 메시지와 별도로 자동 적용)")
    lines.append(f"• 관리자 ID: {TG_ADMIN_ID or '(비어 있음) ❌'}")
    if TG_ADMIN_ID:
        try:
            pinned = tg("getChat", chat_id=TG_ADMIN_ID).get("pinned_message") or {}
            ptext = pinned.get("text") or pinned.get("caption") or ""
            ents = pinned.get("entities") or pinned.get("caption_entities") or []
            if not pinned:
                lines.append("• DM 고정 푸터: 고정된 메시지 없음 ❌\n"
                             "  → 푸터 메시지를 이 대화에 보내고, 그 메시지에 답장으로 /footer 를 보내 주세요")
            elif "Hyperliquid_KR" not in ptext:
                lines.append(f"• DM 고정 푸터: 고정된 메시지가 푸터가 아님 ❌ (\"{ptext[:30]}…\")\n"
                             "  → 푸터 메시지에 답장으로 /footer 를 보내 주세요")
            else:
                n = sum(e["type"] == "custom_emoji" for e in ents)
                lines.append(f"• DM 고정 푸터: 찾음 ✅ (커스텀 이모지 {n}개, 링크 "
                             f"{sum(e['type'] == 'text_link' for e in ents)}개)")
        except Exception as e:
            lines.append(f"• DM 고정 푸터: 확인 실패 ({e})")
    x_keys = ["X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET"]
    missing = [k for k in x_keys if not os.environ.get(k)]
    lines.append("• X 키 4개 ✅" if not missing else f"• X 키 없음 ❌: {', '.join(missing)}")
    return "\n".join(lines)


def set_footer(msg):
    """/footer 를 답장으로 보낸 메시지를 봇이 직접 고정한다. 트렌드 초안의 푸터로 쓰인다."""
    target = msg.get("reply_to_message")
    chat = msg["chat"]["id"]
    if not target:
        tg_quiet("sendMessage", chat_id=chat,
                 text="푸터로 쓸 메시지를 길게 눌러 '답장'을 고른 뒤 /footer 를 보내 주세요.")
        return
    ftext = target.get("text") or target.get("caption") or ""
    ents = target.get("entities") or target.get("caption_entities") or []
    try:
        tg("pinChatMessage", chat_id=chat, message_id=target["message_id"], disable_notification=True)
    except Exception as e:
        tg_quiet("sendMessage", chat_id=chat, text=f"⚠️ 고정 실패: {e}")
        return
    n = sum(e["type"] == "custom_emoji" for e in ents)
    warn = "" if "Hyperliquid_KR" in ftext else "\n⚠️ 메시지에 'Hyperliquid_KR'이 없어 푸터로 인식되지 않습니다."
    tg_quiet("sendMessage", chat_id=chat, reply_to_message_id=target["message_id"],
             text=f"📌 이 메시지를 푸터로 고정했습니다 (커스텀 이모지 {n}개, 링크 "
                  f"{sum(e['type'] == 'text_link' for e in ents)}개).\n다음 트렌드 리포트부터 이 푸터가 붙습니다.{warn}")


def handle_write(msg):
    """관리자가 보낸 X·웹사이트 링크로 공지방 스타일 초안을 써 준다 (writer.py)."""
    import writer  # Claude·X 조회 코드는 글쓰기 요청이 올 때만 불러온다

    reply = msg.get("reply_to_message") or {}
    prev = strip_footer(post_text(reply)) if (reply.get("from") or {}).get("is_bot") else ""
    print(f"[글쓰기 요청] 이전 초안 {'있음' if prev else '없음'}")
    try:
        writer.handle(msg, post_text(msg), prev)
    except Exception as e:
        print(f"  ✗ 초안 작성 실패: {e}")
        note_error("DM 링크 초안", e)
        tg_quiet("sendMessage", chat_id=TG_ADMIN_ID, text=f"⚠️ 초안 작성 실패\n\n{str(e)[:500]}")


def handle_dm(msg):
    text = msg.get("text") or ""
    if msg["chat"]["type"] != "private":
        return
    uid = str(msg["from"]["id"])
    if not text.startswith(("/start", "/id", "/status", "/footer")):
        if TG_ADMIN_ID and uid == TG_ADMIN_ID and not DRY_RUN:
            handle_write(msg)
        return
    if text.startswith("/footer"):
        print(f"[DM /footer] user {uid}")
        if not DRY_RUN and TG_ADMIN_ID and uid == TG_ADMIN_ID:
            set_footer(msg)
        return
    print(f"[DM {text.split()[0]}] user {uid}")
    if DRY_RUN:
        return
    if TG_ADMIN_ID and uid == TG_ADMIN_ID:
        reply = "✅ 관리자로 등록되어 있습니다. 새 공지가 올라오면 여기로 승인 요청이 옵니다.\n\n"
    else:
        reply = (f"회원님의 텔레그램 ID는\n\n{uid}\n\n입니다. 이 숫자를 GitHub Secrets의 "
                 "TELEGRAM_ADMIN_ID에 넣으면 새 공지마다 여기로 승인 요청이 옵니다.\n\n")
    if not TG_ADMIN_ID or uid == TG_ADMIN_ID:
        reply += "[설정 점검]\n" + status_report()
    tg_quiet("sendMessage", chat_id=msg["chat"]["id"], text=reply)


# ---------------------------------------------------------------- 예약 실행

# GitHub 예약 실행(cron)은 자주 늦거나 건너뛴다. 항상 켜져 있는 이 봇이 시간에 맞춰 직접 실행시킨다.
# (워크플로, UTC 시, 분) — 한국 시간 = UTC + 9
SCHEDULES = [
    ("trends.yml", 0, 0), ("trends.yml", 6, 0), ("trends.yml", 12, 0), ("trends.yml", 18, 0),
    # ("scorecard.yml", 13, 30),  # 오늘의 성적표: 관리자 요청으로 중단 (다시 켜려면 주석 해제 + 워크플로 활성화)
]
SCHEDULE_WINDOW = timedelta(minutes=50)  # 이 시간 안에 이미 실행된 게 없으면 실행시킨다
GH_REPO = os.environ.get("GITHUB_REPOSITORY", "")
GH_TOKEN = os.environ.get("GH_TOKEN", "")
TRIGGERED = set()


def gh_api(method, path, **kw):
    r = requests.request(method, f"https://api.github.com/repos/{GH_REPO}/{path}", timeout=30,
                         headers={"Authorization": f"Bearer {GH_TOKEN}", "Accept": "application/vnd.github+json"}, **kw)
    if r.status_code >= 300:
        raise RuntimeError(f"GitHub {path} 실패 ({r.status_code}): {r.text[:200]}")
    return r.json() if r.text else {}


def run_due_workflows(now=None):
    if DRY_RUN or not (GH_REPO and GH_TOKEN):
        return
    now = now or datetime.now(timezone.utc)
    for wf, hour, minute in SCHEDULES:
        slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if slot > now:
            slot -= timedelta(days=1)
        if now - slot >= SCHEDULE_WINDOW or (wf, slot) in TRIGGERED:
            continue
        try:
            since = slot.strftime("%Y-%m-%dT%H:%M:%SZ")
            runs = gh_api("GET", f"actions/workflows/{wf}/runs", params={"created": f">={since}", "per_page": 1})
            if not runs.get("total_count"):
                gh_api("POST", f"actions/workflows/{wf}/dispatches", json={"ref": "main"})
                print(f"[예약 실행] {wf} ({since})")
            TRIGGERED.add((wf, slot))
        except Exception as e:
            print(f"  ! 예약 실행 확인 실패 ({wf}): {e}")


# ---------------------------------------------------------------- 계정 추적

# 이 계정들의 새 원글(답글·리포스트 제외)을 10분마다 확인해, 공지방 스타일 초안을 버튼과 함께 DM으로 보낸다.
# "계정" 또는 "계정:hype" (Hyperliquid 관련 글만), "계정:strict" (뉴스 계정: 큰 1차 소식만), 함께 쓰려면 "계정:hype:strict"
_WATCH = [a.strip().lstrip("@").split(":") for a in os.environ.get("WATCH_ACCOUNTS", "").split(",") if a.strip()]
WATCH_ACCOUNTS = [w[0] for w in _WATCH]
WATCH_HYPE_ONLY = {w[0] for w in _WATCH if "hype" in [f.lower() for f in w[1:]]}
WATCH_STRICT = {w[0] for w in _WATCH if "strict" in [f.lower() for f in w[1:]]}
HYPE_RE = re.compile(r"\$HYPE\b|\bHYPE\b|(?i:hyperliquid|\bHIP-?\d|hyperevm|hypercore|하이퍼리퀴드)")
# 텔레그램 공개 채널도 웹 미리보기(t.me/s/채널)로 새 글을 확인한다
WATCH_TG_CHANNELS = [c.strip().lstrip("@") for c in os.environ.get("WATCH_TG_CHANNELS", "").split(",") if c.strip()]
WATCH_EVERY = 600
WATCH_BRANCH, WATCH_FILE = "watch-state", "watch.json"  # 마지막으로 본 글 번호 (봇 실행이 바뀌어도 이어지게)
_watch_next = [0.0]


def gh_raw(method, path, **kw):
    return requests.request(method, f"https://api.github.com/repos/{GH_REPO}/{path}", timeout=30,
                            headers={"Authorization": f"Bearer {GH_TOKEN}",
                                     "Accept": "application/vnd.github+json"}, **kw)


def load_watch_state():
    """(상태 dict, 파일 sha). 저장용 브랜치가 없으면 main에서 만든다."""
    r = gh_raw("GET", f"contents/{WATCH_FILE}", params={"ref": WATCH_BRANCH})
    if r.status_code == 200:
        body = r.json()
        return json.loads(base64.b64decode(body["content"]).decode()), body["sha"]
    if gh_raw("GET", f"git/ref/heads/{WATCH_BRANCH}").status_code == 404:
        main_sha = gh_api("GET", "git/ref/heads/main")["object"]["sha"]
        gh_api("POST", "git/refs", json={"ref": f"refs/heads/{WATCH_BRANCH}", "sha": main_sha})
    return {}, None


SENT_HOURS = 72  # 이 기간 안에 보낸 소식은 다시 보내지 않는다


def recent_proposals(state):
    """최근 3일간 보낸 소식 [(id, quoted_id, 요약)]: 트렌드 리포트 기록 + 계정·채널 추적 기록."""
    out = []
    try:
        r = gh_raw("GET", "contents/history.json", params={"ref": "trends-state"})
        if r.status_code == 200:
            cutoff = time.time() - SENT_HOURS * 3600
            for h in json.loads(base64.b64decode(r.json()["content"]).decode()):
                if h.get("ts", 0) >= cutoff:
                    out.append((h.get("id"), h.get("quoted_id"), h.get("summary", "")))
    except Exception as e:
        print(f"  ! 트렌드 기록 읽기 실패: {e}")
    out += [(x.get("id"), None, x.get("summary", "")) for x in state.get("sent", [])]
    return out


def remember_sent(state, pid, summary):
    cutoff = time.time() - SENT_HOURS * 3600
    sent = [x for x in state.get("sent", []) if x.get("ts", 0) >= cutoff]
    sent.append({"id": pid, "summary": summary[:300], "ts": time.time()})
    state["sent"] = sent[-200:]


def save_watch_state(state, sha):
    body = {"message": "watch state", "branch": WATCH_BRANCH,
            "content": base64.b64encode(json.dumps(state, indent=1).encode()).decode()}
    if sha:
        body["sha"] = sha
    gh_api("PUT", f"contents/{WATCH_FILE}", json=body)


# 테스트넷에서 새로 생긴 기본 무기한 선물 마켓과 HIP-3 배포자(dex)를 알린다 (메인넷 상장 전 신호)
WATCH_TESTNET = os.environ.get("WATCH_TESTNET", "").strip().lower() in ("1", "true", "yes")
TESTNET_INFO = "https://api.hyperliquid-testnet.xyz/info"


def testnet_snapshot():
    """(기본 마켓 이름 목록, HIP-3 dex 이름 목록)"""
    meta = requests.post(TESTNET_INFO, json={"type": "meta"}, timeout=30).json()
    dexs = requests.post(TESTNET_INFO, json={"type": "perpDexs"}, timeout=30).json()
    perps = sorted({u["name"] for u in meta.get("universe", []) if not u.get("isDelisted")})
    dex_names = sorted({d["name"] for d in dexs if d and d.get("name")})
    return perps, dex_names, {d["name"]: d for d in dexs if d and d.get("name")}


# 메인넷 HIP-3 배포자의 마켓 변화 (티커 등록, 거래 시작, 상장폐지)를 직접 확인한다. 예: "xyz"
WATCH_DEXS = [d.strip() for d in os.environ.get("WATCH_DEXS", "").split(",") if d.strip()]
DEX_LABEL = {"xyz": "trade[XYZ]"}


def send_cards(tickers):
    """거래 지원이 시작된 티커마다 trade[TICKER] 카드를 만들어 DM으로 보낸다 (10장씩 묶음)."""
    try:
        import card
    except Exception as e:
        print(f"  ! 카드 모듈 오류: {e}")
        return
    for i in range(0, len(tickers), 10):
        chunk = tickers[i:i + 10]
        try:
            files = {f"c{j}": (f"{t}.png", card.ticker_card(t), "image/png") for j, t in enumerate(chunk)}
            if len(chunk) == 1:
                r = requests.post(f"{TG_API}/sendPhoto", data={"chat_id": TG_ADMIN_ID},
                                  files={"photo": files["c0"]}, timeout=(6, 60))
            else:
                media = [{"type": "photo", "media": f"attach://c{j}"} for j in range(len(chunk))]
                r = requests.post(f"{TG_API}/sendMediaGroup",
                                  data={"chat_id": TG_ADMIN_ID, "media": json.dumps(media)},
                                  files=files, timeout=(6, 60))
            if not r.json().get("ok"):
                raise RuntimeError(r.json().get("description"))
        except Exception as e:
            print(f"  ! 티커 카드 전송 실패: {e}")
            note_error("sendCards", e)


def watch_dexs(state):
    """새 티커·상장·상장폐지가 있으면 DM으로 알리고, 상태가 바뀌었는지 돌려준다."""
    changed = False
    for dex in WATCH_DEXS:
        try:
            r = http("POST", "https://api.hyperliquid.xyz/info", json={"type": "meta", "dex": dex}, timeout=30)
            r.raise_for_status()
            now = {a["name"]: {"off": bool(a.get("isDelisted")), "lev": a.get("maxLeverage")}
                   for a in r.json().get("universe", [])}
        except Exception as e:
            print(f"  ! {dex} 마켓 확인 실패: {e}")
            continue
        key = f"dex:{dex}"
        old = state.get(key)
        if old is not None:  # 처음에는 기준점만 잡는다
            label = DEX_LABEL.get(dex, dex)
            bought, live, gone = [], [], []  # 티커 구매 / 거래 지원 시작 / 상장폐지
            live_ticks = []
            for name, a in now.items():
                tick = name.split(":", 1)[-1]
                link = f"https://app.hyperliquid.xyz/trade/{name}"
                if name not in old and a["off"]:
                    bought.append(f"+ ${tick}")
                elif (name not in old or old[name]["off"]) and not a["off"]:
                    live.append(f"+ ${tick} (최대 {a['lev']}배)\n{link}")
                    live_ticks.append(tick)
                elif name in old and not old[name]["off"] and a["off"]:
                    gone.append(f"+ ${tick}")
            parts = []
            if bought:
                parts.append("🎟 티커 구매 (아직 거래 전)\n" + "\n".join(bought[:20]))
            if live:
                parts.append("🟢 거래 지원 시작\n" + "\n\n".join(live[:20]))
            if gone:
                parts.append("⛔ 상장폐지\n" + "\n".join(gone[:20]))
            if parts:
                print(f"[{dex}] 티커 {len(bought)} / 거래 {len(live)} / 폐지 {len(gone)}")
                tg_quiet("sendMessage", chat_id=TG_ADMIN_ID, disable_web_page_preview=True,
                         text=f"📈 {label} 마켓 변화\n\n" + "\n\n".join(parts))
                if dex == "xyz" and live_ticks:
                    send_cards(live_ticks[:20])
        if now != old:
            state[key] = now
            changed = True
    return changed


def watch_testnet(state):
    """새로 생긴 것이 있으면 DM으로 알리고, 상태가 바뀌었는지 돌려준다."""
    try:
        perps, dex_names, dex_info = testnet_snapshot()
    except Exception as e:
        print(f"  ! 테스트넷 확인 실패: {e}")
        return False
    old_perps, old_dexs = state.get("testnet:perps"), state.get("testnet:dexs")
    if old_perps is not None:  # 처음에는 기준점만 잡는다
        lines = [f"+ 무기한 선물 추가: {p}" for p in perps if p not in set(old_perps)]
        for d in dex_names:
            if d not in set(old_dexs or []):
                full = dex_info[d].get("full_name") or ""
                lines.append(f"+ HIP-3 배포자 추가: {d}" + (f" ({full})" if full and full != d else ""))
        if lines:
            print(f"[테스트넷] {len(lines)}건")
            tg_quiet("sendMessage", chat_id=TG_ADMIN_ID, text="🧪 Hyperliquid 테스트넷 새 소식\n\n" + "\n".join(lines[:30]))
    if perps != old_perps or dex_names != old_dexs:
        state["testnet:perps"], state["testnet:dexs"] = perps, dex_names
        return True
    return False


def tg_channel_posts(name):
    """공개 채널 웹 미리보기에서 [(글 번호, 본문, 미디어)]를 오래된 순으로 가져온다.
    미디어: {"photos": [사진 주소], "video_urls": [영상 주소]}"""
    import html as htmllib

    page = requests.get(f"https://t.me/s/{name}", timeout=30).text
    posts = []
    for m in re.finditer(r'data-post="%s/(\d+)"(.*?)(?=data-post="|$)' % re.escape(name), page, re.S | re.I):
        body = re.search(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', m.group(2), re.S)
        if not body:
            continue
        text = re.sub(r"<br\s*/?>", "\n", body.group(1))
        text = re.sub(r'<a [^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                      lambda a: a.group(2) if a.group(2).startswith("http") else f"{a.group(2)} ({a.group(1)})", text)
        text = htmllib.unescape(re.sub(r"<[^>]+>", "", text)).strip()
        block = m.group(2)
        media = {
            "photos": re.findall(r"tgme_widget_message_photo_wrap[^>]*background-image:url\('([^']+)'\)", block)[:4],
            "video_urls": re.findall(r'<video[^>]*src="([^"]+)"', block)[:1],
        }
        if text:
            posts.append((int(m.group(1)), text, media))
    return sorted(posts, key=lambda p: p[0])


WORTH_SYSTEM = """당신은 Hyperliquid 한국 커뮤니티 텔레그램 공지방 에디터입니다.
추적 중인 X 계정의 새 글이 공지방에 올릴 만한 소식인지 판단합니다.

올릴 것: 제품·기능 업데이트, 출시, 상장, 파트너십·연동, 주요 지표나 기록, 해킹·장애·중요한 보안 사고, 규제 관련 소식
거를 것: 사칭·스캠 주의나 지역 제한 같은 반복적인 안내 문구 (본문이든 첨부 이미지 속 글자든),
"이 스레드의 마지막 글입니다(This is the final post in this thread)" 같은 스레드 마무리 글,
밈·잡담·인사, 단순 리트윗 독려나 이벤트 참여 독려, 채용 공고, 다른 글에 덧붙인 짧은 맞장구, 내용 없는 티저

판단이 애매하면 올리는 쪽(keep=yes)으로 합니다. items에 하나만 넣습니다."""


STRICT_SYSTEM = """당신은 Hyperliquid 한국 커뮤니티 텔레그램 공지방 에디터입니다.
뉴스를 많이 올리는 X 계정의 새 글 중, 공지방에 바로 올릴 만한 큰 1차 소식만 고릅니다. 기준은 엄격합니다.

올릴 것 (keep=yes): Hyperliquid 또는 생태계 주요 팀의 공식 발표·업그레이드·새 HIP, 상장·상장폐지,
대형 기관·거래소·기업과의 파트너십·연동·투자, 규제·제재 관련 소식, 해킹·장애·보안 사고, 역대 최고 같은 신기록
거를 것 (keep=no): 일상적인 수치 업데이트(하루 수익·거래량·OI·소각량·ETF 일간 유출입·고래 포지션 등, 신기록이 아니면),
가격·차트 이야기, 다른 사람 발언을 옮긴 의견·전망, 밈, 이미 알려진 소식의 반복·요약, 홍보

애매하면 거르는 쪽(keep=no)으로 합니다. items에 하나만 넣습니다."""


DUP_RULE = """
아래 '최근 보낸 소식' 중 같은 사건·발표를 다룬 글이면 keep=no입니다 (다른 계정이 같은 소식을 다시 올린 경우, 리마인더·재공유·요약·번역 포함).
같은 주제라도 새로운 진전(실제 출시, 새 수치, 새 결정)이 있으면 keep=yes입니다."""


def worth_announcing(name, text, images=(), recent=()):
    """추적 계정의 새 글이 공지할 가치가 있는지 AI가 판단한다. 판단에 실패하면 그냥 올린다."""
    import trends

    try:
        # 안내 문구가 이미지 안에만 있는 경우가 있어 첨부 이미지도 같이 보여준다
        body = f"@{name}의 새 글:\n\n{text}"
        if recent:
            body += "\n\n최근 보낸 소식:\n" + "\n".join(f"- {r[2][:150]}" for r in recent[-60:] if r[2])
        content = [{"type": "text", "text": body}] + [
            {"type": "image", "source": {"type": "url", "url": u}} for u in images]
        system = (STRICT_SYSTEM if name in WATCH_STRICT else WORTH_SYSTEM) + DUP_RULE
        items = trends.ask_claude(system, content, ["keep", "reason"])
        verdict = (items[0]["keep"] if items else "yes").strip().lower()
        if not verdict.startswith("y"):
            print(f"    이유: {items[0].get('reason', '')[:100]}")
            return False
    except Exception as e:
        print(f"  ! 공지 가치 판단 실패 (그냥 진행): {e}")
    return True


def watch_accounts():
    if DRY_RUN or not (WATCH_ACCOUNTS or WATCH_TG_CHANNELS or WATCH_TESTNET or WATCH_DEXS) or not (GH_REPO and GH_TOKEN and TG_ADMIN_ID):
        return
    if time.time() < _watch_next[0]:
        return
    _watch_next[0] = time.time() + WATCH_EVERY
    import trends
    import writer

    try:
        state, sha = load_watch_state()
    except Exception as e:
        print(f"  ! 계정 추적 상태 읽기 실패: {e}")
        return
    changed = False
    recent = recent_proposals(state)
    seen_ids = {r[0] for r in recent if r[0]} | {r[1] for r in recent if r[1]}
    for name in WATCH_ACCOUNTS:
        try:
            uid = state.get(f"{name}:uid")
            if not uid:
                uid = trends.x_get(f"users/by/username/{name}", {})["data"]["id"]
                state[f"{name}:uid"] = uid
                changed = True
            last = state.get(name)
            params = {"max_results": 10 if last else 5, "exclude": "replies,retweets",
                      "tweet.fields": "note_tweet,attachments", "expansions": "attachments.media_keys",
                      "media.fields": "type,url,preview_image_url"}
            if last:
                params["since_id"] = last
            resp = trends.x_get(f"users/{uid}/tweets", params)
            tweets = resp.get("data", [])  # 최신 글이 먼저
            media = {m["media_key"]: m.get("url") or m.get("preview_image_url")
                     for m in resp.get("includes", {}).get("media", [])}
        except Exception as e:
            print(f"  ! @{name} 확인 실패: {e}")
            continue
        if not tweets:
            continue
        if last:  # 처음 추적을 시작할 때는 지난 글을 보내지 않고 기준점만 잡는다
            for t in reversed(tweets):
                full = (t.get("note_tweet") or {}).get("text") or t.get("text", "")
                if name in WATCH_HYPE_ONLY and not HYPE_RE.search(full):
                    print(f"[계정 추적] @{name} {t['id']} — Hyperliquid 무관, 건너뜀")
                    continue
                if t["id"] in seen_ids:
                    print(f"[계정 추적] @{name} {t['id']} — 이미 보낸 글, 건너뜀")
                    continue
                images = [media[k] for k in t.get("attachments", {}).get("media_keys", []) if media.get(k)]
                if not worth_announcing(name, full, images[:2], recent):
                    print(f"[계정 추적] @{name} {t['id']} — 공지할 내용 아님, 건너뜀")
                    continue
                print(f"[계정 추적] @{name} 새 글 {t['id']}")
                remember_sent(state, t["id"], f"@{name}: {full}")
                recent.append((t["id"], None, f"@{name}: {full[:300]}"))
                seen_ids.add(t["id"])
                try:
                    writer.handle({}, f"https://x.com/{name}/status/{t['id']}", "",
                                  label=f"📡 @{name} 새 글 — 공지 초안을 쓰는 중입니다...")
                except Exception as e:
                    print(f"  ✗ 초안 작성 실패: {e}")
                    note_error(f"@{name} 초안", e)
                    tg_quiet("sendMessage", chat_id=TG_ADMIN_ID,
                             text=f"⚠️ @{name} 새 글 초안 작성 실패\n\nhttps://x.com/{name}/status/{t['id']}\n\n{str(e)[:300]}")
        state[name] = tweets[0]["id"]
        changed = True
    for name in WATCH_TG_CHANNELS:
        key = f"tg:{name}"
        try:
            posts = tg_channel_posts(name)
        except Exception as e:
            print(f"  ! 텔레그램 @{name} 확인 실패: {e}")
            continue
        if not posts:
            if not state.get(f"{key}:warned"):  # 미리보기가 막힌 채널이면 한 번만 알린다
                tg_quiet("sendMessage", chat_id=TG_ADMIN_ID,
                         text=f"⚠️ 텔레그램 @{name} 채널은 웹 미리보기에서 글을 읽을 수 없어 추적하지 못합니다.")
                state[f"{key}:warned"] = True
                changed = True
            continue
        last = state.get(key)
        if last:  # 처음에는 기준점만 잡는다
            for pid, text, media in posts:
                if pid <= last:
                    continue
                print(f"[채널 추적] @{name} 새 글 {pid}")
                remember_sent(state, f"tg:{name}:{pid}", f"@{name} 공식 공지: {text}")
                try:
                    writer.handle_text(text, f"https://t.me/{name}/{pid}",
                                       label=f"📡 텔레그램 @{name} 새 글 — 공지 초안을 쓰는 중입니다...",
                                       media=media)
                except Exception as e:
                    print(f"  ✗ 초안 작성 실패: {e}")
                    tg_quiet("sendMessage", chat_id=TG_ADMIN_ID,
                             text=f"⚠️ @{name} 새 글 초안 작성 실패\n\nhttps://t.me/{name}/{pid}\n\n{str(e)[:300]}")
        if posts[-1][0] != last:
            state[key] = posts[-1][0]
            state.pop(f"{key}:warned", None)
            changed = True
    if WATCH_TESTNET and watch_testnet(state):
        changed = True
    if WATCH_DEXS and watch_dexs(state):
        changed = True
    # 봇이 살아 있는지, 메시지를 어디까지 처리했는지 (로그 없이 확인용)
    state["heartbeat"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "offset": LOOP["offset"],
                          "updates_seen": LOOP["updates"], "since": LOOP["started"]}
    changed = True
    if SEND_ERRORS and state.get("errors") != SEND_ERRORS:
        state["errors"] = list(SEND_ERRORS)
        changed = True
    if changed:
        try:
            save_watch_state(state, sha)
        except Exception as e:
            print(f"  ! 계정 추적 상태 저장 실패: {e}")


# ---------------------------------------------------------------- 메인 루프

def group_items(updates):
    """업데이트를 처리 단위로 묶는다. 앨범(같은 media_group_id)은 하나의 공지로 묶는다.
    결과: [(마지막 update_id, 종류, 내용)]"""
    items, by_group = [], {}
    for u in updates:
        uid = u["update_id"]
        if "callback_query" in u:
            items.append((uid, "callback", u["callback_query"]))
        elif "message" in u:
            items.append((uid, "dm", u["message"]))
        elif "channel_post" in u and is_target(u["channel_post"]["chat"]):
            msg = u["channel_post"]
            gid = msg.get("media_group_id")
            if gid and gid in by_group:
                idx = by_group[gid]
                items[idx] = (uid, "post", items[idx][2] + [msg])
                continue
            if gid:
                by_group[gid] = len(items)
            items.append((uid, "post", [msg]))
        else:
            if "channel_post" in u:
                c = u["channel_post"]["chat"]
                items.append((uid, "other_channel", c))
                continue
            items.append((uid, "skip", None))
    return items


def process(updates, auth):
    """처리를 마친 마지막 update_id와 실패 여부를 돌려준다."""
    items = group_items(updates)
    # 마지막 공지가 아직 올라가는 중인 앨범일 수 있으면 잠시 미룬다.
    if items and items[-1][1] == "post" and items[-1][2][-1].get("media_group_id"):
        if time.time() - items[-1][2][-1]["date"] < ALBUM_SETTLE_SECS:
            items.pop()

    done_id, failed, answered = None, False, set()
    for uid, kind, payload in items:
        if kind == "post" and any(m["message_id"] in PUBLISHED for m in payload):
            pass  # 봇이 방금 직접 올린 글 (승인 요청은 이미 보냄)
        elif kind == "post" and has_content(payload):
            if not TG_ADMIN_ID:
                print(f"[새 공지 #{payload[0]['message_id']}] TELEGRAM_ADMIN_ID가 없어 건너뜀", flush=True)
            else:
                try:
                    ask_approval(payload)
                except Exception as e:
                    print(f"  ✗ 승인 요청 실패: {e}")
                    mid = payload[0]["message_id"]
                    APPROVAL_FAILS[mid] = APPROVAL_FAILS.get(mid, 0) + 1
                    # 같은 글에서 계속 막히면 뒤의 DM까지 처리하지 못하므로, 몇 번 시도 후 건너뛰고 알린다
                    gone = any(k in str(e).lower() for k in ("not found", "no messages to forward"))  # 지워진 글
                    if APPROVAL_FAILS[mid] < 3 and not gone:
                        return done_id, True
                    note_error(f"공지 #{mid} 승인 요청", e)
                    tg_quiet("sendMessage", chat_id=TG_ADMIN_ID,
                             text=f"⚠️ 공지방 글 #{mid}의 X 승인 요청을 만들지 못해 건너뜁니다.\n\n{str(e)[:300]}")
        elif kind == "callback":
            key = (payload.get("message") or {}).get("message_id")
            if key in answered:  # 같은 버튼을 연달아 누른 경우
                tg_quiet("answerCallbackQuery", callback_query_id=payload["id"])
            else:
                answered.add(key)
                if not handle_callback(payload, auth):
                    failed = True
        elif kind == "dm":
            handle_dm(payload)
            if SEND_ERRORS:  # DM 처리 중 생긴 오류도 바로 기록해 둔다
                _watch_next[0] = 0
        elif kind == "other_channel":
            note = (f"설정({TG_CHAT_ID})과 다른 채널의 글이라 무시했습니다: "
                    f"@{payload.get('username')} / {payload['id']}")
            print(f"[무시] {note}")
            if TG_ADMIN_ID and not DRY_RUN:
                tg_quiet("sendMessage", chat_id=TG_ADMIN_ID,
                         text=f"⚠️ {note}\n이 채널이 맞다면 TELEGRAM_CHAT_ID를 고쳐 주세요.")
        done_id = uid
    return done_id, failed


def main():
    auth = None if DRY_RUN else x_auth()
    deadline = time.time() + RUN_SECS
    offset, failed, first = None, False, True
    while True:
        wait = max(0, min(50, int(deadline - time.time())))
        if wait == 0 and not first:
            break
        first = False
        run_due_workflows()
        watch_accounts()
        params = dict(timeout=wait, limit=100,
                      allowed_updates=["channel_post", "message", "callback_query"])
        if offset:
            params["offset"] = offset  # 이전 업데이트는 처리 완료로 확인된다
        try:
            updates = tg("getUpdates", **params)
        except Exception as e:  # 일시적인 네트워크 오류로 봇이 멈추지 않게 잠시 뒤 다시 시도한다
            if "webhook" in str(e).lower():
                sys.exit("이 봇에 webhook이 설정되어 있습니다. deleteWebhook을 먼저 호출하세요.")
            print(f"  ! 텔레그램 연결 오류, 5초 뒤 다시 시도: {e}")
            if not any("getUpdates" in x and str(e)[:60] in x for x in SEND_ERRORS):
                note_error("getUpdates", e)
                _watch_next[0] = 0  # 상태 파일에 바로 기록
                if "conflict" in str(e).lower():  # 같은 봇 토큰을 다른 프로그램이 쓰고 있음
                    tg_quiet("sendMessage", chat_id=TG_ADMIN_ID,
                             text="⚠️ 다른 프로그램이 같은 봇 토큰으로 메시지를 가져가고 있어 DM을 처리하지 못합니다.\n"
                                  "이 봇 토큰을 다른 곳(예: Claude Code 텔레그램 연결 등)에 등록하셨다면 해제해 주세요.")
            time.sleep(5)
            continue
        try:
            done_id, err = process(updates, auth) if updates else (None, False)
        except Exception as e:
            # 예상 못 한 오류: 같은 메시지에서 계속 멈추지 않도록 이번 묶음은 넘기고 관리자에게 알린다
            print(f"  ✗ 처리 중 오류: {e}")
            tg_quiet("sendMessage", chat_id=TG_ADMIN_ID, text=f"⚠️ 봇 처리 중 오류 (해당 메시지는 건너뜀)\n\n{str(e)[:500]}")
            done_id, err = updates[-1]["update_id"], True
        if done_id is not None:
            offset = done_id + 1
        LOOP["offset"], LOOP["updates"] = offset, LOOP["updates"] + len(updates or [])
        if err:
            failed = True
            if done_id is None or done_id != updates[-1]["update_id"]:
                time.sleep(20)  # 승인 요청을 못 보낸 공지는 잠시 뒤 다시 시도
        if time.time() >= deadline:
            break
        if updates and done_id != updates[-1]["update_id"]:
            time.sleep(3)  # 앨범을 기다리는 중

    if DRY_RUN:
        print("(DRY_RUN: 아무것도 보내지 않았고, 텔레그램에도 처리 완료로 표시하지 않았습니다)")
    elif offset:
        tg_quiet("getUpdates", offset=offset, limit=1, timeout=0)  # 마지막 처리분까지 확인
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
