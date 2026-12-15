# ai-office-relay

비서실 지시 · 메타 뮤즈 · 피클 AI · ✨ 제미나이를 한 대화방에서 이어 주는 중계 서버입니다.
FastAPI + Uvicorn, Render 무료 인스턴스($0/월) 기준으로 만들었습니다.

- 대시보드(`ai-office-web`, GitHub Pages)는 **Google 로그인 → 24시간 세션 토큰**으로 접속합니다.
- 메타 뮤즈와 피클 AI는 **`X-API-Key`(RELAY_SHARED_KEY)** 로만 접속합니다.
- **제미나이와 뮤즈는 서버가 직접 답합니다.** `GEMINI_API_KEY` 가 있으면 단건 지시·회의 차례를 서버가 Gemini REST API로 바로 응답합니다(실측 1~2초).
  제미나이는 실무·숫자·일정, 메타 뮤즈는 기획·카피·고객 심리를 맡는 별도 페르소나로 답합니다.
- 비밀값은 전부 환경변수에서만 읽습니다. 저장소에는 값이 하나도 들어 있지 않습니다.

---

## 1. 폴더 구조

```
ai-office-relay/
├── app/
│   ├── main.py          # FastAPI 앱 (엔드포인트 전부)
│   ├── config.py        # 환경변수 → Settings
│   ├── security.py      # X-API-Key 검증 · 24시간 HMAC 세션 · 분당 제한
│   ├── google_auth.py   # Google ID 토큰 검증(google-auth 또는 tokeninfo)
│   ├── meeting.py       # 자동 회의 규칙(턴 순서·본문 인용·무제한/턴 간격)
│   ├── scheduler.py     # 턴 간격 지연 실행(중지 시 예약 취소)
│   ├── gemini_client.py # 제미나이 REST 호출(urllib 만) + 503 재시도·예비 모델 폴백
│   ├── muse_client.py   # 뮤즈 페르소나(같은 키·같은 모델, 다른 system 프롬프트)
│   ├── store.py         # 상태 JSON 저장(원자적 쓰기·100건 유지·Gist 백업)
│   └── util.py
├── tests/               # pytest 161개
├── muse_relay.py        # 뮤즈·피클용 도우미(signal·pending·reply·feed·inject)
├── pickle_check.sh.example  # 피클 5분 확인용 check.sh 예시
├── requirements.txt · requirements-dev.txt · pytest.ini
├── .env.example
└── render.yaml          # Instance Type: free
```

