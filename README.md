# TalkBridge (`talkbridge-mcp`) **v0.2.0**

> 💬 **판매자·영업자·컨설턴트·병원·샵을 위한 X / LINE / 카카오톡 비즈니스 세일즈·예약 대화 MCP — 잠재고객과의 대화를 24시간 자동으로 이어 가고, 미팅·예약 약속을 성사시켜 캘린더와 보고서로 정리합니다.**

X(트위터) API v2 + LINE Messaging API(공식계정) + **카카오톡 비즈니스(카카오 i 오픈빌더 스킬 서버 + 상담톡·알림톡 딜러사 API)** 를 한 MCP 서버로 묶어, AI 에이전트(Claude Desktop · Claude Code · Cursor)나 주기 워커가
① 24시간 자동응답(실전 컨셉 프리셋 · FAQ · 선택적 LLM) → ② **컨셉에 맞는 말투로 자연스럽게 일정·장소 제안 → 약속 성사** →
③ **iCalendar(.ics) · Google Calendar 등록** → ④ **대화 요약 보고서(Markdown)** 까지 이어 주는 **세일즈·예약 클로징 MCP**입니다.

- 공개명: **TalkBridge** · 패키지/저장소명: `talkbridge-mcp` · MCP Registry 네임스페이스 `io.github.baebae-creator/talkbridge-mcp`
- 도구 **26개** = 상태·조회 4 + 가이드 4(`get_channel_status` · `list_concept_presets` · `list_contact_memory` · `delete_contact_memory`) + 자동응답·운영 12 + 약속·캘린더·보고서 6
- **대화 호흡(pacing) + 상대 정보 메모(`contact_memory`)** — 첫 인사에는 약속을 꺼내지 않고 상대의 직업·관심사·취향·선호 시간대·지역·니즈를 대화 중 자동으로 메모(`contact_memory`)해 천천히 뜸을 들인 뒤 맞춤 대화로 약속을 잡습니다
- **실전 컨셉 프리셋 7종** — 💼 적극 세일즈 클로징(`charming` / `sales`) · 😊 친근한 일상 응대(`friendly`) · 🏥 병원·클리닉 예약(`clinic`) · 💇 샵·매장 예약(`shop`) · 💘 바람둥이/연애·썸(`flirt`) · 🎨 내 말투 복제(`my_style`). 각 프리셋에 시스템 프롬프트·**추천 캘린더 일정 제목/장소 템플릿**·시뮬레이터 시나리오 예시 포함
- Python 3.10+ · `mcp` SDK(FastMCP 1.x / `MCPServer` 2.x 호환, mcp 2.3.0에서 검증) · SQLite · 표준 라이브러리 `urllib` + `hmac` 만 사용(추가 HTTP 라이브러리 없음)
- 원격 HTTP MCP(`streamable-http` · `sse`) + Bearer 인증 + `/healthz` + `/webhooks/line` · `/webhooks/x` + **`/webhook/kakao`**(별칭 `/webhooks/kakao`, 오픈빌더 스킬 서버) + `TALKBRIDGE_ALLOWED_HOSTS`(DNS 리바인딩 보호) + Dockerfile/워커
- **API 키 없이도** 내장 샘플 대화·이벤트(`is_sample: true`)와 모의 HTTP 로 100% 동작합니다. **실발송은 `TALKBRIDGE_ENABLE_LIVE=1` 게이트를 통과해야만** 일어납니다(기본 드라이런).

> 💛 **카카오톡 비즈니스 참고**: **일반 개인 카카오톡 계정은 연결할 수 없습니다** — 카카오 공개 API 가 없고 약관상 봇·자동화가 금지되어 있어요. **사업자(카카오 비즈니스) 카카오톡 채널 + 카카오 i 오픈빌더 봇**이 필요하며, 인바운드는 오픈빌더 스킬 웹훅(`POST /webhook/kakao`)으로, 아웃바운드(상담톡·알림톡)는 공식 딜러사(Solapi / NHN Cloud / Bizmsg / 범용 REST)로 발송합니다.

> ⚠️ **검증 한계(정직한 고지)**
> - 내장 샘플 대화 3건·메시지 6건·에스컬레이션 1건·LINE 이벤트 6건·X 멘션/DM 4건·카카오 오픈빌더 스킬 요청 1건은 **샘플**(`is_sample: true`)이며 실제 고객 데이터가 아닙니다.
> - 카카오톡 비즈니스 어댑터(오픈빌더 스킬 요청 파싱·스킬 응답 v2.0·딜러사 요청 빌더 4종)도 **모의 HTTP 단위 테스트로만 검증**했습니다. 실제 딜러사 계약·발신 프로필 키·알림톡 템플릿 승인·오픈빌더 봇 연결은 실계정으로 재확인이 필요합니다.
> - LINE Messaging API(`X-Line-Signature` HMAC-SHA256, `/v2/bot/message/reply` · `/push`) 와 X API v2(OAuth 2.0 Bearer, OAuth 1.0a HMAC-SHA1 서명, `/2/uploads` 없음 — `/2/users/:id/mentions` · `/2/dm_events` · `POST /2/tweets` · `POST /2/dm_conversations/with/:participant_id/messages`, Account Activity 웹훅 서명·CRC) 어댑터는 **실 API 키 없이 모의 HTTP 단위 테스트로만 검증**했습니다. 실제 계정 권한(DM 권한, OAuth 1.0a Read and Write, X 유료 플랜·크레딧, LINE 채널 토큰)과 응답 스키마는 키 발급 후 재확인이 필요합니다.
> - X API 비용 단가는 **추정치**(DM 수신 $0.010, DM 발신 $0.015, 멘션 답글 $0.010, 멘션 조회 $0.005 등)이며 실제 청구액은 X 개발자 콘솔에서 확인해야 합니다. 비용 상한(`TALKBRIDGE_X_DAILY_BUDGET_USD`)은 이 추정 단가로 원장(`cost_ledger`)을 기록해 계산합니다.
> - Google Calendar API(`POST /calendar/v3/calendars/{calendar_id}/events`)도 모의 HTTP 로만 검증했습니다. 자격증명이 없으면 표준 `.ics` 파일과 구조화된 캘린더 이벤트 JSON 으로 대체합니다.
> - TalkBridge 는 **LINE · X · Kakao · Google 의 공식 제품이 아니며** 제휴·인증 관계가 없습니다. 각 상표는 해당 소유자의 것입니다.
> - **적극 세일즈 모드가 기본값**입니다 — 연속 자동응답 상한·일일 상한·쿨다운은 `0`(무제한/없음), X 일일 비용 상한은 `$50.00`이 기본이고 원할 때만 환경변수로 조입니다. `charming` 톤은 상대가 한 번 망설이거나 거절해도 바로 물러나지 않고 대안 날짜·장소를 제시하며 다시 클로징하되, **명시적 수신거부·강한 욕설에는 즉시 물러나고, 과한 성적 표현·개인정보 요구는 금지**합니다. 봇 자기 메시지 무시·PII 마스킹·STOP/킬 스위치는 항상 유지됩니다. 실제 운영에서는 각 플랫폼의 스팸·자동화 정책과 지역 광고·개인정보 규정을 함께 확인하세요.

---

## 1. 아키텍처

