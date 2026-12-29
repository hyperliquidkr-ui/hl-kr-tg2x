"""X에서 Hyperliquid 화제글을 모아 관리자 텔레그램 DM으로 트렌드 리포트를 보낸다.

GitHub Actions에서 6시간마다 실행된다.
1. X 최근 검색으로 지난 6시간의 Hyperliquid 관련 글을 가져온다 (가져온 글 수만큼 X 요금 발생).
2. 반응(좋아요·리포스트·조회수)으로 순위를 매겨 상위 후보를 고른다.
3. Claude가 그중 Top 5를 골라 한국어로 요약하고, 소식마다 공지방 스타일(STYLE.md)의 초안을 쓴다.
4. 관리자 DM으로 보낸다: 요약 목록 1개 + 소식마다 원문 사진·영상을 붙인 초안 미리보기.
   미리보기의 [공지방에 게시]를 누르면 bot.py가 그 미리보기를 그대로 공지방에 복사한다.
"""

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anthropic
import requests
from requests_oauthlib import OAuth1

TG_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TG_ADMIN_ID = os.environ["TELEGRAM_ADMIN_ID"].strip()
DRY_RUN = os.environ.get("DRY_RUN", "").strip().lower() in ("1", "true", "yes")
# 한 번에 가져올 글 수 (10~100). 글 1개마다 X 읽기 요금이 붙는다.
FETCH_COUNT = int(os.environ.get("TRENDS_FETCH_COUNT") or 50)
WINDOW_HOURS = int(os.environ.get("TRENDS_WINDOW_HOURS") or 6)
QUERY = os.environ.get("TRENDS_QUERY") or (
    "(Hyperliquid OR HyperEVM OR HyperCore OR $HYPE OR \"HIP-3\" OR HIP3) -is:retweet -is:reply -from:Hyperliquid_KR")
# 관리자가 "지금 제일 나은 것 하나"를 요청할 때: 엄격한 기준 대신 후보 중 최선 1개를 반드시 고른다
BEST_ONE = os.environ.get("TRENDS_BEST_ONE", "").strip().lower() in ("1", "true", "yes")
TOP_N = 1 if BEST_ONE else 3
CANDIDATES = 15  # Claude에게 넘길 후보 수 (스팸 걸러내고 Top 5 고르기용)
# 이전에 제안한 소식 기록. 같은 소식이 다음 리포트에 또 나오지 않게 한다 (워크플로가 trends-state 브랜치에 보관).
HISTORY_FILE = Path(os.environ.get("TRENDS_HISTORY") or "history.json")
HISTORY_HOURS = 72

STYLE = (Path(__file__).parent / "STYLE.md").read_text(encoding="utf-8")
# 푸터 로고는 관리자 DM에 고정된 메시지를 따른다. 공지방 푸터의 로고는 커스텀 이모지라
# 글자로는 재현이 안 되고, 고정 메시지의 서식 정보(entities)를 복사해야 그대로 나온다.
# 링크는 고정 메시지의 작성 시점이나 조회 성공 여부에 의존하지 않는다.
DEFAULT_FOOTER_LINKS = [("공지방", "https://t.me/Hyperliquid_KR_announce"),
                        ("채팅방", "https://t.me/Hyperliquid_KR"),
                        ("X", "https://x.com/Hyperliquid_KR"),
                        ("웹사이트", "https://hyperliquidkr.xyz/")]
FOOTER_LINE = " | ".join(label for label, _ in DEFAULT_FOOTER_LINKS)
DEFAULT_FOOTER = "🌧Hyperliquid_KR\n" + FOOTER_LINE

KST = timezone(timedelta(hours=9))


def http(method, url, **kw):
    """일시적인 네트워크 끊김(Connection reset 등)은 잠시 뒤 두 번까지 다시 시도한다."""
    for attempt in range(3):
        try:
            return requests.request(method, url, **kw)
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))


class RejectedPhoto(RuntimeError):
    """A definite Telegram 400, safe to switch transport."""