## 2. 로컬 실행

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # 값을 채운 뒤
set -a; . ./.env; set +a
uvicorn app.main:app --reload --port 8000
# http://127.0.0.1:8000/health  →  {"ok": true, ...}
# http://127.0.0.1:8000/docs    →  Swagger UI
```

대시보드까지 같은 주소에서 보고 싶을 때만:

```bash
DEV_STATIC_DIR=../ai-office-web uvicorn app.main:app --reload --port 8000
```

## 3. 테스트

```bash
python -m pytest          # 161 passed
```

검증하는 것:

| 영역 | 내용 |
|---|---|
| Google 로그인 | 토큰 검증(모킹) → 허용 이메일 대조 → 24시간 세션 발급, 발급자·대상·미인증 메일 거부, 설정 누락 503 |
| 세션 토큰 | 위조·만료·변조 서명 거부, 401 → 로그아웃 |
| 공용 키 | 모든 기계용 엔드포인트에서 키 없음/오류 키 401, 키 비어 있으면 절대 통과 안 됨 |
| 자동 회의 | 4턴 생성·종료, 2·6·8·10턴 길이, 네 모드 순서(muse_pickle·pickle_gemini·all·gemini_muse), 직전 답변 인용, `turns_left=0` 종료 |
| 무제한·종료 | `meeting_turns=0` → `[자동 회의 n/∞]`·`turns_left=-1`·12턴 넘게 계속, `POST /meetings/{id}/stop` 이 대기 턴 정리·늦은 답변 무시·idempotent·모르는 id 404·인증 401 |
| 턴 간격 | `turn_interval_sec` 0·60·180·300·600 저장·이월, 90·601은 422, 0초는 즉시 다음 턴, 60초는 예약 후 도착(실측 60.2초), 간격 대기 중 stop 이면 예약 취소 |
| 제미나이 | 단건 지시 즉시 응답, 4턴회의에서 제미나이 턴 자동 응답, 키 없음·API 오류 시 안내문(서버 생존), 맥락 전달, health 노출 |
| 뮤즈 | `web`·`agent-room` 차례를 서버가 뮤즈 페르소나로 즉시 응답, 제미나이와 system 프롬프트가 실제로 다름, '뮤즈=AI 동료' 맥락이 제미나이 프롬프트에도 들어감, 피클 턴은 pending 유지, `MUSE_AUTO_REPLY=0`·키 없음이면 pending 유지, 세 모드 × 4·6·8·10턴 종료, 수동 트리거가 밀린 pending 정리 |
| 무한루프 방지 | 같은 `/reply` 두 번째 호출 409·턴 추가 없음, 같은 `meeting_id`에 pending이 있으면 추가 생성 없음, `meeting_turns` -1·51·99 → 422 |
| 실시간 핑퐁 | `gemini_muse`가 피클 차례 없이 제미나이↔뮤즈로만 4·6·8·10턴 완주, 무제한·즉각에서도 한 체인은 `GEMINI_MUSE_MAX_CHAIN`(10턴)에서 끊기고 안전 간격 뒤 다음 체인으로 재개, `turn_interval_sec` 존중, `/stop` 이 일시정지 예약도 취소 |
| 팀장 피드백 주입 | `/inject` 가 `X-API-Key` 전용(세션 토큰 401), 모르는 회의 404·중지된 회의 409, `injected` 항목이 턴 수를 올리지 않음, pending 있으면 중복 생성 없음, 쉬는 회의는 다음 제미나이 턴을 깨움, 피드백이 다음 프롬프트 맥락에 최우선 블록으로 들어감, `trigger_next=false` 면 기록만 |
| 업무 베이스 | 제미나이·뮤즈 시스템 프롬프트에 같은 업무·영업 베이스(소속·목표·타겟 기준·상품 강점·문구 원칙)와 성향·히스토리가 들어가고, 주소·가족·연락처 같은 사생활은 없음 |
| 저장 | 원자적 파일 쓰기(임시 파일 없음), 재시작 후 복원, 130건 → 100건 유지, pending·미확인 보존 |
| 제한 | 분당 초과 429 + `Retry-After`, CORS는 `ALLOWED_ORIGINS`만 허용 |

## 4. 엔드포인트

`/api/auth/google`과 `/health`를 빼고 전부 인증이 필요합니다.
인증은 `X-API-Key: <RELAY_SHARED_KEY>` 또는 `Authorization: Bearer <세션 토큰>` 둘 중 하나입니다.

| 메서드 | 경로 | 누가 | 하는 일 |
|---|---|---|---|
| GET | `/health` | 공개 | 상태 확인(Render 헬스체크) |
| POST | `/api/auth/google` | 대시보드 | `{id_token}` → 세션 토큰(`expires_in` 86400) |
| POST | `/api/muse-chat/send` | 대시보드 | `{message, target, meeting_turns, topic, meeting_mode, turn_interval_sec}` → 항목 1건 생성(`target=gemini`·`target=muse`면 서버가 바로 답함) |
| POST | `/api/muse-chat/meetings/{meeting_id}/stop` | 대시보드 | `🛑 회의 종료` — 진행 중 회의를 즉시 끝냄(대기 턴 `stopped` 처리, 예약된 다음 발언 취소). 같은 회의에 다시 불러도 200, 모르는 id는 404 |
| POST | `/api/muse-chat/meetings/{meeting_id}/inject` | 피클(기계) | `X-API-Key` 전용. `{feedback, trigger_next?}` → 팀장 정정·추가 지시 1건을 `source=pickle`·`status=done`·`injected=true` 로 추가. 대기 턴이 있으면 중복 생성 없이 맥락에만 반영하고, 쉬고 있으면 다음 발언자를 한 턴 열어 핑퐁을 재개. 모르는 회의 404, 이미 끝난 회의 409 |
| GET | `/api/muse-chat/signal` | 뮤즈·피클 | `has_pending`·`by_source` + **`pingpong_meetings`**(피클 앞 pending 없이 돌아가는 `gemini_muse` 회의 요약)과 `pingpong_review_needed` |
| GET | `/api/muse-chat/pending?for_agent=muse\|pickle\|gemini` | 뮤즈·피클 | 자기 몫 대기 항목 |
| POST | `/api/muse-chat/reply` | 뮤즈·피클 | `{id, reply}` → `pending→done` + 다음 턴 1건 |
| GET | `/api/muse-chat/replies?unacked_only=true` | 대시보드 | 답변 목록(폴링 25초) |
| POST | `/api/muse-chat/auto-answer` | 운영·피클 | 대기 중인 서버 몫(뮤즈·제미나이) 항목을 지금 바로 답함. `{ids?: [...], limit?: 10}` — 배포 전에 멈춘 pending 정리용 |
| POST | `/api/muse-chat/ack` | 대시보드 | `{id}` 또는 `{ids:[...]}` 확인 처리 |
| GET | `/api/agent-chat/feed` | 대시보드 | 대기+완료 시간순, **읽기 전용**(폴링 28초) |

항목 필드: `id`, `message`, `source`(`web`·`agent-room`·`pickle`·`gemini`), `status`(`pending`·`done`·`stopped`),
`reply`, `created_at`, `replied_at`, `acked`, `meeting_id`, `topic`, `meeting_mode`, `turn_index`, `max_turns`, `turns_left`,
`turn_interval_sec`, `awaiting_next_turn`, `next_turn_due_at`, `meeting_stopped`, `stopped_at`, `injected`.
(회의 다음 턴에는 `previous_item_id`가 함께 붙습니다. `injected=true` 는 팀장 피드백 항목이라 턴 수에 들어가지 않습니다.)

`/health` 는 `gemini_configured`(키 있음/없음)·`gemini_model`·`muse_configured`·`muse_auto_reply`·`meeting_modes`·
`pingpong`(`max_chain`·`pause_seconds`)·`version` 을 함께 돌려줍니다. 키 값 자체는 절대 나가지 않습니다.

### 자동 회의 규칙

- `meeting_turns`는 **0 또는 2~50**(기본 1). `1`이면 회의가 아니고, `2` 이상이면 그 턴 수만큼 도는 회의이며,
  **`0`은 무제한**입니다 — `🛑 회의 종료`(`/stop`) 전까지 계속 다음 턴이 생기고 헤더는 `[자동 회의 n/∞]`, `turns_left`는 `-1`입니다.
- `turn_interval_sec`는 턴 사이 간격(초)입니다 — **0(즉각) · 60 · 180 · 300 · 600** 만 받고 다른 값은 422.
  간격이 있으면 답변은 바로 저장되고 다음 턴만 그 시간 뒤에 생기며(그동안 `awaiting_next_turn=true`·`next_turn_due_at`),
  대기 중에 `/stop`을 부르면 예약이 취소되어 다음 발언이 실행되지 않습니다.
  간격 대기는 서버 프로세스 안에서만 유지되므로, 인스턴스가 재시작(무료 플랜의 잠들기·재배포)되면
  그 대기 중이던 다음 턴은 사라집니다(`STATE_PATH` 가 `/tmp` 라 feed 기록도 함께 비워집니다).
- `meeting_mode` 는 회의 참여 구성입니다.

  | 모드 | 순서 | 비고 |
  |---|---|---|
  | `muse_pickle` | 메타 뮤즈 → 피클 → 메타 뮤즈 … | API 기본값(예전 동작 그대로) |
  | `pickle_gemini` | 제미나이 → 피클 → 제미나이 … | 웹 기본 선택, 뮤즈 없이 2인 회의 |
  | `all` | 제미나이 → 피클 → 메타 뮤즈 → 제미나이 … | 3인 회의 |
  | `gemini_muse` | **제미나이 → 메타 뮤즈 → 제미나이 …** | **실시간 핑퐁** — 피클 차례가 아예 없다. 두 자리 모두 서버가 답하므로 5분 폴링 없이 몇 초 단위로 이어진다(웹 추천 모드) |

### 실시간 핑퐁(`gemini_muse`) — 안전 상한과 팀장 피드백

- **피클은 발언자로 끼지 않는다.** 피클은 `/api/muse-chat/meetings/{id}/inject` 로만 들어간다.
  (1턴에 사용자 맥락을 깔고 싶으면 `/send` 의 `message` 에 그 내용을 넣어 보내면 그 글이 1턴 프롬프트가 된다.)
- **연속 자동응답 상한**: 무제한(`meeting_turns=0`) + 즉각(`turn_interval_sec=0`)이면 체인이 끝없이
  재귀할 수 있어, 한 번의 요청 안에서는 **`GEMINI_MUSE_MAX_CHAIN`(기본 10턴)** 까지만 답한다.
  상한에 닿으면 다음 턴을 `pending` 으로 둔 채 **`GEMINI_MUSE_PAUSE_SEC`(기본 5초)** 쉬고 새 체인으로 잇는다.
  → 회의는 `/stop` 전까지 계속되지만, API 폭주·재귀 폭발·요청 스레드 정지가 생기지 않는다.
  두 값은 환경변수로 바꿀 수 있고 `/health` 의 `pingpong` 에서 현재 값을 확인할 수 있다.
- **간격을 골랐다면 그 간격을 그대로 존중한다.** `turn_interval_sec=60/180/300/600` 이면 체인 재귀 없이
  그 시간 뒤에 다음 턴이 생기고, 서버가 그 턴을 바로 답한다.
- **팀장 중간 피드백(`/inject`)**: 항목 1건(`source=pickle`, `status=done`, `injected=true`, `turn_index` 는
  현직 턴 그대로)을 넣는다. 턴 수를 올리지 않으므로 회의 길이·`turns_completed` 에 영향이 없고,
  다음 제미나이·뮤즈 프롬프트에는 `▶ 팀장(피클 AI) 중간 피드백 — 아래 흐름보다 우선한다` 블록으로 맨 앞에 들어간다.
  대기 턴이 이미 있으면 새 턴을 만들지 않고(중복 방지) 그 턴이 답해질 때 반영되며,
  대화가 쉬고 있으면(`trigger_next=true`, 기본) 다음 발언자를 한 턴 열어 핑퐁을 다시 굴린다.
- **피클 5분 점검**: 핑퐁 모드에선 `by_source.pickle` 이 0이라 예전 신호로는 피클이 영영 깨어나지 못한다.
  `/api/muse-chat/signal` 의 `pingpong_meetings`(회의별 `new_turns_since_feedback`·`feedback_count`)와
  `pingpong_review_needed` 를 보면 "피드백 이후 새 발언이 있어 볼 것이 있는" 회의만 골라낼 수 있다.

- **`gemini` 차례는 서버가 직접 답합니다.** `/send`·`/reply` 응답을 돌려준 뒤(BackgroundTasks) Gemini API를 불러 그 항목에 `reply`를 저장하고, 다음 턴이 또 제미나이면 이어서 답합니다.
- **뮤즈 차례(`source=web`·`agent-room`)도 서버가 직접 답합니다.** 키가 있고 `MUSE_AUTO_REPLY` 가 꺼지지 않은 상태(기본)라면 `muse_client` 가 뮤즈 페르소나로 답하고, 다음 턴이 또 뮤즈면 이어서 답합니다. 피클 차례(`source=pickle`)만 예전처럼 `pending` 으로 남아 피클이 5분 주기로 집어 갑니다. 외부 뮤즈 앱을 다시 붙일 때는 `MUSE_AUTO_REPLY=0` 으로 끄면 예전 동작(직접 폴링)으로 돌아갑니다.
- **페르소나 공통 베이스**: 제미나이·뮤즈 모두 `gemini_client.USER_PROFILE_BASE` 를 시스템 프롬프트에 함께 받습니다 —
  업무·영업 베이스(리뷰플레이스 소속·신규 매출 목표·S급 퓨어 인디 기준·B2B/원료사/OEM 제외·대행사 공식 실행 파트너 구조·
  검색유입 구매평/포토·동영상 리뷰/전 채널 강점·문구 원칙), 성향·의사결정 스타일(결론·숫자 우선, 파일럿→확장,
  현실성·팩트 체크, 역제안, 담백한 톤), 업무 히스토리(CRM 6,831건·핫리드·대행사 4곳·CRM v1.4.5).
  사생활(주소·가족·연락처·재무)은 넣지 않는다. 페르소나는 이 베이스 위에서만 갈린다(제미나이=실무·숫자, 뮤즈=크리에이티브).
- `/reply`로 `pending→done`이 될 때만 다음 턴이 **1건** 생깁니다.
- 다음 턴 본문에는 `[자동 회의 n/max] 주제` + **직전 발언과 그 화자**가 인용되어 맥락이 이어집니다. 제미나이·뮤즈에게도 이 맥락이 함께 전달됩니다.
- `turn_index == max_turns`가 되면 더 만들지 않고 회의가 끝납니다(`turns_left=0`). 무제한(`max_turns=0`)은 `/stop` 전까지 끝나지 않습니다.

무한루프 방지 3중 장치:

1. 턴 상한 `meeting_turns ∈ {0} ∪ [2, 50]` (범위 밖은 422) + 무제한도 `/stop`·pending 가드로 멈출 수 있음.
2. 이미 `done`인 항목에 `/reply`를 다시 보내면 **409 + 다음 턴 생성 없음**.
3. 같은 `meeting_id`에 `pending` 턴이 하나라도 있으면 새 턴을 만들지 않음.
4. 실시간 핑퐁(`gemini_muse`)은 피클 대기 없이 둘이 계속 이어지므로, **한 번의 자동응답 체인을 10턴으로 끊고
   5초 쉬어 이어 간다**(위의 안전 상한). 중지하면 예약된 다음 체인도 함께 취소된다.

## 5. Render 배포

1. Render → **New + → Blueprint** → 이 저장소 선택(`render.yaml` 자동 인식).
2. Instance Type이 **Free**인지 확인 → 환경변수 입력(아래 4개) → Deploy.
3. 배포 후 `https://<서비스>.onrender.com/health` 가 `{"ok":true}` 인지 확인.