```
X (트위터) API v2  ── 웹훅(/webhooks/x) · 워커 폴링(멘션/DM) ──┐
LINE Messaging API ── 웹훅(/webhooks/line, X-Line-Signature) ─┤
카카오톡 비즈니스 ── 오픈빌더 스킬(/webhook/kakao) ─────────────┤  아웃바운드: 상담톡·알림톡 딜러사(Solapi/NHN/Bizmsg/generic)
                                                              ▼
무한루프 방지(자기 메시지·중복 무시) → PII·금칙어 마스킹 → 킬 스위치 → 자동응답 모드 → 쿨다운(기본 0)
   → [약속 목표 수락/거절 감지 → 확정 / 첫 거절엔 대안 제시(적극 세일즈) → 두 번째·수신거부엔 물러남] → 연속 미답변
   → 에스컬레이션 트리거(환불·분쟁·결제오류·욕설·금칙어·PII) → 루프 가드(기본 무제한) → X 일일 비용 상한(기본 $50)
   → FAQ / LLM(말투 지문 + Few-shot) / 페르소나 템플릿
   → 랜덤 지연(지터 + 타이핑 시간) → 실발송 게이트(ENABLE_LIVE·자격증명·예산) → 발송/드라이런 → 기록
                                                              │
     ┌────────────────────┬────────────────────────────┬─────┴──────────────────────┐
     ▼                    ▼                            ▼                            ▼
┌──────────────┐  ┌────────────────────┐   ┌────────────────────────┐   ┌────────────────────────┐
│ engine.py    │  │ persona.py         │   │ guard.py               │   │ delay.py               │
│ 수신 파이프라인│  │ 컨셉 프리셋 7종     │   │ PII·금칙어 마스킹        │   │ 랜덤 지터 + 타이핑 가산   │
│ 약속·캘린더·  │  │ FAQ 매칭·검증       │   │ 에스컬레이션 트리거       │   │ LINE replyToken 안전 상한│
│ 보고서 조율   │  │ LLM(OpenAI/Gemini) │   │ 수락 감지·킬 스위치·쿨다운 │   │ push 폴백·TEST_NO_SLEEP  │
└──────────────┘  └────────────────────┘   └────────────────────────┘   └────────────────────────┘
     │                    │                            │                            │
     ▼                    ▼                            ▼                            ▼
┌────────────────────────────────────────────────────────────────────────────────────────────┐
│ calendar.py  iCalendar(.ics, RFC 5545) · Google Calendar events.insert 어댑터               │
│ report.py    대화 요약 보고서 reports/{conversation_id}_{date}.md                            │
│ db.py        SQLite: conversations · messages · personas · faq_rules · escalations ·        │
│              cost_ledger · appointments · runtime_state                                     │
│ adapters/    line.py(X-Line-Signature·reply·push) · x.py(Bearer/OAuth1.0a·mentions·DM·CRC)  │
│              kakao.py(오픈빌더 스킬 요청 파싱·스킬 응답 v2.0·딜러사 아웃바운드 4종)            │
│ remote.py    SSE/Streamable HTTP · Bearer 인증 · /healthz · /webhooks/line · /webhooks/x    │
│              · /webhook/kakao(오픈빌더 스킬 서버)                                            │
│ worker.py    주기 루프: X 멘션/DM 폴링 → 자동응답 → 비용/에스컬레이션/약속 요약              │
│ server.py    MCP 도구 26개 · --check · --list-tools · stdio/HTTP                           │
└────────────────────────────────────────────────────────────────────────────────────────────┘
```

```
talkbridge-mcp/
  pyproject.toml · .env.example · .gitignore · server.json · Dockerfile · docker-compose.yml · LICENSE · README.md
  src/talkbridge_mcp/
    server.py · engine.py · persona.py · guard.py · style.py · delay.py · calendar.py · report.py
    config.py · db.py · remote.py · worker.py · util.py
    adapters/line.py · x.py · kakao.py · base.py · __init__.py
    data/sample_data.json       # 샘플 대화 3건 · 메시지 6건 · 에스컬레이션 1건 (is_sample: true)
    data/sample_events.json     # 샘플 LINE 웹훅 6건 · X 멘션/DM 4건 · 카카오 스킬 요청 1건 (is_sample: true)
  tests/                        # pytest 129개
```

---

## 2. MCP 도구 26개

### 2-1. 상태 · 조회 · 가이드 (8)

| 도구 | 입력(핵심) | 출력(핵심) |
|---|---|---|
| `get_status` | — | 연결·실발송 게이트(드라이런/라이브)·킬 스위치·자동응답 모드·X 예산 사용률·**응답 속도 프로파일(`reply_speed`)**·컨셉 프리셋 요약·DB 카운트 |
| `get_channel_status` | — | **채널별 연결 상태** — LINE · X · **카카오톡 비즈니스**(오픈빌더 스킬 `/webhook/kakao`·딜러사 provider·스킬/아웃바운드 설정 여부·실발송 가능 여부·차단 사유·"일반 개인 카톡 불가" 안내) + 컨셉 프리셋 요약(비밀 값 비노출) |
| `list_concept_presets` | — | **실전 컨셉 프리셋 7종**의 시스템 프롬프트(`system_prompt_suffix`)·추천 캘린더 제목/장소 템플릿·시뮬레이터 시나리오 예시·확정/거절 문구·`push_on_decline`·**기본 호흡(`default_pacing`)·단계별 데모 템플릿(`stage_replies`: offer/rapport/explore/step_back)** |
| `list_contact_memory` | `conversation_id?` `category?` `limit?` | **상대 정보 메모(contact_memory)** — 대화 중 자동 추출된 직업·관심사·취향·선호 시간대·지역·니즈·반려동물·예산 목록(그룹·한 줄 요약 포함) |
| `delete_contact_memory` | `memory_id` | 상대 정보 메모 1건 삭제 |
| `list_conversations` | `platform` `status` `limit` `include_sample` | 대화 목록 + 마지막 메시지·메시지 수·열린 에스컬레이션·약속 수·**상대 정보 메모(`memory_count`·`memory_tags`·`memory_summary`)** |
| `get_conversation_history` | `conversation_id` 또는 `platform`+`user_id` | 전체 메시지(마스킹 본문·지연·상태) + 에스컬레이션 + 약속 이력 + **상대 정보 메모(`contact_memory`)** |
| `get_cost_report` | `days` `platform` `detailed` | 오늘/일별/작업별 X 비용 추정 원장 + 일일 예산 사용률 |

### 2-2. 자동응답 · 운영 (12)

| 도구 | 입력(핵심) | 출력(핵심) |
|---|---|---|
| `send_reply` | `conversation_id` `text` `apply_delay` `delay_override` | 운영자 답장(LINE push / X 마지막 멘션 답글·DM). **`delay_s`·`scheduled_delay_s`·`delay`·`reply_speed` 포함**, 연속 자동응답 카운터 초기화 |
| `configure_persona` | `persona_id` `tone_preset`(charming / sales / friendly / clinic / shop / flirt / my_style) **`pacing`(fast / normal / slow)** `name` `tone` `system_prompt` `banned_words` `fallback_reply` `greeting` `escalation_ack` **`delay_min_s` `delay_max_s` `typing_cps`** `reset_speed_profile` `clear_style_profile` | 페르소나 저장 + 프리셋 정보(이모지·캘린더 템플릿·시나리오 예시·기본 호흡·단계별 템플릿·`recommended_calendar`) + **`pacing_info`(selected·effective·default_for_preset·options·min_turns)** + `reply_speed`·`sample_delay_s`·`delay_preview`(계산된 지연) + `has_style_profile`·`style_summary` |
| `learn_style_profile` | `samples`(줄바꿈 10~30줄 또는 JSON 배열) `persona_id` `tone_preset?` | **내 말투 복제(Style Clone)** — 말투 지문(`style_profile`: 평균 문장 길이·종결어미·격식·ㅋㅋ/ㅎㅎ·이모지·추임새·문장부호/줄바꿈 습관) + Few-shot 예시 5~10개를 추출해 `personas` 테이블에 저장. `tone_preset` 비우면 `my_style`, 다른 톤을 주면 그 톤 위에 지문 오버레이 |
| `clone_my_style` | `samples` `persona_id` `tone_preset?` | `learn_style_profile` 별칭 — 내 문장 샘플로 말투 복제를 켠다 |
| `upsert_faq_rule` | `rule_json` (`faq_id?` `name` `platform` `keywords` `pattern` `reply` `priority` `enabled` `requires_human`) | 검증·저장(키워드 부분일치 / 정규식) |
| `list_faq_rules` | `platform` `enabled_only` | FAQ 규칙 목록(우선순위 순) |
| `simulate_reply` | `platform` `text` `conversation_id?` `user_id?` `persona_id?` `use_llm?` `delay_override?` | **DB 무변경** 미리보기: 마스킹·트리거·응답 초안(톤 반영)·**`delay_s`·`delay_profile`·`reply_speed`**·루프 가드 예측 |
| `process_incoming_event` | `event_json` (정규화 이벤트 / LINE 웹훅 / X 샘플·웹훅 / **카카오 오픈빌더 스킬 요청(`userRequest`)** / 목록) `delay_override?` | 파이프라인 실행 결과(action·reply·escalation·guard·**`scheduled_delay_s`·`delay`·`reply_speed`**). `platform:"kakao_biz"` 는 `reply_via:"skill"` 이면 스킬 응답, 아니면 딜러사 아웃바운드로 발송 |
| `list_escalations` | `status` `platform` `limit` | 에스컬레이션 큐(트리거·라벨·마스킹 원문) |
| `resolve_escalation` | `escalation_id` `resolution_note` `resolved_by` | 처리 완료 + 대화 연속 카운터 초기화 |
| `set_auto_reply_mode` | `mode`(auto/off) `reason` | 24시간 자동응답 모드 전환(DB runtime_state, 환경변수보다 우선) |
| `set_kill_switch` | `enabled` `reason` | 비상 킬 스위치 ON/OFF |

### 2-3. 약속 · 캘린더 · 보고서 (6)