def tg(method, *, files=None, **params):
    if DRY_RUN:
        print(f"[DRY_RUN] {method} {list(params)}")
        return {"message_id": 0} if method != "sendMediaGroup" else [{"message_id": 0}]
    endpoint = f"https://api.telegram.org/bot{TG_TOKEN}/{method}"
    if method in ("sendPhoto", "sendMediaGroup"):
        # Do not replay a possibly accepted POST after timeout or invalid response.
        payload = {"json": params}
        if files:
            form = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v
                    for k, v in params.items()}
            if method == "sendPhoto":
                form.pop("photo")
                files = {"photo": files["photo0"]}
            payload = {"data": form, "files": files}
        try:
            r = requests.post(endpoint, **payload, timeout=(6, 60), allow_redirects=False)
            data = r.json()
        except (requests.RequestException, ValueError):
            raise RuntimeError("사진 전송 결과 불확실 · DM 확인 전 재전송 금지") from None
        if r.status_code == 400 and data.get("ok") is False and data.get("error_code") == 400:
            reason = re.sub(r'https?://\S+', '[주소]', str(data.get("description", "")))
            raise RejectedPhoto(reason.replace(TG_TOKEN, "***")[:150])
        if not data.get("ok"):
            raise RuntimeError(f"사진 전송 중단 · Telegram HTTP {r.status_code} · DM 확인 필요")
    else:
        r = http("POST", endpoint, json=params, timeout=120)
        data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method} 실패: {data.get('description')}")
    return data["result"]


def tg_send(text, html_mode=False):
    # 텔레그램 메시지는 4096자 제한이 있어 나눠 보낸다
    chunks, cur = [], ""
    for para in text.split("\n\n"):
        if cur and len(cur) + len(para) + 2 > 4000:
            chunks.append(cur)
            cur = para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    chunks.append(cur)
    for c in chunks:
        if DRY_RUN:
            print(c + "\n" + "-" * 40)
            continue
        body = {"chat_id": TG_ADMIN_ID, "text": c, "disable_web_page_preview": True}
        if html_mode:
            body["parse_mode"] = "HTML"
        r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", json=body, timeout=30)
        if not r.json().get("ok"):
            raise RuntimeError(f"Telegram 전송 실패: {r.text}")


# ---------------------------------------------------------------- X 검색

def x_auth():
    return OAuth1(os.environ["X_API_KEY"], os.environ["X_API_SECRET"],
                  os.environ["X_ACCESS_TOKEN"], os.environ["X_ACCESS_TOKEN_SECRET"])


def x_get(path, params):
    r = http("GET", f"https://api.x.com/2/{path}", auth=x_auth(), params=params, timeout=30)
    if r.status_code >= 300:
        raise RuntimeError(f"X 조회 실패 ({r.status_code}): {r.text[:500]}")
    return r.json()


TWEET_PARAMS = {
    # note_tweet: Premium 계정의 긴 글 전문 (없으면 text는 앞부분만 잘려 옴)
    "tweet.fields": "public_metrics,created_at,lang,author_id,attachments,note_tweet,referenced_tweets",
    "expansions": "author_id,attachments.media_keys",
    "user.fields": "username,name,verified,public_metrics",
    "media.fields": "type,url,variants,preview_image_url",
}


def parse_tweets(data):
    users = {u["id"]: u for u in data.get("includes", {}).get("users", [])}
    media = {m["media_key"]: m for m in data.get("includes", {}).get("media", [])}
    posts = []
    for t in data.get("data", []):
        u = users.get(t["author_id"], {})
        m = t.get("public_metrics", {})
        items = [media[k] for k in t.get("attachments", {}).get("media_keys", []) if k in media]
        photos = [m["url"] for m in items if m.get("type") == "photo" and m.get("url")]
        videos = [m for m in items if m.get("type") in ("video", "animated_gif")]
        # 영상은 화질별 mp4 주소 중 높은 화질부터 시도한다 (텔레그램은 20MB 넘는 주소는 못 받음)
        video_urls = sorted((v for m in videos[:1] for v in m.get("variants", [])
                             if v.get("content_type") == "video/mp4"),
                            key=lambda v: v.get("bit_rate", 0), reverse=True)
        quoted = [r["id"] for r in t.get("referenced_tweets", []) if r["type"] == "quoted"]
        posts.append({
            "id": t["id"],
            "text": (t.get("note_tweet") or {}).get("text") or t["text"],
            "author": u.get("username", "?"),
            "followers": u.get("public_metrics", {}).get("followers_count", 0),
            "likes": m.get("like_count", 0),
            "reposts": m.get("retweet_count", 0) + m.get("quote_count", 0),
            "replies": m.get("reply_count", 0),
            "views": m.get("impression_count", 0),
            "media": "동영상" if videos else "사진" if photos else "",
            "photos": photos[:4],
            # Claude가 읽을 이미지: 사진, 없으면 영상 썸네일
            "images": photos[:4] or [m["preview_image_url"] for m in videos if m.get("preview_image_url")][:1],
            "video_urls": [v["url"] for v in video_urls],
            "quoted_id": quoted[0] if quoted else None,
            "url": f"https://x.com/{u.get('username', 'i')}/status/{t['id']}",
        })
    return posts