| 환경변수 | 값 | 비고 |
|---|---|---|
| `RELAY_SHARED_KEY` | 48자 랜덤(금고에 저장됨) | Render·뮤즈·피클·check.sh 모두 같은 값 |
| `GOOGLE_CLIENT_ID` | OAuth 웹 클라이언트 ID | `config.js`의 값과 동일(공개 값) |
| `ALLOWED_EMAILS` | 로그인 허용 이메일 | 쉼표 구분 |
| `ALLOWED_ORIGINS` | `https://wy0727-prog.github.io` | 대시보드 주소(CORS) |
| `GEMINI_API_KEY` | 금고의 Gemini API 키 | **넣어야 제미나이·뮤즈가 답합니다.** 없으면 안내문만 남기고 서버는 정상 |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | `render.yaml` 기본값. 바꿀 때만 수정 |
| `GEMINI_FALLBACK_MODELS` | `gemini-3.1-flash-lite,gemini-flash-lite-latest` | 기본 모델이 503일 때 순서대로 넘어갈 예비 무료 모델 |
| `GEMINI_MAX_RETRIES` | `2` | 기본 모델 재시도 횟수(1초·2초 대기) |
| `MUSE_AUTO_REPLY` | `1` | 서버가 뮤즈 자리를 답함(기본). `0` 이면 예전처럼 pending 으로 남겨 외부 뮤즈 앱이 집어 감 |
| `GEMINI_MUSE_MAX_CHAIN` | `10` | 실시간 핑퐁 한 체인에서 연속 자동 응답하는 최대 턴(1 이상) |
| `GEMINI_MUSE_PAUSE_SEC` | `5` | 체인 사이 안전 간격(초). 0 이면 쉬지 않고 바로 다음 체인 |