| 도구 | 입력(핵심) | 출력(핵심) |
|---|---|---|
| `set_appointment_goal` | `conversation_id` 또는 `platform`+`user_id`, `title` `date` `time_start` `time_end?` `duration_minutes` `location` `memo` `timezone` `auto_confirm_on_acceptance` | `proposed` 약속 목표 저장(수락 대기) + 수락 감지 예시 + `recommended_calendar`(컨셉 추천 제목/장소 템플릿). `title` 을 비우면 현재 컨셉의 추천 일정 제목이 자동으로 채워집니다(예: `🏥 김민수 진료 예약`) |
| `finalize_appointment` | `appointment_id` 또는 `conversation_id`, `date` `start_time` `end_time` `duration_minutes` `location` `title` `memo` `send_confirmation` `register_calendar` `export_ics` `confirmation_message` `delay_override` | `confirmed` 확정 → `.ics` 생성 → Google Calendar 등록(또는 이벤트 JSON) → 확정 안내 답장(지연·가드 준수) |
| `list_appointments` | `status` `conversation_id` `platform` `limit` | 약속 목록(시각·장소·캘린더 정보) |
| `export_calendar_ics` | `appointment_id` 또는 `conversation_id` | 표준 `.ics` 파일 저장 경로·크기·(단건은) 내용. 인자 없으면 확정 약속 전체 |
| `summarize_conversation_report` | `conversation_id` `use_llm?` | **`reports/{conversation_id}_{date}.md`** 요약 보고서 생성 + 경로·요약·Markdown(**`## 2. 상대 정보 메모 (contact_memory)` 섹션 포함**) 반환 |
| `get_talkbridge_status` | `include_recent` | 설정(비밀 제외)·플랫폼/LLM/캘린더 상태·카운트·최근 기록·마지막 워커 실행 |

---

## 3. 24시간 자동응답 파이프라인 & 안전 가드

`process_incoming_event`(MCP) · `/webhooks/line` · `/webhooks/x` · `worker` 모두 같은 `engine` 파이프라인을 탑니다.

1. **정규화** — LINE 웹훅 원문 / X 멘션·DM(Account Activity 포함) / 단순 이벤트 dict / 이벤트 목록 → 공통 이벤트(`event_id`·`event_type`·`user_id`·`text`·`reply_token`·`tweet_id`·`is_self`·`is_sample`).
2. **무시** — 봇 자기 메시지(`is_self`), 중복 이벤트(`event_id` 이미 처리), 비텍스트(이미지·스티커), 미지원 이벤트(postback·unfollow 등).
3. **저장(마스킹)** — 수신 메시지는 **원문 PII 없이** 마스킹된 본문만 저장(`messages.meta.pii_masked`).
4. **킬 스위치** — `TALKBRIDGE_KILL_SWITCH=1` · STOP 파일 · `set_kill_switch` 도구(DB) 중 하나라도 켜지면 `blocked`(수신 저장만).
5. **자동응답 모드** — `auto`(기본 24h) | `off`. `off` 면 수신 저장만 하고 `skipped`.
6. **쿨다운** — 같은 사용자/스레드에 `TALKBRIDGE_COOLDOWN_SEC`(기본 `0`=없음, 별칭 `TALKBRIDGE_COOLDOWN_S`) 내 재응답 → `skipped_cooldown`. `20`처럼 조이면 동작합니다.
7. **약속 목표 수락/거절 감지** — `proposed` 약속이 있으면 상대 메시지에서 수락("좋아요", "그때 뵐게요", "오케이 3시에 봬요"…) / 가벼운 거절·망설임("어려워요", "다른 시간", "안 돼요"…) / 명시적 수신거부("연락하지 마세요", "관심 없어요"…)를 감지.
   - 수락 → 즉시 **확정**(`appointment_confirmed`): `.ics` 생성 · Google Calendar 등록(가능 시) · 확정 안내 답장(랜덤 지연).
   - 속도 경계 표현("급하네요", "벌써요", "부담스러워요", "천천히", "아직") → **밀지 않고 한 발 물러섬**(`appointment_step_back`, `stage_replies.step_back`, 목표 `proposed` 유지 · `meta.pace_backoffs`+1).
   - 첫 거절/망설임 + 적극 클로징 프리셋(`charming` · `sales` · `flirt` · `my_style`) → **대안 날짜·장소를 제시하며 다시 클로징**(`appointment_declined_followup`, 프리셋 `decline_followup` — 제안 날짜 기준 +1일/+3일 등 대안과 다른 장소 제안, 목표 `proposed` 유지).
   - 두 번째 거절·`friendly` · `clinic` · `shop` 톤·명시적 수신거부 → **매너 있게 물러나는 답장**(`appointment_declined`, `decline_reply`, 수신거부는 `appointment_goal_opted_out`). 강한 욕설·환불·분쟁 등 트리거가 함께면 밀당 없이 9) 에스컬레이션으로.
8. **연속 미답변** — 마지막 발신 이후 수신이 `TALKBRIDGE_UNANSWERED_ESCALATE_AFTER`(기본 3)건 이상 → `unanswered_streak` 에스컬레이션.
9. **에스컬레이션 트리거** — 아래 중 하나면 자동응답 대신 **에스컬레이션 큐 적재 + 안내 답장**(`TALKBRIDGE_ESCALATION_ACK_ENABLED`):
   - `refund` 환불/반품/결제취소, `payment_error` 결제오류·이중결제, `dispute` 분쟁·법적 언급
   - `abuse` 욕설, `banned_word` 페르소나 금칙어, `pii` 이메일·전화번호·주민번호·카드번호 포함
10. **루프 가드(기본 무제한)** — 스레드(대화)당 연속 자동응답 상한(`TALKBRIDGE_MAX_CONSECUTIVE_AUTO_REPLIES`, 기본 `0`=무제한, 별칭 `TALKBRIDGE_MAX_CONSECUTIVE_BOT_REPLIES`) · 유저당 24시간 일일 상한(`TALKBRIDGE_MAX_AUTO_REPLIES_PER_USER_PER_DAY`, 기본 `0`=무제한). 원할 때 `3` / `20` 처럼 조이면 초과 시 자동응답 없이 `consecutive_limit`/`daily_limit` 에스컬레이션. 운영자 답장(`send_reply`)·에스컬레이션 처리(`resolve_escalation`)가 카운터를 초기화합니다.
11. **X 일일 비용 상한** — 실발송이 가능한 상태에서 오늘 지출 + 다음 작업 단가가 `TALKBRIDGE_X_DAILY_BUDGET_USD`(기본 `50.00`, `0`=무제한)를 넘으면 발송 대신 `x_budget_cap` 에스컬레이션.
12. **응답 구성** — FAQ 키워드/정규식 매칭 → (없으면) LLM(`OPENAI_API_KEY` 또는 `GEMINI_API_KEY`) → (없거나 실패) 페르소나 폴백 템플릿. FAQ 미매칭이면 `TALKBRIDGE_ESCALATE_ON_NO_FAQ=1`(기본)로 사람 확인 에스컬레이션(`no_faq_match`)을 함께 만듭니다. `requires_human` FAQ 규칙은 `faq_requires_human`으로 에스컬레이션.
13. **랜덤 지연 계산** → **실발송 게이트**(`TALKBRIDGE_ENABLE_LIVE=1` + 킬 스위치 꺼짐 + 자격증명 + X 예산) 통과 시에만 실제 API 호출, 아니면 드라이런으로 기록.
14. **기록** — 발신 메시지(상태·`delay_s`·`scheduled_delay_s`·지연 상세·게이트 사유·LLM 메타), 대화 카운터, X 비용 원장(`mention_reply`·`dm_send` 등) 갱신.

> **드라이런 기본값**: `TALKBRIDGE_ENABLE_LIVE=0` 이면 모든 응답이 `status: "dry_run"` 으로 DB 에만 기록됩니다(연속 카운터·에스컬레이션·약속 확정·.ics 생성도 동일하게 동작 → 루프 가드까지 그대로 검증 가능). 외부 부작용(발송·Google Calendar 등록)은 `ENABLE_LIVE=1` 이후에만 발생합니다.

### 실발송 게이트가 막힌 이유는 결과의 `send.gate.reasons` 에 그대로 나옵니다
예: `TALKBRIDGE_ENABLE_LIVE=0 (실발송 게이트 꺼짐 — 드라이런)`, `LINE 자격증명 미설정 (...)`, `킬 스위치 ON (set_kill_switch) — ...`, `STOP 파일 존재 (...)`.

---

## 4. 실전 컨셉 프리셋 — `charming`(세일즈) · `friendly` · `clinic` · `shop` · `flirt` · `sales` · `my_style`

기본 페르소나(`persona_id="default"`)는 **`tone_preset="charming"`** 입니다. `list_concept_presets` 로 전체 프리셋(시스템 프롬프트·추천 캘린더 제목/장소 템플릿·시뮬레이터 시나리오 예시)을 볼 수 있습니다.