def fetch_posts():
    start = datetime.now(timezone.utc) - timedelta(hours=WINDOW_HOURS)
    return parse_tweets(x_get("tweets/search/recent", {
        "query": QUERY,
        "max_results": max(10, min(100, FETCH_COUNT)),
        "sort_order": "relevancy",
        "start_time": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        **TWEET_PARAMS,
    }))


def fetch_quoted(posts):
    """고른 글이 인용한 원문을 가져온다 (최대 TOP_N개라 읽기 요금도 그만큼만)."""
    ids = [p["quoted_id"] for p in posts if p["quoted_id"]]
    if not ids:
        return {}
    try:
        return {q["id"]: q for q in parse_tweets(x_get("tweets", {"ids": ",".join(ids), **TWEET_PARAMS}))}
    except RuntimeError as e:
        print(f"  인용 원문 가져오기 실패 (원문 없이 진행): {e}")
        return {}


def score(p):
    return p["likes"] + 3 * p["reposts"] + p["replies"] + p["views"] / 1000


# ---------------------------------------------------------------- Claude: 고르기 → 초안 쓰기

SELECT_SYSTEM = f"""당신은 Hyperliquid 한국 커뮤니티 텔레그램 공지 채널 'Hyperliquid_한국지부 공지방'의 에디터를 돕습니다.
X에서 모은 Hyperliquid 관련 글 후보 중 공지방에 올릴 만한 소식을 최대 {TOP_N}개 고릅니다.

우선 고를 것 (1차 소식)
- Hyperliquid·생태계 팀의 공식 발표: 업데이트, 출시, 상장, 파트너십, 연동
- 새로 확인된 사실이나 기록: 지표 신기록, 주요 기관·기업의 참여, 규제 관련 진전

고르지 말 것
- 다른 사람이 정리한 분석·리서치 스레드, 해설, 전망, 의견
- 이미 알려진 소식을 다시 모은 요약·주간 정리·뉴스 모음 (다른 언어 정리글 포함)
- 가격 이야기, 트레이딩 포지션 자랑, 홍보성 글, 스팸, 에어드랍 사기
- 하루치 수익·거래량 같은 일상적인 수치 업데이트 (신기록이 아니면)

같은 소식을 다룬 글이 여러 개면 가장 원본(발표 당사자)에 가까운 글 하나만 고릅니다.
1차 소식만 고릅니다. 기준에 맞는 글이 적으면 적게, 없으면 items를 비웁니다. 억지로 채우지 않습니다.
각 글을 한국어 1~2문장으로 요약합니다 (summary_ko, 에디터가 훑어보기용)."""

DRAFT_SYSTEM = f"""당신은 Hyperliquid 한국 커뮤니티 텔레그램 공지 채널 'Hyperliquid_한국지부 공지방'의 에디터입니다.
각 X 글(본문, 첨부 이미지, 인용한 원문 포함)을 읽고 아래 스타일 가이드를 그대로 따른 공지 초안을 씁니다.
- 제목 → 본문 → 레퍼런스 링크(해당 글의 URL) 순서이며, 푸터는 쓰지 않습니다 (자동으로 붙음).
- 이미지 속 글자·표·차트 내용과 인용 원문까지 읽고, 스타일 가이드의 분량대로 간결하게 핵심만 담습니다.
- 원문에 없는 사실은 추가하지 않습니다. "~라는 주장입니다", "~라는 전망입니다", "개인 의견입니다", "공식 발표로 확인되지 않았습니다" 같은 꼬리표는 붙이지 않고, 원문 내용을 자연스러운 한국어 문장으로 옮깁니다.

<style_guide>
{STYLE}
</style_guide>"""