### 제미나이 모델 고르는 법 (2026-12 실호출 기준)

| 모델 | 결과 |
|---|---|
| `gemini-3.5-flash-lite` | 즉시 200 OK — **기본값** |
| `gemini-3.1-flash-lite` · `gemini-flash-lite-latest` | 200 OK — **예비 모델**(2026-12-15 실호출) |
| `gemini-2.5-flash` / `gemini-2.5-flash-lite` | 404 no longer available to new users — 폴백 목록에 넣어도 404 로 건너뛸 뿐 |
| `gemini-3.x-flash`(비-lite) · `gemini-flash-latest` | 응답이 느려 타임아웃 |

### 503 과부하 대응 (2026-12-15 추가)

무료 API는 피크 타임에 `503 high demand` 를 자주 돌려줍니다. 이제 서버가 알아서 다시 부릅니다.

1. 기본 모델(`GEMINI_MODEL`)로 먼저 호출 → `503·502·504·500·429·시간초과·연결실패`면 **1초 → 2초** 쉬고 재시도(최대 2회).
2. 그래도 안 되면 **예비 모델**(`GEMINI_FALLBACK_MODELS`) 순서대로 자동 전환(모델당 첫 호출 + 1회 재시도).
3. `401·403·400`(키·요청 오류)은 다시 불러도 같으니 즉시 안내, `404`(단종 모델)는 다음 예비 모델로 바로 건너뜁니다.
4. 모든 모델이 실패하면 `❗ …응답을 받지 못했어요 (HTTP 503 … — 모델 3개를 7회 시도했지만 모두 실패)` 처럼 어느 모델을 몇 번 불렀는지 남깁니다. 전체 시도는 `GEMINI_RETRY_BUDGET_SECONDS`(기본 45초) 안에서 끝납니다.