| 프리셋 ID | 이름 | 핵심 흐름 | 추천 캘린더 제목 템플릿 | 거절 시 |
|---|---|---|---|---|
| `charming` / `sales` | 💼 적극 세일즈 클로징 | 고객 호감 → 상담·미팅·계약 약속 클로징, 첫 망설임엔 대안 제시 | `💼 {name} 상담·미팅` · `{place}` | 첫 거절 대안 제시(`push_on_decline: true`) |
| `friendly` | 😊 친근한 일상 응대 | 부담 없이 편안한 톤, 사실 위주 안내 | `😊 {name} 약속` · `{place}` | 정중히 물러남 |
| `clinic` | 🏥 병원·클리닉 예약 | 진료과/원장님·가능 시간 안내 → 초진/재진 확인 → 증상·희망일 수집 → 예약 확정·캘린더 등록 (응급 증상은 119/응급실 안내, 진단·처방 단정 금지) | `🏥 {name} 진료 예약` · `{place} (진료과·원장님 확인)` | 정중히 물러남 |
| `shop` | 💇 샵·매장 예약 | 헤어·네일·피부·필라테스 등 시술/코스 선택 → 노쇼 방지 안내 → 날짜·시간 예약 클로징 | `💇 {name} 시술 예약` · `{place} (시술·코스 확인)` | 정중히 물러남 |
| `flirt` | 💘 바람둥이 / 연애·썸 | 재치 있는 밀당, 상대 반응에 맞춘 텐션 조절, 자연스럽게 데이트 날짜·장소 약속 (과한 성적 표현·집착 금지) | `💘 {name} 데이트` · `{place} (분위기 좋은 곳)` | 첫 거절 대안 제시(`push_on_decline: true`) |
| `my_style` | 🎨 내 말투 복제 | 말투 지문 + Few-shot 으로 내 실제 말투 그대로 | `🗓 {name} 약속` · `{place}` | 첫 거절 대안 제시 |

각 프리셋에는 ① 시스템 프롬프트(`system_prompt_suffix` — LLM 프롬프트에 자동 주입) ② 추천 캘린더 일정 제목/장소 템플릿(`calendar_title_template` · `calendar_location_template` · `calendar_place_hint`) ③ 시뮬레이터 테스트 시나리오 예시(`scenario_examples`, 예: clinic `"재진인데 다음 주 화요일 오전은 되나요?"`, shop `"헤어 커트랑 염색 같이 하고 싶어요"`, flirt `"이번 주말에 시간 돼요?"`) ④ 확정·거절·폴백 문구가 함께 들어 있습니다. `set_appointment_goal` 에서 `title` 을 비우면 컨셉 추천 제목이 자동으로 채워집니다.

```
configure_persona(tone_preset="clinic")   # 🏥 병원·클리닉 예약 컨셉으로 전환
list_concept_presets()                    # 7종 프리셋의 프롬프트·템플릿·시나리오 예시
```

### 4-1. `charming` — 꼬시는 말투(설레는 세일즈 클로징)

딱딱한 CS/비서 말투가 아니라, **판매자·영업자·컨설턴트가 고객에게 부담 없이 호감을 사고 자연스럽게 상담·방문·미팅 약속으로 클로징하는 대화체**입니다.

- **기본 문구**: 가벼운 공감·칭찬·위트 + 장난스러운 질문으로 티키타카 → 타이밍을 봐서 일정·장소 제안.
- **FAQ 답변 스타일링**: `charming` 이면 FAQ 답변 앞에 가벼운 리액션(`좋은 질문이에요! 😊 `, `오, 그거 궁금하셨군요! ` …), 뒤에 한마디(`혹시 더 궁금한 점 있으시면…`, `원하시면 이어서 상담·방문 일정도 편하게 잡아 드릴게요 😉` …)가 붙습니다(응답 텍스트 해시 기반 결정적 선택).
- **LLM 시스템 프롬프트**에 `[톤 지침 — charming 꼬시는 말투(적극 세일즈 클로징)]` 과 `[응대 원칙]` 이 자동으로 붙습니다.
- **약속 확정 · 거절 문구**도 프리셋이 정합니다: 확정 "약속 확정이에요! 🎉 {date} {time}, {location}에서 뵙기로 해요. … 설레는 마음으로 기다릴게요!", 첫 거절 대안 제시 "아, 그날은 어려우시군요 😊 그럼 12월 25일 (금)이나 12월 27일 (일) 중에 편하신 날 어때요? 장소도 편하신 곳으로 바꿔 드릴게요 (스타벅스 말고 다른 곳도 괜찮아요). 제가 좋은 자리로 준비해 둘게요, 어떤 날이 좋으세요? 😉", 물러서기 "아, 알겠습니다! 그럼 여기서는 제가 더 조르지 않을게요 😊 편하실 때 말씀 주시면 제가 맞춰서 다시 잡아 드릴게요."
- **적극 세일즈 모드(기본)**: 첫 망설임·거절에는 대안 날짜·장소를 제시하며 밀당·클로징(`appointment_declined_followup`), 명시적 수신거부·강한 욕설에는 즉시 매너 있게 물러남 · 과한 성적 표현·성적 암시 금지 · 개인정보 요구 금지.
- `friendly` 프리셋도 있습니다(😊 친근한 일상 응대 — 정중·간결한 일반 상담 말투, 장식 없음 — 첫 거절에 바로 물러남).
- `sales` 는 `charming` 과 같은 동작의 영업자용 이름이고, `clinic` · `shop` · `flirt` 는 위 표의 컨셉 프리셋입니다.
- `my_style` 프리셋 + **내 말투 복제(Style Clone)** — `learn_style_profile(samples=…)` 로 평소 카톡·문자·DM 문장 10~30줄에서 말투 지문(`style_profile`)과 Few-shot 예시 5~10개를 뽑아 `personas` 테이블(`style_profile_json`·`few_shot_json`)에 저장합니다.
  - 추출: 평균 문장 길이 · 종결어미(`~요`/`~죠`/`~용`/`~음`/`~함`/반말) · 격식(존댓말/반말/혼합) · 웃음(`ㅋㅋ`/`ㅎㅎ`/`ㅠㅠ` …) 빈도 · 이모지 · 추임새·자주 쓰는 어휘 · 문장부호/줄바꿈 습관.
  - 반영: LLM 시스템 프롬프트에 `[말투 지문 — 내 말투 복제(Style Clone)]` + `[실제 대화 예시 — Few-shot]` 자동 주입. **LLM 키가 없는 템플릿 폴백에서도** 종결어미(`~용` 등)·`ㅋㅋ`·이모지·추임새가 답장에 반영됩니다(`style_applied`).
  - `tone_preset="my_style"`(기본) 또는 `tone_preset="charming"` 등 다른 톤 위에 지문 오버레이. 결과의 `has_style_profile`·`style_clone`·`style_applied` 로 확인.
  - `configure_persona(clear_style_profile=True)` 로 지문 삭제.

```
configure_persona(tone_preset="charming")                 # 기본값 복원
configure_persona(tone_preset="friendly")                 # 정중한 상담 말투로 전환
configure_persona(persona_id="line", tone_preset="charming", delay_min_s=2, delay_max_s=5)  # LINE 전용
simulate_reply(platform="line", text="운영시간이 언제인가요?")   # 톤·지연 미리보기(DB 무변경)
```

---

## 4-2. 대화 호흡(pacing) · 단계(stage) · 상대 정보 메모(contact_memory)

> "상대방에 대해서 천천히 알아가서 뜸을 들이다가 해야 하는데" — 첫 인사에 바로 약속을 꺼내지 않고, 상대 정보를 모은 뒤에만 제안합니다.

**대화 단계** (`guard.detect_conversation_stage` — 응답의 `conversation_stage` 에 표시):
| 단계 | 조건 | 동작 |
|---|---|---|
| `rapport` | 첫 인사만 있는 메시지(`안녕하세요`, `ㅎㅇ`, `하이요` …) | 절대 약속·예약을 꺼내지 않고 인사를 받아 주며 관심사·방문 목적·근황을 가볍게 질문 |
| `explore` | 제안 최소 턴 전이거나 최근 속도 경계 뒤 | 공감 + 상황·취향·관심사·니즈·선호 시간대를 한 가지 더 질문(약속 날짜·시간 제안 금지) |
| `ready` | 최소 턴 이상 | 상대가 관심을 보이거나 일정을 물으면 부드럽게 제안(`stage_replies.offer` — 약속 목표가 있으면 그 일시·장소를 채워 제안) |
| `step_back` | `급하네요·벌써요·부담스럽·천천히·아직…` | 밀지 않고 유쾌하게 한 발 물러서서 여유 있게 대화 계속. 경계 발화 뒤 2턴은 더 뜸을 들임(제안 시점 +3) |

