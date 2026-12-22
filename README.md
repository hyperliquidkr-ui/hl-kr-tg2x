# Hyperliquid KR 공지 봇

Hyperliquid 한국 커뮤니티 텔레그램 공지방 운영을 돕는 봇 모음입니다.
모든 것은 **GitHub Actions**에서 돌아가고, 관리자는 **텔레그램 봇 DM**에서 버튼으로 승인만 합니다.

---

## 기능 한눈에 보기

| 기능 | 언제 | 관리자 DM에 오는 것 |
|---|---|---|
| **공지방 → X 미러** | 공지방에 글이 올라오면 | "X에 올릴까요?" + [✅ X에 게시] [❌ 건너뛰기] |
| **링크로 초안 쓰기** | DM에 X·웹사이트 링크(또는 공지 캡처)를 보내면 | 공지방 스타일 초안 + [📤 공지방에 게시] [❌ 건너뛰기] |
| **트렌드 리포트** | 6시간마다 (한국 09·15·21·03시) | X 화제글 중 1차 소식 초안 (없으면 제일 나은 1건) |
| **계정 추적** | 10분마다 | 지정한 X 계정의 새 원글 초안 |
| **텔레그램 채널 추적** | 10분마다 | 지정한 공개 채널의 새 공지 초안 (사진·영상 포함) |
| **테스트넷 알림** | 10분마다 | 테스트넷 새 무기한 선물·HIP-3 배포자 |
| **오늘의 성적표** | 매일 22:30 | hypurrscan 24h Fees 캡처 + 초안 |

흐름: **초안 → [📤 공지방에 게시] → 공지방에 그대로 복사 → "X에 올릴까요?" → [✅ X에 게시]**
버튼을 누른 메시지는 DM에서 자동으로 지워집니다. X 게시가 실패하거나 결과가 불확실하면 관리자 DM과 실제 게시 목록을 먼저 확인하세요.

### X에 올릴 때
- 공지 끝 푸터(공지방 | 채팅방 | X …)는 빼고 올립니다
- 마지막 X 링크는 **인용 트윗**으로 바꿉니다. 첫 글의 인용 권한이 명시적으로 거절된 경우에만 원문 링크를 넣어 한 번 시도합니다.
- 종목 기호가 여러 번 나오면 첫 기호만 유지한 X용 수정안을 관리자 DM에 표시합니다. 수정안을 확인하고 **수정안으로 X에 게시**를 눌러야 전송됩니다. 텔레그램 원문은 유지됩니다.
- 승인 후 통신 오류나 일부 게시가 발생하면 자동 재시도를 멈춥니다. 공개 목록을 확인하기 전에는 다시 올리지 마세요.
- 사진(최대 4장) 또는 GIF·영상 1개를 첨부합니다
- 긴 글은 Premium 기준 한 트윗 (`X_MAX_WEIGHT`=280이면 스레드로 나눔)