재시도·폴백은 `gemini_client.generate_text_resilient()` 한 곳에 있고, 제미나이와 뮤즈가
`gemini_client.answer_text()` 를 같이 씁니다(페르소나만 다름). `/health` 에서
`gemini_fallback_models`·`gemini_max_retries` 로 현재 정책을 확인할 수 있습니다.

키가 없거나 API가 오류를 내면 서버는 죽지 않고 해당 항목 `reply` 에
`❗ 제미나이 API 키가 서버에 없어…` / `❗ 제미나이 응답을 받지 못했어요 (HTTP 429…)` 같은
안내를 남깁니다(회의도 멈추지 않습니다). 타임아웃은 `GEMINI_TIMEOUT_SECONDS`(기본 20초)입니다.
뮤즈도 같은 키로 답하며, 실패하면 `❗ 뮤즈 응답을 받지 못했어요 (…)` 를 남기고 회의는 다음 턴으로 넘어갑니다.
(키 자체가 없으면 뮤즈 차례는 `pending` 으로 남겨 외부 앱이 집어 갈 수 있게 둡니다.)

### 무료 플랜에서 알아 둘 것

- 15분 미사용 시 슬립 → 첫 요청이 몇 초 느립니다(429/타임아웃이 아니라 지연).
- 슬립·재배포마다 `/tmp`가 비워집니다. 필요하면 **비공개 Gist 백업**을 켜세요:
  `SNAPSHOT_GIST_ID` + `GITHUB_TOKEN`(gist 권한만)을 넣으면 저장이 60초에 한 번 Gist로 복사됩니다.