**컨셉별 기본 호흡 — `configure_persona(pacing="fast"|"normal"|"slow")` 로 직접 바꿀 수 있음**:
| 호흡 | 최소 고객 발화 | 기본 컨셉 |
|---|---|---|
| `fast` (빠르게) | 1턴 | `clinic` · `shop` (인사만 있으면 여전히 `rapport`, 구체 예약 문의는 첫 발화부터 안내) |
| `normal` (보통) | 3턴 | `charming` · `sales` · `friendly` · `my_style` (3~4턴) |
| `slow` (천천히 뜸들이기) | 5턴 | `flirt` (4~5턴 이상) |

LLM 사용 시 시스템 프롬프트에 `[대화 단계 — …]` 지침과 `[상대 정보 메모 — contact_memory]` 가 함께 주입됩니다. LLM 키가 없어도 프리셋의 `stage_replies`(offer/rapport/explore/step_back)로 같은 호흡을 유지합니다.

**상대 정보 메모(contact_memory)** — 무거운 외부 CRM 없이 대화 중 자동 추출·축적(`memory.py`):
- 추출 카테고리: `job`(직업) · `preferred_time`(선호 시간대: `주말 오후`, `평일 저녁` …) · `location`(지역) · `interest`(관심사: `커피 좋아해요` → `커피`) · `taste`(취향) · `pet`(반려동물) · `budget`(예산) · `concern`(니즈·고민) · `note`(호칭)
- 저장: `contact_memory` 테이블(대화별 · 같은 값은 중복 저장 없이 `mentions` 만 증가). `process_incoming_event` 가 자동 축적하고 결과의 `contact_memory.new`·`count`·`summary` 로 바로 보입니다.
- 활용: ① LLM 시스템 프롬프트에 주입(한 번에 나열하지 않고 한 가지씩 자연스럽게) ② `list_contact_memory` · `get_conversation_history` · `list_conversations`(`memory_tags`) · `simulate_reply`(`contact_memory`) ③ `summarize_conversation_report` 보고서 `## 2. 상대 정보 메모 (contact_memory)` 섹션.
- 정리: `delete_contact_memory(memory_id)`.

---

## 5. 자연스러운 랜덤 응답 지연 (Jitter + Typing Delay) — `delay.py`

> "답변을 하는 속도가 약간 제각각이어야 해"

```
delay = clamp( jitter + typing_add , min , max )
jitter     ~ U[min, max - typing_add]          (typing_add 가 window 의 절반을 넘지 않게 제한)
typing_add = min( len(답변) / TALKBRIDGE_TYPING_CPS , (max - min) * 0.5 )
```

| 환경변수 | 기본값 | 설명 |
|---|---|---|
| `TALKBRIDGE_X_DELAY_MIN_S` / `TALKBRIDGE_X_DELAY_MAX_S` | `5.0` / `25.0` | X 답글·DM 지연 범위(초) |
| `TALKBRIDGE_LINE_DELAY_MIN_S` / `TALKBRIDGE_LINE_DELAY_MAX_S` | `1.5` / `8.0` | LINE 지연 범위(초) — replyToken 안전 마진 안쪽 기본값 |
| `TALKBRIDGE_TYPING_CPS` | `12.0` | 답변 글자 수 기반 가산(초당 글자 수) |
| `TALKBRIDGE_LINE_REPLY_TOKEN_SAFE_MAX_S` | `20.0` | LINE replyToken 안전 상한. **계산 지연이 이 값을 넘으면 reply 대신 push 폴백**(`use_push_fallback: true`, `/v2/bot/message/push`) |
| `TALKBRIDGE_TEST_NO_SLEEP` | `0` | `1` 이면 실제 `sleep` 생략(계산값 `scheduled_delay_s` 는 그대로 기록) — 단위 테스트가 20초씩 기다리지 않도록 |

- **페르소나 속도 프로파일**: `configure_persona(delay_min_s=…, delay_max_s=…, typing_cps=…)` 로 플랫폼 기본값을 덮어씁니다(채널별 `persona_id="line"`/`"x"` 가능, `reset_speed_profile=True` 로 기본값 복귀).
- **어디에 반영되나**:
  - `simulate_reply` · `process_incoming_event` · `send_reply` · `finalize_appointment` 결과에 `delay_s`(= `scheduled_delay_s`) · `delay`(jitter_s·typing_add_s·raw_delay_s·clamped·use_push_fallback·channel_hint·reason·reply_speed) · `reply_speed`(min_s·max_s·typing_cps·source·persona_id·line_reply_token_safe_max_s·reply_path_max_s·push_fallback_above_s)가 포함됩니다.
  - `configure_persona` 결과에 `reply_speed` · `sample_delay_s` · `delay_preview` 가 포함됩니다.
  - `get_status` · `get_talkbridge_status` · `/healthz` · `--check` 에 `reply_speed`가 표시됩니다.
- **지연 적용 경로**:
  - 실발송이 게이트를 통과할 때만 `time.sleep(delay)` 후 어댑터 호출(`delay_applied: true`). 드라이런에서는 계산값만 기록합니다.
  - `/webhooks/line` · `/webhooks/x` 는 **즉시 200 OK** 를 반환하고 **Starlette BackgroundTask(스레드풀)** 에서 랜덤 지연 후 `replyMessage`/답글/DM 을 발송합니다(LINE 플랫폼 타임아웃 회피, 이벤트 루프 비차단).
  - `worker` 는 이벤트별로 같은 지연 경로를 탑니다. `send_reply` 는 `apply_delay=True` 일 때만 실제로 기다립니다(기본은 즉시 발송 + 지연은 결과에 기록). `delay_override=0` 등으로 지연을 고정할 수 있습니다.

---

## 6. 약속 잡기 → 캘린더(.ics / Google Calendar) → 대화 요약 보고서

### 6-1. 약속 흐름 (E2E)

```
set_appointment_goal(platform="line", user_id="U123", title="매장 방문 상담",
                     date="2026-12-23", time_start="14:00", time_end="15:30",
                     location="강남점 2층 상담실", memo="Pro 플랜 도입 상담")
        │  appointments(status=proposed) — 수락 대기
        ▼
상대 메시지: "네 좋아요! 그때 14시에 뵐게요"  (process_incoming_event / 웹훅 / 워커)
        │  guard.detect_appointment_acceptance → accepted
        ▼
finalize (자동)  =  finalize_appointment 도구로 직접 호출해도 동일
  1) appointments.status = confirmed, confirmed_at 기록 (Asia/Seoul 타임존 ISO 시각)
  2) .ics 파일 생성 → data/calendar/talkbridge_{appointment_id}.ics  (RFC 5545)
  3) Google Calendar 등록 → POST {API_BASE}/calendar/v3/calendars/{calendar_id}/events  (자격증명 + 실발송 게이트 시)
     └ 미설정/드라이런이면 .ics + 구조화된 캘린더 이벤트 JSON(event_payload) 반환
  4) 확정 안내 답장 (톤 프리셋 문구, 랜덤 지연, 실발송 게이트 준수)
        ▼
summarize_conversation_report(conversation_id) → reports/{conversation_id}_{YYYY-MM-DD}.md
export_calendar_ics() · list_appointments() 로 캘린더 내보내기/조회
```

- 첫 거절/망설임("그날은 어려워요") → charming 은 `appointment_declined_followup`(대안 날짜·장소를 제시하며 다시 클로징, 목표 `proposed` 유지). 두 번째 거절 또는 명시적 수신거부("연락하지 마세요") → `appointment_declined`(매너 있게 물러남). 강한 욕설·환불·분쟁 등 트리거가 함께면 밀당 없이 에스컬레이션.
- `simulate_reply` 결과의 `would_decline_followup`·`acceptance.soft_decline`·`acceptance.opt_out` 으로 거절 응답을 미리 확인할 수 있습니다.
- 목표가 없어도 `finalize_appointment(conversation_id=…, date=…, start_time=…)` 로 즉시 생성·확정 가능.
- `appointments` 테이블: `appointment_id · conversation_id · platform · user_id · user_name · title · memo · location · start_ts · end_ts · timezone · status · source · calendar_event_id · calendar_provider · calendar_link · ics_path · report_path · confirmed_at · meta_json`.

### 6-2. iCalendar (`.ics`) — `calendar.py`

- `BEGIN:VCALENDAR` / `VERSION:2.0` / `PRODID:-//talkbridge-mcp//TalkBridge Appointment//KO` / `METHOD:PUBLISH`
- `VEVENT`: `UID:{appointment_id}@talkbridge-mcp`, `DTSTAMP`(UTC), `DTSTART;TZID=Asia/Seoul:YYYYMMDDTHHMMSS` + `VTIMEZONE`(Asia/Seoul KST +0900), `DTEND`, `SUMMARY`, `LOCATION`, `DESCRIPTION`(메모·상대·대화 ID·약속 ID), `STATUS:CONFIRMED`, `TRANSP:OPAQUE`, 30분 전 `VALARM`
- RFC 5545 TEXT 이스케이프(`\,` `\;` `\n`), 75옥텟 줄바꿈(folding, 멀티바이트 안전), CRLF
- Asia/Seoul 외 타임존은 UTC(`…Z`) 표기
- `export_calendar_ics(appointment_id | conversation_id | 없음)` → 경로·크기·내용 반환