def schema(fields):
    return {
        "type": "object",
        "properties": {"items": {"type": "array", "items": {
            "type": "object",
            "properties": {"index": {"type": "integer", "description": "글 번호"},
                           **{f: {"type": "string"} for f in fields}},
            "required": ["index", *fields],
            "additionalProperties": False,
        }}},
        "required": ["items"],
        "additionalProperties": False,
    }


def ask_claude(system, content, fields):
    response = anthropic.Anthropic().beta.messages.create(
        model="claude-opus-5-5",
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # 안전 필터로 거절되면 다른 모델로 자동 재시도
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema(fields)}},
        system=system,
        messages=[{"role": "user", "content": content}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude가 요청을 거절했습니다")
    return json.loads(next(b.text for b in response.content if b.type == "text"))["items"]


WATCH_STATE_FILE = Path(os.environ.get("TRENDS_WATCH_STATE") or "watch.json")


def load_history():
    try:
        items = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        items = []
    cutoff = datetime.now(timezone.utc).timestamp() - HISTORY_HOURS * 3600
    return [h for h in items if h.get("ts", 0) >= cutoff]


def watch_sent():
    """봇의 계정·채널 추적이 최근 보낸 소식 (중복 판단에만 쓰고 history.json에는 저장하지 않는다)."""
    try:
        sent = json.loads(WATCH_STATE_FILE.read_text(encoding="utf-8")).get("sent", [])
    except (OSError, ValueError):
        return []
    cutoff = datetime.now(timezone.utc).timestamp() - HISTORY_HOURS * 3600
    return [{"id": x.get("id"), "quoted_id": None, "summary": x.get("summary", ""), "ts": x.get("ts", 0)}
            for x in sent if x.get("ts", 0) >= cutoff]


def save_history(history, selected, results=None):
    now = datetime.now(timezone.utc).timestamp()
    results = results or {}
    history = history + [{"id": p["id"], "quoted_id": p["quoted_id"], "url": p["url"],
                           "summary": summary, "ts": now, "result": results.get(p["id"], "no draft")}
                          for summary, p in selected]
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=1), encoding="utf-8")


def drop_seen(posts, history):
    """이미 제안한 글, 그 글을 인용한 글, 같은 원문을 인용한 글은 뺀다."""
    seen = {h["id"] for h in history} | {h["quoted_id"] for h in history if h.get("quoted_id")}
    return [p for p in posts if p["id"] not in seen and p["quoted_id"] not in seen]


def select(candidates, history=(), best_one=BEST_ONE):
    """1단계: 글 텍스트만 보고 Top N을 고른다 (이미지를 안 넣어 저렴)."""
    listing = "\n\n".join(
        f"[{i}] @{p['author']} (팔로워 {p['followers']:,}) "
        f"❤️{p['likes']} 🔁{p['reposts']} 💬{p['replies']} 👁{p['views']}"
        f"{' [' + p['media'] + ' 첨부]' if p['media'] else ''}\n{p['url']}\n{p['text']}"
        for i, p in enumerate(candidates)
    )
    content = f"지난 {WINDOW_HOURS}시간 X 후보 글:\n\n{listing}"
    if history:
        recent = "\n".join(f"- {h['summary']}" for h in history)
        content += ("\n\n최근 3일 동안 이미 제안한 소식 (같은 발표·사건·수치를 다룬 글은 "
                    f"눈에 띄는 새 진전이 없으면 고르지 마세요):\n{recent}")
    system = SELECT_SYSTEM
    if best_one:
        system += ("\n\n이번에는 관리자가 '지금 그나마 제일 볼만한 글 하나'를 요청했습니다. "
                   "위 기준에 딱 맞지 않더라도 후보 중 가장 가치 있는 글 1개를 반드시 고르세요 "
                   "(스팸·사기·가격 자랑만은 제외).")
    items = ask_claude(system, content, ["summary_ko"])
    return [(it["summary_ko"], candidates[it["index"]]) for it in items[:1 if best_one else TOP_N]
            if 0 <= it["index"] < len(candidates)]