- 무료는 디스크 추가가 안 되므로 `/tmp` 이외 경로는 쓰지 않습니다.

## 6. (선택) 메타 뮤즈 앱을 따로 붙일 때 — 지금은 서버가 대신 답합니다

2026-12-15부터 뮤즈 차례는 서버(`muse_client`)가 직접 답합니다. 외부 뮤즈 앱을 다시 붙이려면
`MUSE_AUTO_REPLY=0` 으로 끄고 아래 프롬프트를 쓰십시오.

```
너는 메타 뮤즈. 아래 릴레이에 연결해, 지시가 오면 답해.
1. RELAY_SHARED_KEY는 보안 저장소에서 꺼내 쓰고, 채팅·코드에 평문으로 남기지 마.
2. 60초마다 GET {RELAY_URL}/api/muse-chat/signal → has_pending이 true일 때만
   GET {RELAY_URL}/api/muse-chat/pending?for_agent=muse →
   source가 "web" 또는 "agent-room"인 항목만 골라 답을 쓰고
   POST {RELAY_URL}/api/muse-chat/reply {"id": "...", "reply": "..."} (헤더 X-API-Key).
3. source="pickle" 항목은 절대 건드리지 마.
4. [자동 회의 n/m] 로 시작하는 메시지는 상대(피클)의 직전 의견이 인용돼 있어.
   그 흐름을 이어서 답하고, 마지막 턴(n/n)이면 답한 뒤 멈춰.
5. 429면 Retry-After 초만큼 쉬고, 3회 연속 실패하면 나에게 알려 줘.
   답변은 한국어 3~6문장, 회의 중에는 안건을 만들지 말고 직전 의견을 보완하는 데 집중해.
```

