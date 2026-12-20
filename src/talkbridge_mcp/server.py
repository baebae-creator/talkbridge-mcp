"""TalkBridge (talkbridge-mcp) MCP 서버 (stdio 기본) — v0.2.0

X(트위터) API v2 + LINE Messaging API(공식계정) + 카카오톡 비즈니스(오픈빌더 스킬 서버 + 상담톡·알림톡 딜러사)를
연결해 24시간 자동 대화를 수행하고, 약속 잡기 → 캘린더 정리(.ics / Google Calendar) → 대화 요약 보고서까지
이어 주는 판매자·영업자·컨설턴트용 MCP 서버입니다.

도구 26개:
  1) 상태·조회·가이드 (8)   get_status · get_channel_status · list_conversations · get_conversation_history · get_cost_report
     list_concept_presets · list_contact_memory · delete_contact_memory
  2) 자동응답·운영 (12)
     send_reply · configure_persona · learn_style_profile · clone_my_style · upsert_faq_rule · list_faq_rules · simulate_reply
     process_incoming_event · list_escalations · resolve_escalation · set_auto_reply_mode · set_kill_switch
  3) 약속·캘린더·보고서 (6)
     set_appointment_goal · finalize_appointment · list_appointments · export_calendar_ics
     summarize_conversation_report · get_talkbridge_status

컨셉 프리셋(configure_persona 의 tone_preset): charming(적극 세일즈 클로징) · sales(같은 동작) · friendly(친근한 일상 응대)
  · clinic(🏥 병원·클리닉 예약) · shop(💇 샵·매장 예약) · flirt(💘 바람둥이/연애·썸) · my_style(내 말투 복제)
대화 호흡(pacing): fast(1~2턴) | normal(3~4턴) | slow(4~5턴 이상 뜸들이기) — 첫 인사에 약속을 꺼내지 않고,
  속도 경계 표현("급하네요·벌써요·부담스러워요·천천히")에는 한 발 물러선다. 상대 정보는 contact_memory 에 자동 축적.

실행:
  python -m talkbridge_mcp.server            # MCP stdio 서버(기본)
  python -m talkbridge_mcp.server --transport streamable-http --host 0.0.0.0 --port 8000
  python -m talkbridge_mcp.server --transport sse --host 0.0.0.0 --port 8000
  python -m talkbridge_mcp.server --check    # 기동·도구 등록·샘플·기본 FAQ/페르소나·지연 설정 스모크(JSON)
  python -m talkbridge_mcp.server --list-tools

원격 HTTP 모드(환경변수: TALKBRIDGE_TRANSPORT · TALKBRIDGE_HOST · TALKBRIDGE_PORT):
  - TALKBRIDGE_AUTH_TOKEN 이 있으면 모든 요청에 Authorization: Bearer <토큰> 이 필요합니다.
    (/healthz · /webhooks/line · /webhooks/x · /webhook/kakao 예외 — 웹훅은 플랫폼 서명·공유 비밀로 검증)
  - GET /healthz · POST /webhooks/line (X-Line-Signature) · GET|POST /webhooks/x (CRC/서명)
  - POST /webhook/kakao (별칭 /webhooks/kakao) — 카카오 i 오픈빌더 스킬 요청 → 스킬 응답(v2.0) 동기 반환
  - TALKBRIDGE_ALLOWED_HOSTS 로 Host 허용 목록(DNS 리바인딩 보호) 설정

API 키가 없어도 내장 샘플 대화/이벤트(is_sample: true)로 100% 동작합니다.
실발송은 TALKBRIDGE_ENABLE_LIVE=1 게이트를 통과해야만 일어납니다.
"대화의 다리를 놓고, 약속까지 이어 주세요." — TalkBridge 는 LINE·X·카카오의 공식 제품이 아닙니다.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import Any, Optional

try:  # mcp 1.x (FastMCP)
    from mcp.server.fastmcp import FastMCP as _Server

    _MCP_MAJOR = 1
except Exception:  # pragma: no cover - mcp 2.x
    from mcp.server.mcpserver import MCPServer as _Server  # type: ignore

    _MCP_MAJOR = 2

from . import __version__, config, db, engine, remote
from .util import parse_json_arg, to_json

_INSTRUCTIONS = (
    "TalkBridge 는 X(트위터)·LINE 공식계정·카카오톡 비즈니스(오픈빌더 스킬 서버 + 상담톡·알림톡)용 24시간 자동 대화 MCP 입니다 — "
    "판매자·영업자·컨설턴트·병원·샵이 잠재고객과의 대화에서 호감을 사고 미팅·예약 약속을 성사시켜 캘린더와 보고서로 정리하도록 돕습니다. "
    "① get_status·get_channel_status 로 연결·실발송 게이트·킬 스위치·자동응답 모드·X 예산·응답 속도와 채널별 상태(LINE / X / kakao_biz)를 확인합니다. "
    "② list_concept_presets 로 실전 컨셉 프리셋(💼 적극 세일즈 클로징 charming·sales, 😊 친근한 일상 응대 friendly, "
    "🏥 병원·클리닉 예약 clinic, 💇 샵·매장 예약 shop, 💘 바람둥이/연애·썸 flirt, 🎨 내 말투 복제 my_style)의 시스템 프롬프트·추천 캘린더 제목/장소 템플릿·시뮬레이터 시나리오·기본 호흡(pacing)을 보고, "
    "configure_persona 로 tone_preset·pacing(fast|normal|slow)·금칙어·템플릿·응답 속도를 정하고, learn_style_profile(또는 clone_my_style) 로 내 말투를 복제하게 하며, "
    "upsert_faq_rule·list_faq_rules 로 FAQ 를 관리합니다. "
    "대화 중 상대가 말한 직업·관심사·취향·선호 시간대·지역·니즈는 contact_memory 에 자동으로 추출·축적되어 대화 단계 지침과 함께 LLM 프롬프트·시뮬레이션·보고서에 활용됩니다(list_contact_memory·delete_contact_memory). "
    "첫 인사(라포)에는 약속을 꺼내지 않고, 상대를 천천히 파악해 뜸을 들인 뒤(기본 normal 3~4턴, clinic·shop fast 1~2턴, flirt slow 4~5턴) 충분히 무르익었을 때만 제안하며, '급하네요·벌써요·부담스러워요·천천히' 같은 표현에는 한 발 물러섭니다. "
    "③ simulate_reply 로 DB 를 바꾸지 않고 응답·에스컬레이션·랜덤 지연을 미리 보고, "
    "process_incoming_event 로 수신 이벤트(LINE 웹훅/X 멘션·DM/카카오 오픈빌더 스킬 요청/정규화 이벤트)를 자동응답 파이프라인에 넣습니다. "
    "④ 환불·분쟁·결제오류·욕설·금칙어·PII·연속 미답변은 자동응답 대신 에스컬레이션 큐로 가며(list_escalations·resolve_escalation), "
    "자기 메시지·중복 무시는 항상 유지되고, 연속 상한·쿨다운·X 일일 비용 상한(TALKBRIDGE_X_DAILY_BUDGET_USD)·킬 스위치(set_kill_switch)는 "
    "기본 무제한/0(적극 세일즈 모드)이며 원할 때 환경변수로 조입니다. "
    "⑤ 답변 속도는 플랫폼별 [min,max] 랜덤 지터 + 글자 수 타이핑 시간을 더해 사람처럼 제각각으로 나갑니다(TALKBRIDGE_*_DELAY_*). "
    "⑥ set_appointment_goal 로 원하는 약속(날짜·시간대·장소·제목·메모)을 목표로 걸면, 상대의 수락 메시지를 자동 감지하거나 "
    "finalize_appointment 호출로 확정되어 .ics 파일 생성 · Google Calendar 등록(설정 시) · 확정 안내 답장까지 진행됩니다. "
    "⑦ list_appointments·export_calendar_ics 로 캘린더를 내보내고, summarize_conversation_report 로 "
    "reports/{conversation_id}_{date}.md 요약 보고서를 만듭니다. "
    "⑧ 카카오톡 비즈니스는 카카오 i 오픈빌더 스킬 서버(POST /webhook/kakao, 스킬 응답 v2.0)와 "
    "상담톡·알림톡 딜러사 아웃바운드(Solapi / NHN Cloud / Bizmsg / 범용 REST)를 지원합니다 — 일반 개인 카카오톡은 연결할 수 없고 사업자 카카오톡 채널 전용입니다. "
    "API 키가 없어도 내장 샘플 대화·이벤트(is_sample: true)로 전부 동작하며, 실제 발송은 TALKBRIDGE_ENABLE_LIVE=1 이후에만 일어납니다. "
    "TalkBridge 는 LINE·X·카카오의 공식 제품이 아닙니다."
)

try:  # mcp 2.x MCPServer 는 version 인자를 받는다
    mcp = _Server("talkbridge", instructions=_INSTRUCTIONS, version=__version__)
    _MCP_MAJOR = 2
except TypeError:  # mcp 1.x FastMCP
    mcp = _Server("talkbridge", instructions=_INSTRUCTIONS)
    try:
        mcp.version = __version__
    except Exception:  # pragma: no cover
        pass


def _json(data: Any) -> str:
    return to_json(data)


def _run(fn, *args: Any, **kwargs: Any) -> str:
    try:
        return _json(fn(*args, **kwargs))
    except Exception as exc:  # noqa: BLE001
        return _json({"ok": False, "error": type(exc).__name__, "message": str(exc)[:800]})


def _db_call(fn, *args: Any, **kwargs: Any) -> Any:
    settings = config.get_settings()
    with db.session(settings.db_path, settings) as conn:
        return fn(conn, settings, *args, **kwargs)


# ===========================================================================
# HTTP 라우트 — /healthz · /webhooks/line · /webhooks/x
# ===========================================================================
@mcp.custom_route(remote.HEALTHZ_PATH, methods=["GET"])
async def healthz(request):  # noqa: ANN001, ANN201 - Starlette Request → Response
    """원격 모드 헬스체크 — 서버·DB·플랫폼 설정·킬 스위치·자동응답 모드·X 예산·응답 속도 JSON(인증 제외)."""
    from starlette.responses import JSONResponse

    payload = remote.health_payload()
    return JSONResponse(payload, status_code=200 if payload.get("ok") else 503)


@mcp.custom_route(remote.LINE_WEBHOOK_PATH, methods=["POST"])
async def line_webhook(request):  # noqa: ANN001, ANN201
    """LINE 웹훅 — X-Line-Signature 검증 후 즉시 200 OK, 랜덤 지연 후 replyMessage 는 백그라운드 태스크에서."""
    from starlette.background import BackgroundTask
    from starlette.responses import JSONResponse

    body = await request.body()
    signature = request.headers.get("x-line-signature", "")
    status, payload, events = remote.prepare_line_webhook(body, signature)
    bg = BackgroundTask(remote.process_events_bg, events) if events else None
    return JSONResponse(payload, status_code=status, background=bg)


@mcp.custom_route(remote.X_WEBHOOK_PATH, methods=["GET", "POST"])
async def x_webhook(request):  # noqa: ANN001, ANN201
    """X 웹훅 — GET 은 CRC 챌린지, POST 는 x-twitter-webhooks-signature 검증 후 백그라운드 처리."""
    from starlette.background import BackgroundTask
    from starlette.responses import JSONResponse

    if request.method == "GET":
        status, payload = remote.x_crc_response(request.query_params.get("crc_token", ""))
        return JSONResponse(payload, status_code=status)
    body = await request.body()
    signature = request.headers.get("x-twitter-webhooks-signature", "")
    status, payload, events = remote.prepare_x_webhook(body, signature)
    bg = BackgroundTask(remote.process_events_bg, events) if events else None
    return JSONResponse(payload, status_code=status, background=bg)


async def _handle_kakao_skill_request(request):  # noqa: ANN001, ANN201
    """카카오 i 오픈빌더 스킬 요청 → 동기 스킬 응답(v2.0). Starlette threadpool 에서 엔진 실행(이벤트 루프 비차단)."""
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import JSONResponse

    body = await request.body()
    secret_header = request.headers.get("x-talkbridge-secret", "")
    try:
        status, payload = await run_in_threadpool(remote.handle_kakao_skill, body, secret_header, None, 0.0)
    except Exception as exc:  # noqa: BLE001 - 오픈빌더에는 항상 JSON 응답
        status, payload = 500, {"ok": False, "error": type(exc).__name__, "message": str(exc)[:300]}
    return JSONResponse(payload, status_code=status)


@mcp.custom_route(remote.KAKAO_WEBHOOK_PATH, methods=["POST"])
async def kakao_webhook(request):  # noqa: ANN001, ANN201
    """카카오톡 비즈니스 — 카카오 i 오픈빌더 스킬 서버. 스킬 요청(userRequest)을 받아 오픈빌더 스킬 응답(v2.0)을 돌려준다."""
    return await _handle_kakao_skill_request(request)


@mcp.custom_route(remote.KAKAO_WEBHOOK_ALIAS_PATH, methods=["POST"])
async def kakao_webhook_alias(request):  # noqa: ANN001, ANN201
    """`/webhook/kakao` 별칭 라우트(다른 웹훅 경로 `/webhooks/*` 와 같은 모양)."""
    return await _handle_kakao_skill_request(request)


# ===========================================================================
# 1) 상태·조회 (4 + 가이드 2)
# ===========================================================================
@mcp.tool()
def get_status() -> str:
    """연결 상태·실발송 게이트(드라이런/라이브)·킬 스위치·자동응답 모드·X 예산·응답 속도·카운트."""
    return _run(_db_call, engine.get_status)


@mcp.tool()
def get_channel_status() -> str:
    """채널별 연결 상태 — LINE · X · 카카오톡 비즈니스(오픈빌더 스킬 서버 + 상담톡/알림톡 딜러사) + 컨셉 프리셋 요약.

    비밀 값은 노출하지 않고 설정 여부·누락 항목·웹훅 경로(/webhooks/line · /webhooks/x · /webhook/kakao)·
    실발송 가능 여부(live_ready)와 차단 사유를 돌려줍니다. 카카오톡 비즈니스 항목에는 딜러사(Solapi/NHN/Bizmsg/generic),
    스킬 설정·아웃바운드 설정 여부, "일반 개인 카톡 불가" 안내가 포함됩니다.
    """
    return _run(_db_call, engine.get_channel_status)


@mcp.tool()
def list_concept_presets() -> str:
    """실전 컨셉 프리셋 전체 — 각 프리셋의 시스템 프롬프트·추천 캘린더 일정 제목/장소 템플릿·시뮬레이터 시나리오 예시·기본 호흡(pacing)·단계별(rapport/explore/step_back) 데모 템플릿.

    프리셋 ID: charming(적극 세일즈 클로징) · sales(같은 동작) · friendly(친근한 일상 응대) ·
    clinic(🏥 병원·클리닉 예약) · shop(💇 샵·매장 예약) · flirt(💘 바람둥이/연애·썸) · my_style(내 말투 복제).
    configure_persona(tone_preset=...) 로 전환하고, set_appointment_goal 의 제목을 비워 두면 컨셉별 추천 제목이 채워집니다.
    """
    return _run(engine.list_concept_presets)


@mcp.tool()
def list_contact_memory(conversation_id: Optional[str] = None, category: Optional[str] = None, limit: int = 200) -> str:
    """상대 정보 메모(contact_memory) — 대화 중 자동 추출된 직업·관심사·취향·선호 시간대·지역·니즈 목록.

    대화가 오갈수록 상대 정보가 자동으로 태그·메모로 쌓이고, LLM 시스템 프롬프트(대화 단계 지침과 함께)와
    시뮬레이션·요약 보고서에 활용됩니다. 무거운 외부 CRM 없이 규칙 기반으로 동작합니다.

    Args:
        conversation_id: 특정 대화의 메모만 볼 때(선택).
        category: job | interest | taste | preferred_time | location | concern | pet | budget | note | all(기본).
        limit: 최대 개수(기본 200, 최대 500).
    """
    return _run(_db_call, engine.list_contact_memory, conversation_id=conversation_id, category=category, limit=limit)


@mcp.tool()
def delete_contact_memory(memory_id: int) -> str:
    """상대 정보 메모 1건 삭제 — 잘못 추출된 메모를 정리할 때.

    Args:
        memory_id: list_contact_memory 의 memory_id.
    """
    return _run(_db_call, engine.delete_contact_memory, memory_id=memory_id)


@mcp.tool()
def list_conversations(platform: str = "all", status: str = "all", limit: int = 50, include_sample: bool = True) -> str:
    """대화 목록 — 플랫폼/상태 필터, 마지막 메시지·메시지 수·열린 에스컬레이션·약속 수·상대 정보 메모(memory_tags·memory_summary) 포함.

    Args:
        platform: all(기본) | line | x | kakao_biz.
        status: all(기본) | open | escalated | closed.
        limit: 최대 개수(기본 50, 최대 200).
        include_sample: 내장 샘플 대화(is_sample) 포함 여부.
    """
    return _run(_db_call, engine.list_conversations, platform=platform, status=status, limit=limit, include_sample=include_sample)


@mcp.tool()
def get_conversation_history(
    conversation_id: Optional[str] = None,
    platform: Optional[str] = None,
    user_id: Optional[str] = None,
    limit: int = 100,
) -> str:
    """대화 1건의 전체 메시지(마스킹된 본문) + 에스컬레이션 + 약속 이력.

    Args:
        conversation_id: 예: "line:Uline_sample_001" · "x:dm:x_sample_101". 비우면 platform+user_id 로 최신 대화를 찾습니다.
        platform: line | x | kakao_biz (conversation_id 없을 때).
        user_id: 상대방 플랫폼 사용자 ID (conversation_id 없을 때).
        limit: 최근 메시지 최대 개수(기본 100).
    """
    return _run(_db_call, engine.get_conversation_history, conversation_id=conversation_id, platform=platform, user_id=user_id, limit=limit)


@mcp.tool()
def get_cost_report(days: int = 7, platform: str = "all", detailed: bool = False) -> str:
    """X API 비용 추정 리포트 — 오늘/일별/작업별(DM 수신 $0.010·DM 발신 $0.015·멘션 답글 $0.010 등)·일일 예산 사용률.

    Args:
        days: 최근 일수(기본 7, 최대 90).
        platform: all(기본) | x | line.
        detailed: True 면 원장 항목(entries) 포함.
    """
    return _run(_db_call, engine.get_cost_report, days=days, platform=platform, detailed=detailed)


# ===========================================================================
# 2) 자동응답·운영 (10)
# ===========================================================================
@mcp.tool()
def send_reply(
    conversation_id: str,
    text: str,
    apply_delay: bool = False,
    delay_override: Optional[float] = None,
) -> str:
    """사람(운영자) 답장 — LINE 은 push, X 는 마지막 멘션 답글/DM. 실발송 게이트를 따르며 연속 자동응답 카운터를 초기화합니다.

    결과에 계산된 응답 속도·지연(delay_s·scheduled_delay_s·delay·reply_speed)이 포함됩니다.
    TALKBRIDGE_ENABLE_LIVE=0 이면 실제 발송 없이 드라이런으로 기록됩니다.

    Args:
        conversation_id: 대상 대화 ID.
        text: 보낼 문구.
        apply_delay: True 면 실발송 시 계산된 랜덤 지연만큼 기다린 뒤 보냅니다(기본 False — 즉시 발송, 지연은 결과에만 기록).
        delay_override: 지연을 고정할 초(테스트용).
    """
    return _run(_db_call, engine.send_reply, conversation_id=conversation_id, text=text, apply_delay=apply_delay, delay_override=delay_override)


@mcp.tool()
def configure_persona(
    persona_id: str = "default",
    name: Optional[str] = None,
    tone: Optional[str] = None,
    tone_preset: Optional[str] = None,
    system_prompt: Optional[str] = None,
    banned_words: Optional[Any] = None,
    fallback_reply: Optional[str] = None,
    greeting: Optional[str] = None,
    escalation_ack: Optional[str] = None,
    delay_min_s: Optional[float] = None,
    delay_max_s: Optional[float] = None,
    typing_cps: Optional[float] = None,
    pacing: Optional[str] = None,
    reset_speed_profile: bool = False,
    clear_style_profile: bool = False,
) -> str:
    """페르소나 설정 — 톤 프리셋(컨셉 7종)·약속 제안 호흡(pacing)·이름·지침·금칙어·템플릿·응답 속도.

    persona_id='default' 는 기본, 'line' / 'x' 는 채널 전용 페르소나(지정 없는 항목은 default 복사).
    tone_preset 을 바꾸면 greeting·fallback_reply·escalation_ack·tone 이 프리셋 기본값으로 채워집니다.
    delay_min_s·delay_max_s·typing_cps 로 응답 속도 프로파일을 바꿀 수 있고, 결과의 reply_speed·sample_delay_s·
    delay_preview 에 계산된 지연이 반영됩니다.

    Args:
        persona_id: default(기본) | line | x | kakao_biz | 사용자 지정 ID.
        name: 도우미 이름.
        tone: 말투 설명 문장(직접 지정).
        tone_preset: charming(기본, 꼬시는 말투·적극 세일즈 클로징) | sales(charming 과 같은 동작) | friendly(친근한 일상 응대) | clinic(🏥 병원·클리닉 예약) | shop(💇 샵·매장 예약) | flirt(💘 바람둥이/연애·썸) | my_style(내 말투 복제). list_concept_presets 로 각 프리셋의 프롬프트·캘린더 템플릿·시나리오를 확인하세요.
        system_prompt: LLM 시스템 지침(기본 프롬프트).
        banned_words: 금칙어 목록 또는 쉼표 문자열(포함 시 마스킹 + 에스컬레이션).
        fallback_reply: FAQ 미매칭 시 폴백 문구.
        greeting: 팔로우/첫 인사 문구.
        escalation_ack: 에스컬레이션 안내 답장 문구.
        delay_min_s / delay_max_s: 응답 지연 범위(초). None 이면 플랫폼 기본값 사용.
        typing_cps: 답변 글자 수 기반 타이핑 가산 속도(초당 글자 수).
        pacing: 약속 제안 타이밍(호흡) — fast(빠르게·1~2턴) | normal(보통·3~4턴) | slow(천천히 뜸들이기·4~5턴 이상). 비우면 컨셉 기본값(예: clinic·shop=fast, flirt=slow)을 따릅니다.
        reset_speed_profile: True 면 페르소나 속도 오버라이드를 지우고 플랫폼 기본값으로 되돌립니다.
        clear_style_profile: True 면 저장된 내 말투 지문·Few-shot 예시를 지웁니다.
    """
    return _run(
        _db_call,
        engine.configure_persona,
        persona_id=persona_id,
        name=name,
        tone=tone,
        tone_preset=tone_preset,
        system_prompt=system_prompt,
        banned_words=banned_words,
        fallback_reply=fallback_reply,
        greeting=greeting,
        escalation_ack=escalation_ack,
        delay_min_s=delay_min_s,
        delay_max_s=delay_max_s,
        typing_cps=typing_cps,
        pacing=pacing,
        reset_speed_profile=reset_speed_profile,
        clear_style_profile=clear_style_profile,
    )


@mcp.tool()
def learn_style_profile(samples: str = "", persona_id: str = "default", tone_preset: Optional[str] = None) -> str:
    """내 말투 복제(Style Clone) — 평소 카톡·문자·DM 으로 보낸 실제 문장 10~30줄에서 말투 지문과 Few-shot 예시 5~10개를 추출해 저장합니다.

    분석 항목: 평균 문장 길이 · 종결어미(~요/~죠/~음/반말 등) · 격식 · 웃음(ㅋㅋ/ㅎㅎ) 빈도 · 이모지 · 추임새·자주 쓰는 어휘 ·
    줄바꿈/띄어쓰기·문장부호 습관. 결과는 personas 테이블(style_profile_json·few_shot_json)에 저장되고,
    LLM 시스템 프롬프트에 지문 + Few-shot 예시가 자동 주입되며, LLM 키가 없어도 템플릿 폴백에 말투가 반영됩니다.

    Args:
        samples: 실제 문장들 — 줄바꿈으로 구분한 문자열(10~30줄) 또는 JSON 문자열 배열.
        persona_id: 저장할 페르소나 ID(기본 default).
        tone_preset: 비우면 my_style(내 말투로 답장). charming/friendly 를 주면 그 톤 위에 내 말투 지문을 오버레이합니다.
    """
    return _run(_db_call, engine.learn_style_profile, samples=samples, persona_id=persona_id, tone_preset=tone_preset)


@mcp.tool()
def clone_my_style(samples: str = "", persona_id: str = "default", tone_preset: Optional[str] = None) -> str:
    """learn_style_profile 별칭 — 내 실제 문장 샘플로 말투 복제(Style Clone)를 켭니다.

    Args:
        samples: 실제 문장들 — 줄바꿈으로 구분한 문자열(10~30줄) 또는 JSON 문자열 배열.
        persona_id: 저장할 페르소나 ID(기본 default).
        tone_preset: 비우면 my_style. charming/friendly 를 주면 그 톤 위에 오버레이.
    """
    return _run(_db_call, engine.clone_my_style, samples=samples, persona_id=persona_id, tone_preset=tone_preset)


@mcp.tool()
def upsert_faq_rule(rule_json: Any) -> str:
    """FAQ 규칙 생성/수정. 키워드(부분일치) 또는 정규식(pattern)으로 매칭해 고정 답변을 보냅니다.

    규칙 JSON: {faq_id?, name, platform(all|line|x), keywords:[...] 또는 "a,b", pattern?,
    reply, priority?, enabled?, requires_human?}

    Args:
        rule_json: 규칙 JSON 객체 또는 JSON 문자열.
    """
    return _run(_db_call, engine.upsert_faq_rule, rule_json=rule_json)


@mcp.tool()
def list_faq_rules(platform: str = "all", enabled_only: bool = False) -> str:
    """FAQ 규칙 목록(우선순위 순) — 키워드·정규식·답변·히트 수.

    Args:
        platform: all(기본) | line | x.
        enabled_only: 활성 규칙만.
    """
    return _run(_db_call, engine.list_faq_rules, platform=platform, enabled_only=enabled_only)


@mcp.tool()
def simulate_reply(
    platform: str = "line",
    text: str = "",
    conversation_id: Optional[str] = None,
    user_id: Optional[str] = None,
    persona_id: Optional[str] = None,
    use_llm: Optional[bool] = None,
    delay_override: Optional[float] = None,
) -> str:
    """DB 를 바꾸지 않고 응답 미리보기 — PII/금칙어 마스킹, 에스컬레이션 판정, FAQ/LLM/템플릿 초안, 랜덤 지연.

    결과의 reply_text·delay_s(=scheduled_delay_s)·delay·reply_speed·delay_profile 에 계산된 지연과
    톤 프리셋·대화 단계(conversation_stage: rapport/explore/ready/step_back · pacing · turn)가 반영된 문구가 나옵니다.
    contact_memory 로 이번 메시지에서 추출될 상대 정보(extracted·new)와 쌓인 메모(known)도 미리 보여 줍니다.
    conversation_id 를 주면 그 대화의 페르소나와 루프 가드(쿨다운·연속 상한·일일 상한)까지 미리 판정합니다.

    Args:
        platform: line(기본) | x | kakao_biz.
        text: 상대가 보낸 메시지.
        conversation_id: 특정 대화 문맥으로 시뮬레이션(선택).
        user_id: 유저 일일 상한 확인용 ID(선택).
        persona_id: 특정 페르소나 강제(선택).
        use_llm: True/False 로 LLM 사용 강제(기본 auto — 키가 있으면 사용).
        delay_override: 지연 고정(초, 테스트용).
    """
    return _run(
        _db_call,
        engine.simulate_reply,
        platform=platform,
        text=text,
        conversation_id=conversation_id,
        user_id=user_id,
        persona_id=persona_id,
        use_llm=use_llm,
        delay_override=delay_override,
    )


@mcp.tool()
def process_incoming_event(event_json: Any, delay_override: Optional[float] = None) -> str:
    """수신 이벤트를 자동응답 파이프라인에 넣는다 — LINE 웹훅/X 멘션·DM/정규화 이벤트(1건 또는 목록).

    입력 예: {platform:"line", event_id:"evt-1", event_type:"message", user_id:"U123",
    text:"운영시간이 언제인가요?", reply_token:"..."} · LINE 웹훅 원문({"events":[...]}) ·
    X 샘플({"mentions":[...], "dms":[...]}) · 카카오 오픈빌더 스킬 원문({"userRequest":{...}}) · 정규화 이벤트 목록
    (platform:"kakao_biz" 는 reply_via:"skill" 이면 스킬 응답, 아니면 딜러사 아웃바운드로 발송).

    결과: action(replied/dry_run/escalated/skipped/ignored/blocked/appointment_confirmed/appointment_declined),
    reply(text·source·status·scheduled_delay_s·delay·reply_speed), escalation, guard, delay_s ...

    Args:
        event_json: 이벤트 JSON 객체/목록 또는 JSON 문자열.
        delay_override: 지연 고정(초, 테스트용).
    """
    return _run(_db_call, engine.process_event_input, payload=event_json, delay_override=delay_override)


@mcp.tool()
def list_escalations(status: str = "open", platform: str = "all", limit: int = 50) -> str:
    """에스컬레이션 큐 목록(기본: 열린 항목) — 트리거(환불·분쟁·결제오류·욕설·금칙어·PII·연속미답변 등)·사유·마스킹 원문.

    Args:
        status: open(기본) | resolved | all.
        platform: all(기본) | line | x | kakao_biz.
        limit: 최대 개수(기본 50).
    """
    return _run(_db_call, engine.list_escalations, status=status, platform=platform, limit=limit)


@mcp.tool()
def resolve_escalation(escalation_id: str, resolution_note: str = "", resolved_by: str = "operator") -> str:
    """에스컬레이션을 처리 완료로 표시하고 대화의 연속 자동응답 카운터를 초기화합니다.

    Args:
        escalation_id: list_escalations 의 escalation_id.
        resolution_note: 처리 메모.
        resolved_by: 처리 주체.
    """
    return _run(_db_call, engine.resolve_escalation, escalation_id=escalation_id, resolution_note=resolution_note, resolved_by=resolved_by)


@mcp.tool()
def set_auto_reply_mode(mode: str = "auto", reason: str = "") -> str:
    """24시간 자동응답 모드 전환 — auto(기본) | off(수신 저장만, 자동응답 안 함).

    실행 중 상태는 DB runtime_state 에 저장되어 환경변수 TALKBRIDGE_AUTO_REPLY 보다 우선합니다.

    Args:
        mode: auto | off.
        reason: 전환 사유.
    """
    return _run(_db_call, engine.set_auto_reply_mode, mode=mode, reason=reason)


@mcp.tool()
def set_kill_switch(enabled: bool = True, reason: str = "") -> str:
    """비상 킬 스위치 — 켜면 수신 메시지 저장 외의 자동응답·답장 발송·캘린더 등록을 모두 즉시 차단합니다.

    TALKBRIDGE_KILL_SWITCH=1 · STOP 파일과 함께 동작하며, 드라이런 조회·시뮬레이션은 계속 가능합니다.

    Args:
        enabled: True(기본)면 ON, False 면 해제.
        reason: 사유(기록용).
    """
    return _run(_db_call, engine.set_kill_switch, enabled=enabled, reason=reason)


# ===========================================================================
# 3) 약속 · 캘린더 · 보고서 (6)
# ===========================================================================
@mcp.tool()
def set_appointment_goal(
    conversation_id: Optional[str] = None,
    platform: Optional[str] = None,
    user_id: Optional[str] = None,
    title: str = "",
    date: str = "",
    time_start: str = "",
    time_end: str = "",
    duration_minutes: int = 60,
    location: str = "",
    memo: str = "",
    timezone: str = "Asia/Seoul",
    auto_confirm_on_acceptance: bool = True,
) -> str:
    """대화 상대에 대한 약속 목표(날짜·시간대·장소·제목·메모)를 설정한다 — proposed 상태로 저장.

    상대가 수락하면(예: "좋아요", "그때 뵐게요" — auto_confirm_on_acceptance=True) process_incoming_event 가
    자동 감지해 확정(.ics 생성·Google Calendar 등록·확정 안내 답장)하고, 거절/불편 신호에는 매너 있게 물러나는
    답장을 보냅니다. finalize_appointment 로 직접 확정할 수도 있습니다.

    Args:
        conversation_id: 대상 대화 ID (또는 platform+user_id 로 지정).
        platform: line | x | kakao_biz (user_id 와 함께).
        user_id: 상대방 사용자 ID (대화가 없으면 새로 만듭니다).
        title: 약속 제목(예: "카페 미팅", "매장 방문 상담").
        date: 원하는 날짜 YYYY-MM-DD (필수).
        time_start: 시작 시각 HH:MM (필수).
        time_end: 종료 시각 HH:MM (선택 — 없으면 duration_minutes 사용).
        duration_minutes: 기본 기간(분, 기본 60, 5~720).
        location: 장소.
        memo: 메모.
        timezone: IANA 타임존(기본 Asia/Seoul).
        auto_confirm_on_acceptance: 상대 수락 메시지 자동 감지 확정 여부(기본 True).
    """
    return _run(
        _db_call,
        engine.set_appointment_goal,
        conversation_id=conversation_id,
        platform=platform,
        user_id=user_id,
        title=title,
        date=date,
        time_start=time_start,
        time_end=time_end,
        duration_minutes=duration_minutes,
        location=location,
        memo=memo,
        timezone=timezone,
        auto_confirm_on_acceptance=auto_confirm_on_acceptance,
    )


@mcp.tool()
def finalize_appointment(
    appointment_id: Optional[str] = None,
    conversation_id: Optional[str] = None,
    date: Optional[str] = None,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    duration_minutes: Optional[int] = None,
    location: Optional[str] = None,
    title: Optional[str] = None,
    memo: Optional[str] = None,
    send_confirmation: bool = True,
    register_calendar: bool = True,
    export_ics: bool = True,
    confirmation_message: Optional[str] = None,
    delay_override: Optional[float] = None,
) -> str:
    """약속을 confirmed 로 확정 — .ics 파일 생성 → Google Calendar 등록(자격증명·실발송 게이트 시) → 확정 안내 답장.

    appointment_id 또는 conversation_id(그 대화의 목표/최신 약속)로 대상 지정. 대화에 목표가 없어도
    date+start_time 을 함께 넘기면 즉시 약속을 만들어 확정합니다. 결과의 calendar.google 에
    등록 결과(event_id·html_link) 또는 미설정 시 구조화된 캘린더 이벤트 JSON(event_payload)이 담깁니다.

    Args:
        appointment_id: 약속 ID.
        conversation_id: 대화 ID.
        date / start_time / end_time / duration_minutes / location / title / memo: 확정 시 덮어쓸 값(선택).
        send_confirmation: 확정 안내 답장 발송(기본 True, 실발송 게이트 준수).
        register_calendar: Google Calendar 등록 시도(기본 True, 미설정 시 .ics+이벤트 JSON 대체).
        export_ics: .ics 파일 생성(기본 True).
        confirmation_message: 확정 안내 문구 직접 지정(기본: 톤 프리셋 문구).
        delay_override: 지연 고정(초, 테스트용).
    """
    return _run(
        _db_call,
        engine.finalize_appointment,
        appointment_id=appointment_id,
        conversation_id=conversation_id,
        date=date,
        start_time=start_time,
        end_time=end_time,
        duration_minutes=duration_minutes,
        location=location,
        title=title,
        memo=memo,
        send_confirmation=send_confirmation,
        register_calendar=register_calendar,
        export_ics=export_ics,
        confirmation_message=confirmation_message,
        delay_override=delay_override,
    )


@mcp.tool()
def list_appointments(status: str = "all", conversation_id: Optional[str] = None, platform: str = "all", limit: int = 50) -> str:
    """약속 목록 — 확정(confirmed) · 수락 대기(proposed) · 기타, 시각·장소·캘린더 정보 포함.

    Args:
        status: all(기본) | proposed | confirmed | cancelled | completed.
        conversation_id: 특정 대화의 약속만.
        platform: all(기본) | line | x | kakao_biz.
        limit: 최대 개수(기본 50).
    """
    return _run(_db_call, engine.list_appointments, status=status, conversation_id=conversation_id, platform=platform, limit=limit)


@mcp.tool()
def export_calendar_ics(appointment_id: Optional[str] = None, conversation_id: Optional[str] = None) -> str:
    """확정 약속을 표준 iCalendar(.ics) 파일로 저장 — 경로·크기·(단건은) 내용 반환. Google/Apple/Outlook import 가능.

    인자를 비우면 확정된 약속 전체를 내보냅니다.

    Args:
        appointment_id: 특정 약속 ID.
        conversation_id: 해당 대화의 최신 확정 약속.
    """
    return _run(_db_call, engine.export_calendar_ics, appointment_id=appointment_id, conversation_id=conversation_id)


@mcp.tool()
def summarize_conversation_report(conversation_id: str, use_llm: Optional[bool] = None) -> str:
    """대화 요약 보고서 Markdown 생성 — reports/{conversation_id}_{date}.md 로 저장하고 요약·경로 반환.

    포함: 한 줄 요약(LLM 키 있으면 LLM, 없으면 규칙 기반) · 확정 약속(일시·장소·캘린더 이벤트/링크·.ics 경로) ·
    핵심 합의 사항 · 주의·후속 사항 · 대화 이력 요약.

    Args:
        conversation_id: 대상 대화 ID.
        use_llm: True/False 로 LLM 요약 강제(기본 auto).
    """
    return _run(_db_call, engine.summarize_conversation_report, conversation_id=conversation_id, use_llm=use_llm)


@mcp.tool()
def get_talkbridge_status(include_recent: bool = True) -> str:
    """talkbridge-mcp 진단 — 설정(비밀 제외)·플랫폼/LLM/캘린더 상태·DB 카운트·응답 속도·최근 대화/에스컬레이션/약속·마지막 워커 실행."""
    return _run(_db_call, engine.get_talkbridge_status, include_recent=include_recent)


# ===========================================================================
# --check / --list-tools / main
# ===========================================================================
REQUIRED_TOOLS = [
    "get_status",
    "list_conversations",
    "get_conversation_history",
    "send_reply",
    "configure_persona",
    "upsert_faq_rule",
    "list_faq_rules",
    "simulate_reply",
    "process_incoming_event",
    "list_escalations",
    "resolve_escalation",
    "set_auto_reply_mode",
    "set_kill_switch",
    "get_cost_report",
]
EXTRA_TOOLS = [
    "get_talkbridge_status",
    "get_channel_status",
    "list_concept_presets",
    "list_contact_memory",
    "delete_contact_memory",
    "set_appointment_goal",
    "finalize_appointment",
    "list_appointments",
    "export_calendar_ics",
    "summarize_conversation_report",
    "learn_style_profile",
    "clone_my_style",
]


def _list_tool_names() -> list[str]:
    import asyncio
    import inspect

    result = mcp.list_tools()
    if inspect.isawaitable(result):
        result = asyncio.run(result)
    return [t.name for t in result]


def _delay_sanity(settings: config.Settings, speed: dict[str, Any]) -> dict[str, bool]:
    x = speed.get("x") or {}
    line = speed.get("line") or {}
    kakao = speed.get("kakao_biz") or {}
    return {
        "x_bounds": 0 <= float(x.get("min_s", -1)) < float(x.get("max_s", -1)),
        "line_bounds": 0 <= float(line.get("min_s", -1)) < float(line.get("max_s", -1)),
        "kakao_bounds": 0 <= float(kakao.get("min_s", -1)) < float(kakao.get("max_s", -1)),
        "line_safe_max_positive": settings.line_reply_token_safe_max_s > 0,
        "typing_cps_positive": settings.typing_cps > 0,
    }


def _sample_sanity(conn: Any, settings: config.Settings) -> dict[str, Any]:
    from . import persona as persona_mod
    from .adapters import kakao as kakao_adapter, line as line_adapter, x as x_adapter

    payload = json.loads(config.SAMPLE_EVENTS_PATH.read_text(encoding="utf-8"))
    line_events = line_adapter.parse_webhook(payload.get("line") or {}, is_sample=True)
    x_events = x_adapter.parse_webhook(payload.get("x") or {}, is_sample=True, bot_user_id=settings.x_bot_user_id)
    kakao_events = kakao_adapter.parse_webhook(payload.get("kakao_biz") or {}, is_sample=True)
    faq_rules = db.list_faq_rules_db(conn)
    personas = db.list_personas(conn)
    convs = db.list_conversations(conn, limit=200)
    sample_convs = [c for c in convs if c.get("is_sample")]
    counts = db.get_counts(conn)
    speed = engine.reply_speed_report(conn, settings)
    delay_checks = _delay_sanity(settings, speed)
    sample_seed_on = bool(getattr(settings, "seed_sample_data", True))
    checks = {
        "persona_default": any(p["persona_id"] == "default" and p.get("name") for p in personas),
        "persona_charming_preset": any(p["persona_id"] == "default" and p.get("tone_preset") == "charming" for p in personas),
        "faq_rules_seeded": len(faq_rules) >= 5,
        "sample_events_available": len(line_events) >= 5 and len(x_events) >= 4,
        "sample_events_flag": bool(line_events and x_events and line_events[0].get("is_sample") and x_events[0].get("is_sample")),
        "delay_x_bounds": delay_checks["x_bounds"],
        "delay_line_bounds": delay_checks["line_bounds"],
        "delay_kakao_bounds": delay_checks["kakao_bounds"],
        "delay_line_safe_max": delay_checks["line_safe_max_positive"],
        "delay_typing_cps": delay_checks["typing_cps_positive"],
        "sample_kakao_events": len(kakao_events) >= 1 and bool(kakao_events[0].get("reply_via") == "skill"),
        "concept_presets": len(persona_mod.TONE_PRESETS) >= 7,
        "kakao_providers": set(config.KAKAO_PROVIDERS) == {"solapi", "nhn", "bizmsg", "generic"},
    }
    if sample_seed_on:
        checks["sample_conversations"] = len(sample_convs) >= 3
        checks["sample_messages"] = int(counts.get("sample_messages", 0)) >= 6
        checks["sample_escalation_seeded"] = any(e.get("is_sample") and e.get("status") == "open" for e in db.list_escalations_db(conn, status="all", limit=100))
        checks["sample_flags_true"] = all(c.get("is_sample") for c in sample_convs) and bool(sample_convs)
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "sample_line_events": len(line_events),
        "sample_x_events": len(x_events),
        "sample_kakao_events": len(kakao_events),
        "faq_rules": len(faq_rules),
        "personas": len(personas),
        "sample_conversations": len(sample_convs),
        "sample_messages": int(counts.get("sample_messages", 0)),
        "counts": counts,
        "reply_speed": speed,
    }


def _check(remote_config: dict[str, Any] | None = None) -> int:
    settings = config.get_settings()
    try:
        remote_cfg = remote_config or remote.resolve_remote_config()
    except ValueError as exc:
        print(json.dumps({"ok": False, "server": config.APP_NAME, "version": __version__, "error": "InvalidRemoteConfig", "message": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    payload: dict[str, Any] = {
        "ok": False,
        "server": config.APP_NAME,
        "version": __version__,
        "mcp_sdk_major": _MCP_MAJOR,
        "python": sys.version.split()[0],
        "supported_transports": list(remote.TRANSPORTS),
        "remote": remote.public_view(remote_cfg),
        "settings": settings.public_view(),
        "tools": [],
    }
    try:
        names = _list_tool_names()
        missing = [t for t in REQUIRED_TOOLS if t not in names]
        extra_present = [t for t in names if t in EXTRA_TOOLS]
        with db.session(settings.db_path, settings) as conn:
            sanity = _sample_sanity(conn, settings)
            kill = []
            mode_info = engine.auto_reply_mode_info(conn, settings)
            line_gate = engine._send_gate_reasons(conn, settings, "line")
            x_gate = engine._send_gate_reasons(conn, settings, "x")
            kakao_gate = engine._send_gate_reasons(conn, settings, "kakao_biz")
            spent = db.cost_spent_on_day(conn, "x")
        payload.update(
            {
                "ok": (not missing) and bool(sanity["ok"]) and len(names) == len(REQUIRED_TOOLS) + len(EXTRA_TOOLS),
                "tools": names,
                "tool_count": len(names),
                "required_count": len(REQUIRED_TOOLS),
                "extra_count": len(EXTRA_TOOLS),
                "missing_required_tools": missing,
                "extra_tools": extra_present,
                "sample": {
                    "ok": sanity["ok"],
                    "checks": sanity["checks"],
                    "sample_line_events": sanity["sample_line_events"],
                    "sample_x_events": sanity["sample_x_events"],
                    "sample_kakao_events": sanity.get("sample_kakao_events", 0),
                    "sample_conversations": sanity["sample_conversations"],
                    "sample_messages": sanity["sample_messages"],
                    "faq_rules": sanity["faq_rules"],
                    "personas": sanity["personas"],
                    "db_counts": sanity["counts"],
                },
                "reply_speed": sanity["reply_speed"],
                "delay_defaults": {
                    "x_delay_min_s": settings.x_delay_min_s,
                    "x_delay_max_s": settings.x_delay_max_s,
                    "line_delay_min_s": settings.line_delay_min_s,
                    "line_delay_max_s": settings.line_delay_max_s,
                    "kakao_delay_min_s": settings.kakao_delay_min_s,
                    "kakao_delay_max_s": settings.kakao_delay_max_s,
                    "typing_cps": settings.typing_cps,
                    "line_reply_token_safe_max_s": settings.line_reply_token_safe_max_s,
                    "test_no_sleep": settings.test_no_sleep,
                },
                "auto_reply_mode": mode_info["mode"],
                "live_gate": {
                    "enable_live": settings.enable_live,
                    "line_live": len(line_gate) == 0,
                    "x_live": len(x_gate) == 0,
                    "kakao_biz_live": len(kakao_gate) == 0,
                    "line_blocked_reasons": line_gate,
                    "x_blocked_reasons": x_gate,
                    "kakao_biz_blocked_reasons": kakao_gate,
                },
                "x_budget": {"daily_budget_usd": settings.x_daily_budget_usd, "spent_today_usd": round(spent, 6)},
                "kill_switch_reasons": kill,
            }
        )
    except Exception as exc:  # noqa: BLE001
        payload["error"] = type(exc).__name__
        payload["message"] = str(exc)[:800]
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return 0 if payload.get("ok") else 1


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog=config.APP_NAME, description="TalkBridge (talkbridge-mcp) MCP 서버 (stdio 기본 / sse / streamable-http)")
    parser.add_argument("--check", action="store_true", help="기동·도구 등록·샘플·기본 FAQ/페르소나·지연 설정 스모크 테스트 후 JSON 출력")
    parser.add_argument("--list-tools", action="store_true", help="등록된 도구 이름 출력")
    parser.add_argument("--transport", choices=list(remote.TRANSPORTS), default=None, help="전송 방식: stdio(기본) | sse | streamable-http (미지정 시 env TALKBRIDGE_TRANSPORT)")
    parser.add_argument("--host", default=None, help=f"원격 바인딩 호스트 (미지정 시 env TALKBRIDGE_HOST, 기본 {remote.DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=None, help=f"원격 포트 (미지정 시 env TALKBRIDGE_PORT, 기본 {remote.DEFAULT_PORT})")
    args, _unknown = parser.parse_known_args(argv)

    try:
        cfg = remote.resolve_remote_config(args.transport, args.host, args.port)
    except ValueError as exc:
        parser.error(str(exc))

    if args.check:
        raise SystemExit(_check(cfg))
    if args.list_tools:
        print(json.dumps({"tools": _list_tool_names()}, ensure_ascii=False, indent=2))
        return
    if cfg["transport"] == "stdio":
        remote.set_runtime("stdio", False)
        mcp.run()
        return

    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logger = logging.getLogger("talkbridge_mcp.server")
    app = remote.build_http_app(mcp, cfg["transport"], host=cfg["host"], auth_token=cfg["auth_token"])
    if cfg["auth_enabled"]:
        logger.info("Bearer 토큰 인증이 켜져 있습니다(TALKBRIDGE_AUTH_TOKEN). /healthz·/webhooks/* 는 인증 예외(웹훅은 서명 검증).")
    else:
        logger.warning("TALKBRIDGE_AUTH_TOKEN이 비어 있습니다 — 원격 서버가 인증 없이 열립니다. 공인 IP에 노출하기 전에 토큰을 설정하세요.")
    logger.info("talkbridge-mcp %s %s 서버 시작: http://%s:%s%s (healthz=%s, webhooks=%s,%s,%s)", __version__, cfg["transport"], cfg["host"], cfg["port"], cfg["endpoint"], cfg["healthz_path"], remote.LINE_WEBHOOK_PATH, remote.X_WEBHOOK_PATH, remote.KAKAO_WEBHOOK_PATH)
    remote.serve_http(app, cfg["host"], cfg["port"])


if __name__ == "__main__":
    main()