def write_drafts(posts):
    """2단계: 고른 글만 이미지·인용 원문까지 보여주고 초안을 쓴다."""
    quoted = fetch_quoted(posts)
    content = []
    for i, p in enumerate(posts):
        q = quoted.get(p["quoted_id"])
        block = f"[{i}] @{p['author']} {p['url']}\n{p['text']}"
        if q:
            block += f"\n\n(이 글이 인용한 원문 — @{q['author']} {q['url']})\n{q['text']}"
        content.append({"type": "text", "text": block})
        for url in (p["images"] + (q["images"] if q else []))[:3]:
            content.append({"type": "image", "source": {"type": "url", "url": url}})
    content.append({"type": "text", "text": "위 글마다 공지 초안을 써 주세요."})
    items = ask_claude(DRAFT_SYSTEM, content, ["draft"])
    return {it["index"]: it["draft"] for it in items if 0 <= it["index"] < len(posts)}


# ---------------------------------------------------------------- 초안 미리보기

def publish_buttons(ids, *, album=False):
    action = "album4" if album else "pub"
    data = ",".join(map(str, ids))
    return {"inline_keyboard": [[
        {"text": "📤 공지방에 게시", "callback_data": f"{action}:{data}"},
        {"text": "❌ 건너뛰기", "callback_data": f"skip:{data}"},
    ]]}


def u16(text):
    """텔레그램 서식 위치는 UTF-16 단위로 센다."""
    return len(text.encode("utf-16-le")) // 2


def canonical_footer(pinned):
    """Keep the brand and custom emoji, rebuild the four links in UTF-16 units."""
    text = pinned.get("text") or pinned.get("caption") or ""
    entities = pinned.get("entities") or pinned.get("caption_entities") or []
    header = text.partition("\n")[0].rstrip()
    if not header.endswith("Hyperliquid_KR"):
        header, entities = DEFAULT_FOOTER.splitlines()[0], []
    prefix = header + "\n"
    result = prefix + FOOTER_LINE
    ents = [dict(e) for e in entities if e["type"] == "custom_emoji"
            and e["offset"] + e["length"] <= u16(header)]
    if any(e["type"] == "bold" for e in entities):
        ents.append({"type": "bold", "offset": 0, "length": u16(result)})
    for label, url in DEFAULT_FOOTER_LINKS:
        pos = result.index(label, len(prefix))
        ents.append({"type": "text_link", "offset": u16(result[:pos]),
                     "length": u16(label), "url": url})
    return result, sorted(ents, key=lambda e: (e["offset"], -e["length"]))


def has_footer_links(message):
    text = message.get("text") or message.get("caption") or ""
    if not text.rstrip().endswith("\n" + FOOTER_LINE):
        return False
    entities = message.get("entities") or message.get("caption_entities") or []
    raw = text.encode("utf-16-le")
    start = u16(text.rstrip()) - u16(FOOTER_LINE)
    links = []
    for ent in sorted(entities, key=lambda e: e["offset"]):
        i = ent["offset"]
        if ent["type"] == "text_link" and i >= start:
            label = raw[2*i:2*(i+ent["length"])].decode("utf-16-le").strip()
            links.append((label, ent["url"].rstrip("/")))
    return links == [(label, url.rstrip("/")) for label, url in DEFAULT_FOOTER_LINKS]


def load_footer():
    try:
        pinned = tg("getChat", chat_id=TG_ADMIN_ID).get("pinned_message") or {}
    except (RuntimeError, requests.RequestException, ValueError):
        print("  고정 메시지 조회 실패, 기본 4개 링크 사용")
        pinned = {}
    return canonical_footer(pinned)


TITLE_MAX = 60  # 이보다 긴 첫 줄은 제목이 아니라 본문으로 본다 (제목 없이 시작하는 1인칭 번역 등)


def title_entity(draft):
    """첫 줄이 제목(짧은 한 줄 + 빈 줄)이면 굵게 표시할 서식을 돌려준다."""
    first, sep, rest = draft.partition("\n\n")
    if sep and rest.strip() and "\n" not in first and 0 < len(first) <= TITLE_MAX:
        return [{"type": "bold", "offset": 0, "length": u16(first)}]
    return []


URL_ONLY_RE = re.compile(r"(?:https?://\S+\s*)+")