### 6-3. Google Calendar 어댑터

- 자격증명(우선순위): `TALKBRIDGE_GOOGLE_CALENDAR_ACCESS_TOKEN` → `TALKBRIDGE_GOOGLE_CALENDAR_CREDENTIALS`(JSON 문자열/파일 경로의 `access_token`) → `REFRESH_TOKEN` + `CLIENT_ID` + `CLIENT_SECRET`(토큰 엔드포인트로 자동 갱신·캐시). `GOOGLE_CALENDAR_*` 접두사 없는 이름도 폴백으로 읽습니다.
- `POST {TALKBRIDGE_GOOGLE_CALENDAR_API_BASE}/calendar/v3/calendars/{TALKBRIDGE_GOOGLE_CALENDAR_ID|primary}/events` (`Authorization: Bearer …`)
- 요청 본문: `summary` · `location` · `description`(메모·상대·대화 ID·약속 ID) · `start/end {dateTime, timeZone}` · `reminders.overrides [{popup, 30}]` · `status: confirmed`
- 응답의 `id`·`htmlLink`·`status` 를 `appointments.calendar_event_id`·`calendar_link`·`calendar_provider="google"` 에 저장하고 보고서에 싣습니다.
- 미설정 → `provider: "ics_only"` + `event_payload`(구조화된 캘린더 이벤트 JSON). 드라이런(`TALKBRIDGE_ENABLE_LIVE=0`)·킬 스위치·오프라인이면 Google 호출 없이 같은 `event_payload` 와 차단 사유를 돌려줍니다.

### 6-4. 대화 요약 보고서 — `reports/{conversation_id}_{YYYY-MM-DD}.md`

`summarize_conversation_report(conversation_id)` 가 만드는 Markdown:

1. 헤더 메타(대화 ID·상대·플랫폼·기간·메시지 수·약속 상태·열린 에스컬레이션·생성 시각·톤 프리셋)
2. **한 줄 요약** — LLM 키가 있으면 LLM 요약(실패 시 규칙 기반 폴백), 없으면 규칙 기반 요약
3. **확정된 약속** — 일시·장소·메모·상대·캘린더(Google event_id/링크 · `.ics` 경로) · 약속 ID · 확정 시각 + 수락 대기 중인 목표
4. **핵심 합의 사항** — FAQ 안내(규칙 이름 + 답변) · 약속 확정/목표
5. **주의 · 후속 사항** — 열린 에스컬레이션(트리거·사유) · 미확정 목표 · 개인정보 마스킹 안내 · 캘린더 미등록 경고
6. **대화 이력 요약** — 마스킹된 메시지 시간순(FAQ 태그·드라이런 표시)

파일 경로와 `summary`(overview·appointments_confirmed/pending·agreements·follow_ups·open_escalations·message_count)·`markdown` 을 반환하고, 확정 약속 행의 `report_path` 도 갱신합니다. 파일명은 경로 구분자만 치환합니다(`line:U123_2026-12-19.md`).

---

## 7. 빠른 시작

```bash
cd talkbridge-mcp
cp .env.example .env          # 비워 두어도 샘플 데이터로 동작 (실발송은 ENABLE_LIVE=1)

# 0) 설치(선택) — 엔트리포인트 talkbridge-mcp / talkbridge-worker
pip install -e ".[dev]"

# 1) 스모크 체크 · 도구 목록
talkbridge-mcp --check
python -m talkbridge_mcp.server --list-tools

# 2) MCP stdio 서버 (Claude Desktop/Code 설정에 등록)
python -m talkbridge_mcp.server        # 또는 talkbridge-mcp

# 3) 주기 워커 1회 실행 (X 멘션/DM 폴링 → 자동응답 → 비용/에스컬레이션 요약)
python -m talkbridge_mcp.worker --once            # 자격증명 없으면 샘플 이벤트(is_sample)로 실행
python -m talkbridge_mcp.worker --once --sample
python -m talkbridge_mcp.worker                   # TALKBRIDGE_WATCH_INTERVAL_SEC(300) 주기 루프

# 4) 원격 HTTP MCP (streamable-http) + 웹훅
TALKBRIDGE_AUTH_TOKEN=... python -m talkbridge_mcp.server --transport streamable-http --host 0.0.0.0 --port 8000
#   GET  /healthz          (인증 예외)
#   POST /mcp              (Authorization: Bearer <TALKBRIDGE_AUTH_TOKEN>)
#   POST /webhooks/line    (X-Line-Signature — 웹훅은 Bearer 예외)
#   GET|POST /webhooks/x   (CRC 챌린지 / x-twitter-webhooks-signature)
#   POST /webhook/kakao    (카카오 i 오픈빌더 스킬 서버 — 별칭 /webhooks/kakao, 선택 X-TalkBridge-Secret 헤더)
```

### LINE 웹훅 설정
1. LINE Developers 콘솔 → Messaging API → Channel access token 발급, Channel secret 확인 → `.env` 의 `TALKBRIDGE_LINE_CHANNEL_ACCESS_TOKEN` · `TALKBRIDGE_LINE_CHANNEL_SECRET`.
2. Webhook URL `https://<도메인>/webhooks/line` 등록 · Use webhook ON.
3. 서버가 요청 본문 원문으로 `X-Line-Signature`(HMAC-SHA256, base64)를 검증 → 즉시 200 OK → 백그라운드 태스크에서 랜덤 지연 후 `replyMessage`(`/v2/bot/message/reply`, replyToken 무료) 발송. replyToken 이 없거나 지연이 `TALKBRIDGE_LINE_REPLY_TOKEN_SAFE_MAX_S` 를 넘으면 `push`(`/v2/bot/message/push`)로 폴백.

### X 웹훅 · 폴링 설정
1. X 개발자 콘솔에서 OAuth 2.0 Bearer(읽기) + OAuth 1.0a 4종(쓰기) 발급 → `.env`.
2. 웹훅(Account Activity): URL `https://<도메인>/webhooks/x` — GET `?crc_token=` 에 `{"response_token":"sha256=..."}`, POST 는 `x-twitter-webhooks-signature` 검증 후 백그라운드 처리.
3. 웹훅 없이도 `worker` 가 `/2/users/:id/mentions` 와 `/2/dm_events` 를 폴링합니다(`TALKBRIDGE_X_BOT_USER_ID` 필요).

### 카카오톡 비즈니스 연결 (오픈빌더 스킬 + 상담톡/알림톡)

> ⚠️ **일반 개인 카카오톡 계정은 연결할 수 없습니다** — 카카오 공개 API 가 없고 약관상 봇·자동화가 금지되어 있어요. **사업자(카카오 비즈니스) 카카오톡 채널**이 필요합니다.

1. **채널·봇 준비**: 카카오 비즈니스 센터에서 카카오톡 채널을 만들고, 카카오 i 오픈빌더에서 봇을 생성한 뒤 채널에 연결합니다.
2. **스킬 서버 등록**: 오픈빌더 스킬 URL 에 `https://<도메인>/webhook/kakao` 를 등록하고, 블록의 대화(발화)에 스킬을 연결합니다. `.env` 에 `TALKBRIDGE_KAKAO_BOT_ID`(또는 `CHANNEL_ID`) · `TALKBRIDGE_ENABLE_LIVE=1` 을 설정하면 스킬 요청에 동기로 오픈빌더 스킬 응답(v2.0: `simpleText` + `quickReplies`)을 돌려줍니다 — **이 응답 본문이 곧 사용자에게 보이는 답장**입니다(5초 이내, 딜러사 키 없이 동작).
3. **아웃바운드(선택) — 상담톡·알림톡**: 딜러사(Solapi / NHN Cloud / Bizmsg / 범용 REST)와 계약해 발신 프로필 키·템플릿 코드를 받은 뒤 `TALKBRIDGE_KAKAO_PROVIDER` · `API_KEY` · `API_SECRET` · `SENDER_KEY` · `SENDER_PHONE` · `TEMPLATE_CODE` 를 설정합니다. 범용 REST 는 `TALKBRIDGE_KAKAO_BASE_URL` 에 엔드포인트를 넣습니다.
4. **동작**: 수신 스킬 요청은 `platform="kakao_biz"`·`reply_via="skill"` 이벤트로 정규화되어 LINE·X 와 같은 파이프라인(FAQ·LLM·약속·에스컬레이션·가드)을 탑니다. `TALKBRIDGE_ENABLE_LIVE=0`(기본)이면 스킬 응답에 `[DRY-RUN 미리보기]` 문구를 붙여 실제 답장 대신 미리보기만 돌려줍니다. 킬 스위치가 켜지면 503(오픈빌더가 스킬 오류로 처리)을 돌려줍니다.
5. **보안(선택)**: `TALKBRIDGE_KAKAO_WEBHOOK_SECRET` 을 설정하면 요청 헤더 `X-TalkBridge-Secret` 이 일치해야 스킬 요청을 처리합니다.