### 초안 스타일
`STYLE.md`가 기준입니다. 이 파일만 고치면 다음 초안부터 반영됩니다.
- 제목은 굵게, 본문은 텔레그램 인용 블록 (소제목이 있는 주간 업데이트형은 소제목만 인용)
- 푸터의 첫 줄과 커스텀 이모지는 DM 고정 메시지에서 가져옵니다(답장으로 `/footer`). 공지방 · 채팅방 · X · [웹사이트](https://hyperliquidkr.xyz/) 링크는 항상 코드에서 구성합니다. 기존 초안에서 링크 확인이 안 되면 게시를 보류하므로 새 초안으로 승인하세요.

---

## DM 명령어

| 명령 | 하는 일 |
|---|---|
| `/start`, `/status` | 설정 점검 (채널·권한·관리자 ID·푸터·X 키) |
| `/footer` (메시지에 답장) | 그 메시지를 초안 푸터로 고정 |
| 링크 보내기 | 공지방 스타일 초안 작성 (요청을 같이 써도 됨: "짧게") |
| 사진만 보내기 | 캡처 속 글로 초안 작성 (복사 막힌 채널용) |
| 초안에 답장 | "더 짧게" 등 수정 요청 |

---

## 구성

| 파일 | 역할 |
|---|---|
| `bot.py` | 상시 실행 봇: 미러, 버튼 처리, DM 초안, 계정·채널·테스트넷 추적, 정시 실행 |
| `trends.py` | 트렌드 리포트 (공통 함수: 초안 미리보기, 푸터, X 조회) |
| `writer.py` | 링크·캡처·채널 글로 초안 쓰기 |
| `scorecard.py` | 오늘의 성적표 (Playwright로 대시보드 캡처) |
| `STYLE.md` | 공지 스타일 가이드 (AI 프롬프트에 그대로 들어감) |
| `.github/workflows/mirror.yml` | 봇 실행 + **추적 설정** (`WATCH_*`) |
| `.github/workflows/trends.yml` | 트렌드 리포트 |
| `.github/workflows/scorecard.yml` | 성적표 |

### 계속 켜져 있는 구조
- `mirror.yml`은 한 번에 55분 돌고, 시작하자마자 다음 실행을 대기열에 걸어 끊김 없이 이어집니다
- GitHub 예약 실행(cron)은 자주 늦거나 빠지므로, **봇이 트렌드·성적표를 정시에 직접 실행**합니다.
  늦게 도착한 cron 실행은 `guard` 단계에서 건너뜁니다
- **봇을 멈추려면**: Actions → Telegram → X mirror → ⋯ → Disable workflow

### 저장되는 상태 (별도 브랜치)
| 브랜치 | 파일 | 내용 |
|---|---|---|
| `watch-state` | `watch.json` | 추적 계정·채널의 마지막 글 번호, 테스트넷 목록, **heartbeat**(봇 생존·처리 위치), **errors**(최근 오류) |
| `trends-state` | `history.json` | 최근 3일 트렌드 제안 (중복 방지) + 초안별 전송 결과 |

지워도 고장 나지 않습니다 (기준점부터 다시 쌓임).

---

## 설정

### Secrets (Settings → Secrets and variables → Actions)
| 이름 | 값 |
|---|---|
| `TELEGRAM_BOT_TOKEN` | @BotFather 봇 토큰 |
| `TELEGRAM_CHAT_ID` | 공지방 (`@채널아이디` 또는 `-100…`) |
| `TELEGRAM_ADMIN_ID` | 관리자 텔레그램 숫자 ID (봇에게 `/start` 보내면 알려줌) |
| `X_API_KEY`, `X_API_SECRET`, `X_ACCESS_TOKEN`, `X_ACCESS_TOKEN_SECRET` | X 개발자 콘솔 (Read and write, 크레딧 충전 필요) |
| `ANTHROPIC_API_KEY` | Claude API 키 |

### 워크플로 설정값 (`mirror.yml`의 env)
| 이름 | 예시 | 뜻 |
|---|---|---|
| `WATCH_ACCOUNTS` | `HyperliquidX,tradexyz,Crypto_McKenna:hype` | 추적할 X 계정. `:hype`는 관련 키워드가 있는 글만 |
| `WATCH_TG_CHANNELS` | `hyperliquid_announcements` | 추적할 텔레그램 공개 채널 (복사 제한 채널은 불가) |
| `WATCH_TESTNET` | `true` | 테스트넷 알림 |
| `X_MAX_WEIGHT` | `25000` (Premium) / `280` | X 글 길이 기준 |

### 트렌드 설정 (`trends.yml` / Variables)
| 이름 | 기본 | 뜻 |
|---|---|---|
| `TRENDS_FETCH_COUNT` | 50 | 한 번에 가져올 X 글 수 (비용 = 글 수 × 약 7원) |
| `TRENDS_WINDOW_HOURS` | 6 | 검색 기간 (실행 간격과 같게) |
| `TRENDS_QUERY` | `trends.py` 참고 | X 검색어 |

수동 실행: Actions → Hyperliquid trends report → Run workflow (`best_one` 체크 시 제일 나은 1건만)

---

## 다른 프로젝트에 적용하기

### 1. 저장소 복사
1. 이 저장소 Settings → **Template repository** 체크
2. **Use this template** → 새 저장소 생성 (Public 권장: Actions 무료)
3. 새 텔레그램 봇 생성 → 그 프로젝트 공지방 관리자로 추가 (메시지 게시 권한 포함)
4. 위 Secrets 입력. 텔레그램 3개는 새로, X·Claude 키는 같은 걸 써도 됨 (비용 합산)
5. 봇에게 `/start` → 받은 숫자를 `TELEGRAM_ADMIN_ID`에 → `/status`로 점검

### 2. 프로젝트에 맞게 바꿀 곳
| 파일 | 바꿀 것 |
|---|---|
| `STYLE.md` | 공지방 스타일·예시 (가장 중요) |
| `trends.py` | `QUERY` (검색어), `SELECT_SYSTEM`·`DRAFT_SYSTEM`의 프로젝트·채널 이름, `DEFAULT_FOOTER(_LINKS)`, 알림 문구의 "Hyperliquid" |
| `writer.py` | `WRITE_SYSTEM`의 프로젝트·채널 이름 |
| `bot.py` | `FOOTER_RE`·`/footer` 확인의 `Hyperliquid_KR`(푸터 이름), `HYPE_RE`(관련 글 키워드), 테스트넷 부분(`WATCH_TESTNET`, Hyperliquid 전용) |
| `mirror.yml` | `WATCH_ACCOUNTS`, `WATCH_TG_CHANNELS`, `WATCH_TESTNET` |
| `scorecard.py`, `scorecard.yml` | Hyperliquid 전용. 필요 없으면 `scorecard.yml` 삭제, `bot.py`의 `SCHEDULES`에서 제거 |

### 3. 비용 (월, 대략)
| 항목 | 금액 |
|---|---|
| X 검색 (50개 × 하루 4회) | 약 4만 원 |
| 계정·채널 추적 초안 | 새 글 1개당 약 150~200원 |
| X 게시 | 1건당 약 20원 (링크 포함 시 약 280원) |
| Claude (트렌드·초안) | 월 1~3만 원 |
| GitHub Actions | Public 저장소면 무료 |

---

## 문제가 생겼을 때

| 증상 | 확인 |
|---|---|
| DM에 아무 반응 없음 | 봇에게 `/status`. 답이 없으면 Actions에서 mirror 실행 중인지, `watch-state`의 `heartbeat` 시간이 최근인지 |
| 초안이 안 옴 | `watch-state`의 `errors`, `trends-state`의 각 항목 `result` |
| "다른 프로그램이 같은 봇 토큰…" 알림 | 같은 봇 토큰을 다른 곳(예: Claude Code 텔레그램 연결)에서 쓰는 중 → 해제 |
| X 게시 실패 `402 credits depleted` | X 개발자 콘솔에서 크레딧 충전 |
| 공지방 게시 실패 | 봇의 공지방 "메시지 게시" 권한 (`/status`) |
| 로고 이모지가 🌧로 보임 | 텔레그램 정책상 봇은 커스텀 이모지를 못 씀 → 게시 후 공지방에서 수정 |
| 성적표 캡처 실패 | hypurrscan 화면 구조 변경 → Actions → Daily scorecard → Run workflow (`debug` 체크) 결과로 점검 |