def section_heading_entities(draft):
    """주간 업데이트처럼 소제목이 있는 글은 소제목만 굵게 + 인용으로 표시한다.
    소제목: 짧은 한 줄(+로 시작하지 않음)이고 바로 다음 줄이 '+ '로 시작하는 줄."""
    lines = draft.split("\n")
    ents, pos = [], 0
    for i, line in enumerate(lines):
        t = line.strip()
        nxt = lines[i + 1].lstrip() if i + 1 < len(lines) else ""
        if (t and len(t) <= 30 and not t.startswith(("+", "http")) and nxt.startswith("+ ")
                and i > 0):  # 첫 줄은 글 제목
            start = pos + u16(line[:len(line) - len(line.lstrip())])
            ents += [{"type": "blockquote", "offset": start, "length": u16(t)},
                     {"type": "bold", "offset": start, "length": u16(t)}]
        pos += u16(line) + 1
    return ents


def body_quote_entity(draft):
    """제목과 맨 아래 링크 사이의 본문을 텔레그램 인용(blockquote)으로 감싼다.
    소제목이 있는 글은 본문 전체 대신 소제목만 인용한다."""
    headings = section_heading_entities(draft)
    if headings:
        return headings
    paras = draft.split("\n\n")
    start = 1 if title_entity(draft) else 0
    end = len(paras)
    while end > start and URL_ONLY_RE.fullmatch(paras[end - 1].strip()):
        end -= 1  # 맨 아래 레퍼런스 링크는 인용 밖에 둔다
    if end <= start:
        return []
    before = "\n\n".join(paras[:start]) + ("\n\n" if start else "")
    body = "\n\n".join(paras[start:end])
    return [{"type": "blockquote", "offset": u16(before), "length": u16(body)}]


def compose(draft, footer, quote=True):
    """초안 + 푸터를 하나의 (글자, 서식)으로 합친다.
    제목은 굵게, 본문은 인용 블록으로 감싸고(quote), 푸터 서식은 위치만 뒤로 민다."""
    draft = draft.strip()
    head = draft + "\n\n"
    ftext, fents = footer
    shift = u16(head)
    ents = title_entity(draft) + (body_quote_entity(draft) if quote else [])
    # 푸터는 통째로 굵게 (고정한 푸터의 링크 등 서식은 그대로 유지)
    fents = [e for e in fents if not (e["type"] == "bold" and e["offset"] == 0 and e["length"] >= u16(ftext))]
    bold = [{"type": "bold", "offset": shift, "length": u16(ftext)}] if ftext else []
    return head + ftext, ents + bold + [dict(e, offset=e["offset"] + shift) for e in fents]


def send_media(p, caption=None):
    """원문 사진·영상을 보낸다. 보낸 메시지 번호 목록을 돌려주고, 못 보내면 빈 목록."""
    cap = {"caption": caption[0], "caption_entities": caption[1]} if caption else {}
    base = {"chat_id": TG_ADMIN_ID}
    if p["video_urls"]:
        for url in p["video_urls"]:
            try:
                return [tg("sendVideo", **base, video=url, **cap)["message_id"]]
            except RuntimeError as e:
                print(f"  영상 전송 실패, 다음 화질 시도: {e}")
        return []
    return preview_photo(p["photos"], cap) if p["photos"] else []


def preview_photo(photos, cap):
    from photo_recovery import prepare, PhotoError

    def send(files=None):
        refs = [f"attach://{key}" for key in files] if files else photos
        if len(refs) == 1:
            result = tg("sendPhoto", files=files, chat_id=TG_ADMIN_ID, photo=refs[0], **cap)
            return [result["message_id"]]
        group = [{"type": "photo", "media": u} for u in refs]
        group[0].update(cap)
        result = tg("sendMediaGroup", files=files, chat_id=TG_ADMIN_ID, media=group)
        if len(result) != len(refs):
            raise RuntimeError("사진 묶음 전송 결과 불확실 · 재전송 중단")
        return [m["message_id"] for m in result]

    try:
        return send()
    except RejectedPhoto as e:
        why = str(e)
        print("사진 주소 전송 거절:", why, flush=True)
    if DRY_RUN:
        raise PhotoError(why)
    try:
        files = {}
        for i, url in enumerate(photos):
            files[f"photo{i}"] = (f"photo{i}.jpg", prepare(url), "image/jpeg")
        ids = send(files)
        print(f"관리자 초안 사진 파일 복구 완료 {len(ids)}장", flush=True)
        return ids
    except (PhotoError, RejectedPhoto) as e:
        raise PhotoError(f"{why} → {e}") from None