### Docker

```bash
docker build -t talkbridge-mcp:0.2.0 .
# 또는 두 서비스(MCP 서버 + 워커)를 함께
cp .env.example .env && docker compose up -d --build
```

---

## 8. 환경변수 요약 (전체는 `.env.example`)

| 그룹 | 변수 |
|---|---|
| LINE | `TALKBRIDGE_LINE_CHANNEL_ACCESS_TOKEN` · `LINE_CHANNEL_SECRET` · `LINE_BASE_URL` |
| X | `X_BEARER_TOKEN` · `X_CONSUMER_KEY` · `X_CONSUMER_SECRET` · `X_ACCESS_TOKEN` · `X_ACCESS_TOKEN_SECRET` · `X_BOT_USER_ID` · `X_BOT_USERNAME` · `X_API_BASE` · `X_AUTH_MODE(auto/bearer/oauth1)` |
| 카카오톡 비즈니스 | `KAKAO_BOT_ID` · `KAKAO_CHANNEL_ID` · `KAKAO_PROVIDER(solapi/nhn/bizmsg/generic)` · `KAKAO_API_KEY` · `KAKAO_API_SECRET` · `KAKAO_SENDER_KEY` · `KAKAO_SENDER_PHONE` · `KAKAO_TEMPLATE_CODE` · `KAKAO_BASE_URL` · `KAKAO_WEBHOOK_SECRET` (스킬 서버 `/webhook/kakao`, 개인 카톡 불가·사업자 채널 전용) |
| LLM(선택) | `OPENAI_API_KEY` · `OPENAI_MODEL` · `OPENAI_BASE_URL` · `GEMINI_API_KEY` · `GEMINI_MODEL` · `GEMINI_BASE_URL` · `LLM_PROVIDER(auto/openai/gemini/off)` · `LLM_TIMEOUT` |
| 안전 게이트 | `ENABLE_LIVE=0` · `AUTO_REPLY=1` · `KILL_SWITCH=0` · `STOP_FILE` · `OFFLINE=0` · `X_DAILY_BUDGET_USD=50.00`(0=무제한) · `MAX_CONSECUTIVE_AUTO_REPLIES=0`(0=무제한, 별칭 `MAX_CONSECUTIVE_BOT_REPLIES`) · `MAX_AUTO_REPLIES_PER_USER_PER_DAY=0`(0=무제한) · `COOLDOWN_SEC=0`(0=없음, 별칭 `COOLDOWN_S`) · `UNANSWERED_ESCALATE_AFTER=3` · `ESCALATION_ACK_ENABLED=1` · `ESCALATE_ON_NO_FAQ=1` |
| 랜덤 지연 | `X_DELAY_MIN_S=5.0` · `X_DELAY_MAX_S=25.0` · `LINE_DELAY_MIN_S=1.5` · `LINE_DELAY_MAX_S=8.0` · `KAKAO_DELAY_MIN_S=0.5` · `KAKAO_DELAY_MAX_S=2.5` · `TYPING_CPS=12.0` · `LINE_REPLY_TOKEN_SAFE_MAX_S=20.0` · `TEST_NO_SLEEP=0` |
| 약속·캘린더·보고서 | `GOOGLE_CALENDAR_ACCESS_TOKEN` · `GOOGLE_CALENDAR_REFRESH_TOKEN` · `GOOGLE_CALENDAR_CLIENT_ID` · `GOOGLE_CALENDAR_CLIENT_SECRET` · `GOOGLE_CALENDAR_CREDENTIALS` · `GOOGLE_CALENDAR_ID=primary` · `GOOGLE_CALENDAR_API_BASE` · `GOOGLE_CALENDAR_TOKEN_URI` · `ICS_DIR=./data/calendar` · `REPORTS_DIR=./reports` |
| 저장소·호스팅 | `DB_PATH=./data/talkbridge.db` · `SEED_SAMPLE=1` · `TRANSPORT=stdio` · `HOST` · `PORT` · `AUTH_TOKEN` · `ALLOWED_HOSTS` · `WATCH_INTERVAL_SEC=300` · `HTTP_TIMEOUT=15` |

(모든 변수 앞에 `TALKBRIDGE_` 접두사. `GOOGLE_CALENDAR_*` 는 접두사 없는 이름도 폴백.)

### SQLite 테이블
`conversations` · `messages` · `personas` · `faq_rules` · `escalations` · `cost_ledger` · `appointments` · `runtime_state`

---

## 9. 테스트 · 검증

```bash
python -m pytest           # 129 tests
```

| 파일 | 검증 내용 |
|---|---|
| `tests/test_style_clone.py` | 내 말투 복제(Style Clone) — 샘플 줄 정리 · 말투 지문 추출(평균 문장 길이·종결어미·격식·ㅋㅋ/ㅎㅎ·이모지·추임새·문장부호) · 반말/`~용` 종결어미 · Few-shot 5~10개 · LLM 프롬프트 블록 주입 · 템플릿 폴백 반영(`ㅋㅋ`·이모지·`~용`) · `personas` 테이블 저장 · `simulate_reply` 말투 반영 · 채널 페르소나·오류 검증 |
| `tests/test_delay.py` | 플랫폼별 `[min,max]` 랜덤 지연 범위 · 글자수 가산·클램프 · `TYPING_CPS` · override(0/고정) · LINE replyToken 안전 상한(기본 범위는 항상 reply, 60초 범위에서는 초과분만 push 폴백) · `TEST_NO_SLEEP` 시 sleep 미호출 / 해제 시 sleep 호출 · 페르소나 속도 프로파일 · 경계 반전 보정 |
| `tests/test_line_adapter.py` | `X-Line-Signature` HMAC-SHA256 검증(정상·변조·시크릿 불일치·빈 값) · 웹훅 파싱(텍스트·follow·스티커/그룹) · reply/push 모의 HTTP(URL·Bearer·본문·5000자 절단) · replyToken 우선 + push 폴백 · 자격증명 미설정/오류 |
| `tests/test_kakao_adapter.py` | **카카오톡 비즈니스** — 오픈빌더 스킬 요청 파싱(`userRequest.utterance`·`reply_via:"skill"`·`plusfriendUserKey` 폴백) · 스킬 응답 v2.0(`simpleText`·`quickReplies` 14자 절단·1000자 절단·`data`) · 공유 비밀 헤더 · 딜러사 요청 빌더 4종(Solapi HMAC 헤더·NHN `X-Secret-Key`·Bizmsg Bearer·generic) · 모의 HTTP 발송/오류 · `/webhook/kakao` 드라이런 기본(`[DRY-RUN 미리보기]`)·라이브 스킬 응답·킬 스위치 503·자동응답 OFF·시크릿 401·JSON 오류 400 · 스킬 응답 vs 딜러사 아웃바운드 · 컨셉 프리셋 7종(프롬프트·캘린더 템플릿·시나리오) · `get_channel_status`·`list_concept_presets` · 컨셉별 거절 동작(clinic/shop 물러남 vs sales/flirt 대안 제시) · 추천 캘린더 제목 자동 채움 |
| `tests/test_x_adapter.py` | 크레딧 단가표 · OAuth 1.0a 헤더 구조·결정성·RFC 5849 독립 재계산 일치·쿼리 포함 · Bearer/OAuth1 선택(auto/bearer/oauth1) · 샘플/Account Activity 파싱(자기 메시지 `is_self`) · 멘션/DM 조회·답글/DM 발송 모의 HTTP · CRC·웹훅 서명 |
| `tests/test_guard.py` | PII(이메일·전화·주민번호·카드) 마스킹 & 오탐 없음 · 욕설·금칙어 마스킹 · 환불/결제오류/분쟁/욕설/금칙어/PII 트리거 · 발신 정리 · 약속 수락/거절 감지(가벼운 거절 `soft_decline` vs 명시적 수신거부 `opt_out`) · 킬 스위치(env·STOP·DB) · 쿨다운 |
| `tests/test_persona_faq.py` | 기본 페르소나(`charming`) 시드 · 톤 프리셋 전환(charming/friendly/my_style)·직접 지정 우선·검증 오류 · 적극 세일즈 클로징 지침 · 거절 대안 문구(`decline_followup_text`) · my_style 말투 지문 프롬프트 주입 · 속도 프로파일 적용/채널별 분리/리셋 · FAQ 검증·매칭(키워드·정규식·우선순위·platform·requires_human) · FAQ charming 스타일링 vs friendly · LLM(OpenAI·Gemini 모의 HTTP·오류 폴백) · 확정/거절 문구 |
| `tests/test_engine.py` | 상태·샘플 대화·히스토리 · 적극 세일즈 기본값(연속 상한·일일 상한·쿨다운 0=무제한, X 예산 $50, 별칭 env) · FAQ 드라이런 응답(톤·지연) · 중복/자기/비텍스트/미지원 무시 · follow 인사 · FAQ 미매칭·requires_human 에스컬레이션 · LINE 라이브(reply·push·긴 지연 push 폴백) · X 멘션·DM 라이브 + 비용 원장($0.010/$0.015) · 드라이런 무비용 · 환불/결제오류/PII/분쟁/욕설/금칙어 에스컬레이션·ack·재사용·해결 · 연속 미답변 · 연속 상한·쿨다운·일일 상한(env 로 조였을 때) · 킬 스위치 3종 · 모드 on/off · X 일일 예산 상한·0=무제한 · 첫 거절 대안 제시 → 두 번째 거절 물러서기 · 수신거부·욕설 비밀당 · friendly 즉시 물러서기 · 말투 복제(`learn_style_profile`/`clone_my_style`) → `simulate_reply` 반영·LLM 프롬프트 주입 · `simulate_reply` 순수성·톤·지연·루프 가드 예측 · 운영자 `send_reply`(드라이런/라이브 LINE push·X 답글) · 비용 리포트 집계 · 진단 · 이벤트 입력 형태(LINE 웹훅·X 샘플·JSON·목록) |
| `tests/test_appointments_calendar.py` | 목표 검증·생성·갱신 · **E2E**: 목표 → FAQ 대화 → 수락 감지 → 확정 → `.ics` 내용 검증(DTSTART/DTEND Asia/Seoul·SUMMARY·LOCATION·UID·VALARM·CRLF·folding ≤75옥텟) → Google Calendar 모의 HTTP 등록(Bearer·요청 본문·event_id/htmlLink 저장) → 확정 답장(charming·replyToken) → `export_calendar_ics`·`list_appointments` → `summarize_conversation_report` Markdown 내용·경로 검증 · Google 미설정 `.ics`+이벤트 JSON 대체 · 드라이런 시 Google 미호출 · refresh token 흐름·캐시 · 첫 거절 대안 제시 → 두 번째 거절 후 물러나기 → 시간 변경 직접 확정 · 다른 타임존 UTC 표기·이스케이프 |
| `tests/test_remote_server.py` | `resolve_remote_config`(webhook_paths 에 `kakao_biz: /webhook/kakao`) · HTTP 앱 빌드 · `/healthz` 내용(카카오 비즈니스 설정 상태 포함) · Bearer 인증(401/200, `/healthz` 예외) · SSE · 무토큰 개방 · DB 장애 시 503 · **`/webhooks/line`**(서명 401·시크릿 미설정 503·JSON 오류 400·정상 200 즉시응답 + 백그라운드 6이벤트 처리·replyToken 답장 6건·**백그라운드 랜덤 지연 sleep 기록 후 reply**) · **`/webhooks/x`**(CRC 503/200/400·서명 401·정상 200 + 백그라운드 처리 + 수신 비용 기록) · CLI HTTP 서버 기동 실연결 |
| `tests/test_cli.py` | `--check`(도구 26·필수 14·추가 12·샘플 체크·지연 기본값·적극 세일즈 기본값·토큰 비노출) · `--list-tools` · 잘못된 transport · **MCP stdio 실연결**(initialize → tools/list 26개 스키마 → 도구 호출 체인: 상태·조회·simulate·configure_persona 톤/속도·FAQ upsert·말투 복제(`learn_style_profile`/`clone_my_style` → simulate 반영)·process_incoming_event·에스컬레이션·resolve·send_reply·모드·킬 스위치·약속 목표/확정/ICS/보고서·비용·진단·오류 후 생존) · **워커 `--once`**(샘플 4이벤트: dry_run 2·escalated 2·지연 4건 [5,25]·에스컬레이션 3·비용 0, 두 번째 실행 중복 무시 4) · 워커 킬 스위치 차단 · 자동응답 off |