로컬에서 같은 일을 하려면 `muse_relay.py`:

```bash
export RELAY_URL=https://<서비스>.onrender.com
export RELAY_SHARED_KEY=...      # 금고에서 환경변수로만
python muse_relay.py signal
python muse_relay.py pending --for-agent muse
python muse_relay.py reply <item_id> "답변 본문"
python muse_relay.py inject <meeting_id> "팀장 정정·추가 지시"   # --no-trigger 로 기록만
```

## 7. 피클 AI 5분 확인

`pickle_check.sh.example`를 예약 작업의 `check.sh`로 쓰면, `source=pickle` 항목이 있을 때만
실행이 열리고(종료 코드 0) 없으면 조용히 끝납니다(종료 코드 1). 실행이 열리면 대기 항목 JSON이
그대로 출력되어 피클이 읽고 `/api/muse-chat/reply`로 답합니다.

## 8. 보안 메모

- 저장소에는 키·클라이언트 시크릿이 없습니다. `config.js`에는 공개 값(클라이언트 ID·릴레이 주소)만 둡니다.
- 세션 토큰은 `RELAY_SHARED_KEY`에서 파생한 키로 HMAC 서명하며 24시간 뒤 만료됩니다. 서버에 세션을 저장하지 않습니다.
- 대시보드는 토큰을 `sessionStorage`에만 두고, 401을 받으면 즉시 로그아웃 화면으로 돌아갑니다.
- 공용 키를 바꾸면 발급된 세션도 모두 무효가 됩니다(다시 로그인).
- `X-API-Key` 비교는 상수 시간 비교이고, 키가 비어 있는 서버는 어떤 요청도 통과시키지 않습니다.