def send_draft(draft, p, footer):
    """초안 미리보기를 보낸다. 공지방에 올라갈 모습 그대로이고, 끝에 게시 버튼이 붙는다."""
    body = compose(draft, footer)
    if not has_footer_links({"text": body[0], "entities": body[1]}):
        raise ValueError("공지방 푸터 링크 검증 실패")
    has_media = bool(p["photos"] or p["video_urls"])
    # 텔레그램 사진·영상 설명은 1024자까지라, 짧으면 미디어+설명 한 개로 보낸다
    if p["photos"] and not p["video_urls"]:
        from photo_recovery import PhotoError
        short = u16(body[0]) <= 1024
        try:
            ids = send_media(p, caption=body if short else None)
        except PhotoError as e:
            tg_send(f"⚠️ 사진 첨부 실패 · {e}\n아래 초안은 글만 포함합니다. 사진이 필요하면 게시 전에 원본 사진과 링크를 함께 보내 주세요.")
            ids = []
        if ids and short:
            if len(ids) > 1:
                tg("sendMessage", chat_id=TG_ADMIN_ID, text="⬆️ 위 초안을 공지방에 올릴까요?",
                   reply_markup=publish_buttons(ids, album=True))
            else:
                tg("editMessageReplyMarkup", chat_id=TG_ADMIN_ID, message_id=ids[0],
                   reply_markup=publish_buttons(ids))
            return
    else:
        if has_media and u16(body[0]) <= 1024:
            sent = send_media(p, caption=body)
            if sent:
                tg("editMessageReplyMarkup", chat_id=TG_ADMIN_ID, message_id=sent[0],
                   reply_markup=publish_buttons(sent))
                return
        ids = send_media(p) if has_media else []
        if has_media and not ids:
            tg_send("⚠️ 영상 전송 실패 · 아래 초안은 글만 포함합니다.")
    msg = tg("sendMessage", chat_id=TG_ADMIN_ID, text=body[0], entities=body[1],
             link_preview_options={"is_disabled": True})
    ids.append(msg["message_id"])
    tg("editMessageReplyMarkup", chat_id=TG_ADMIN_ID, message_id=msg["message_id"],
       reply_markup=publish_buttons(ids))


# ---------------------------------------------------------------- 메인

def main():
    now = datetime.now(KST).strftime("%m/%d %H시")
    try:
        posts = fetch_posts()
        print(f"X에서 {len(posts)}개 가져옴")
        if not posts:
            tg_send(f"📭 Hyperliquid 트렌드 ({now}): 새 소식 없음")
            return
        history = load_history()
        known = history + watch_sent()  # 계정·채널 추적으로 이미 보낸 소식도 중복으로 본다
        fresh = drop_seen(posts, known)
        print(f"이전에 제안한 글 {len(posts) - len(fresh)}개 제외")
        candidates = sorted(fresh, key=score, reverse=True)[:CANDIDATES]
        selected = select(candidates, known) if candidates else []
        drafts = write_drafts([p for _, p in selected]) if selected else {}
    except Exception as e:
        tg_send(f"⚠️ Hyperliquid 트렌드 리포트 실패 ({now})\n\n{str(e)[:800]}")
        raise

    # 요약 목록 없이 소식별 초안 미리보기만 보낸다
    picked = [(drafts[i], p) for i, (summary, p) in enumerate(selected) if drafts.get(i)]
    for summary, p in selected:
        print(f"  - {summary} ({p['url']})")
    if not picked:  # 리포트가 돌았다는 것만 짧게 알린다
        tg_send(f"📭 Hyperliquid 트렌드 ({now}): 새 소식 없음")
    footer = load_footer() if picked else None
    results = {}  # 초안별 전송 결과 (history.json에 남겨 로그 없이도 확인할 수 있게)
    for draft, p in picked:
        try:
            send_draft(draft, p, footer)
            results[p["id"]] = "sent"
        except Exception as e:
            print(f"  ✗ 초안 전송 실패: {e}")
            results[p["id"]] = f"error: {str(e)[:200]}"
            try:
                tg_send(f"⚠️ 초안 전송 실패: {str(e)[:300]}\n\n{draft}")
            except Exception as e2:
                results[p["id"]] += f" / 알림도 실패: {str(e2)[:100]}"
    if not DRY_RUN:
        save_history(history, selected, results)


if __name__ == "__main__":
    main()