---

## 10. 알려진 한계 · 주의점

- **실 API 미검증**: LINE·X·카카오톡 비즈니스(딜러사)·Google Calendar 어댑터는 모의 HTTP 테스트로만 검증했습니다. 실키로 처음 연결할 때는 `TALKBRIDGE_ENABLE_LIVE=0` 드라이런으로 `get_status`·`get_channel_status`·`simulate_reply`·`process_incoming_event` 를 먼저 확인하고, 그 다음 소수 이벤트로 라이브를 켜세요.
- **카카오톡 비즈니스 한계**: 일반 개인 카카오톡 계정은 공식 API 가 없고 약관상 봇·자동화가 금지되어 연결할 수 없습니다. 사업자 카카오톡 채널(카카오 비즈니스) + 카카오 i 오픈빌더 봇이 필요하고, 상담톡·알림톡 아웃바운드는 딜러사 계약·발신 프로필 키·템플릿 승인이 필요합니다. 오픈빌더 스킬은 5초 응답 제한이 있어 스킬 응답은 지연 없이 즉시 돌려주며, 계산용 지연 범위만 0.5~2.5초로 둡니다. 딜러사 API 규격은 콘솔 버전에 따라 다를 수 있어 `TALKBRIDGE_KAKAO_BASE_URL` 로 덮어쓸 수 있게 했고, 실제 호출 스키마는 계약한 딜러사 문서와 대조해야 합니다.
- **X 비용**: 단가는 추정치이며 실제 X 요금제(종량/플랜)에 따라 달라집니다. 비용 상한은 예상 단가로 `cost_ledger` 를 기록해 계산하는 **근사 가드**입니다. `worker` 폴링 비용은 응답으로 받은 항목 수 기준으로 기록합니다(호출 전에는 정확한 비용을 알 수 없어 잔액 > 0 일 때만 폴링).
- **LLM**: 키가 없으면 FAQ + 페르소나 템플릿으로만 동작합니다. LLM 호출 실패는 템플릿 폴백 + `llm_error` 기록으로 흡수하며, LLM 이 만든 문구도 금칙어 마스킹·길이 제한(플랫폼 한도)을 거칩니다. 환불·분쟁 등 트리거는 LLM 호출 전에 걸러집니다.
- **수락 감지**: 키워드/구문 기반(예: "좋아요", "그때 뵐게요", "어려워요", "다른 시간")입니다. 상대가 다른 시간·장소를 제안하는 복잡한 협상은 자동으로 바꾸지 않으며, 운영자가 `finalize_appointment(..., date/start_time/location)` 로 조정해 확정합니다.
- **시간대**: 기본 `Asia/Seoul`(KST +09). `.ics` 는 Asia/Seoul 이면 `TZID=Asia/Seoul` + `VTIMEZONE`, 그 외 타임존은 UTC `Z` 표기입니다.
- **보고서 파일명**: `reports/{conversation_id}_{YYYY-MM-DD}.md` — 대화 ID 의 `:` 는 유지하고 경로 구분자만 `_` 로 치환합니다(Windows 에서는 파일명 제약에 주의).
- **드라이런에서도 연속 자동응답 카운터·에스컬레이션·약속 확정·.ics 는 동작**합니다(실제 발송·Google 등록만 차단). 루프 가드는 기본 무제한(`=0`)이라 그대로는 걸리지 않고, `TALKBRIDGE_MAX_CONSECUTIVE_AUTO_REPLIES=3` 등으로 조이면 4번째부터 `consecutive_limit` 에스컬레이션이 됩니다.
- **내 말투 복제(Style Clone)**: 말투 지문은 키워드·정규식·휴리스틱 기반이라 문장의 의미까지 이해하지는 않습니다. LLM 키가 있으면 지문+Few-shot 이 시스템 프롬프트에 들어가 자연스럽게 재현되고, LLM 이 없으면 템플릿 폴백에 종결어미(`~용` 등)·`ㅋㅋ`·이모지·추임새를 덧입히는 수준까지 반영됩니다(FAQ 사실·숫자는 바꾸지 않음).
- **`--check` 와 샘플 시드**: `--check` 는 기본 설정(`TALKBRIDGE_SEED_SAMPLE=1`)에서 샘플 대화/메시지/에스컬레이션 시드까지 확인합니다. 샘플 시드를 끄면 그 항목은 검사에서 제외됩니다.
- **보안**: 원격 HTTP 모드에서 `TALKBRIDGE_AUTH_TOKEN` 이 비어 있으면 인증 없이 열립니다(로그에 경고). `/webhooks/*` 는 Bearer 예외이지만 LINE 서명(시크릿 미설정 시 503)·X 서명으로 보호됩니다. 킬 스위치·STOP 파일은 파일시스템/DB 접근 권한으로 보호됩니다.
- **공식 제품 아님**: LINE·X·Kakao·Google 의 공식 제품이 아니며, 각 플랫폼 약관·자동화 정책·광고 표시 규정을 준수해 사용해야 합니다.
