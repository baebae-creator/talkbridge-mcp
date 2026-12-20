"""원격 HTTP MCP 전송(SSE / Streamable HTTP) + 웹훅 엔드포인트 공통 유틸.

- `TALKBRIDGE_TRANSPORT` = stdio(기본) | sse | streamable-http
- `TALKBRIDGE_HOST` / `TALKBRIDGE_PORT` (기본 127.0.0.1:8000)
- `TALKBRIDGE_AUTH_TOKEN` 이 비어 있지 않으면 모든 HTTP 요청에
  `Authorization: Bearer <token>` 헤더를 요구합니다. 예외: `/healthz`, `/webhooks/line`, `/webhooks/x`,
  `/webhook/kakao`(+별칭 `/webhooks/kakao`) (웹훅은 Bearer 대신 LINE `X-Line-Signature` /
  X `x-twitter-webhooks-signature` 서명, 카카오는 선택적 `X-TalkBridge-Secret` 공유 비밀 헤더로 검증).
- `TALKBRIDGE_ALLOWED_HOSTS`(쉼표 구분)가 있으면 해당 Host만 허용(DNS 리바인딩 보호).
- `/healthz` 는 서버·DB·플랫폼 설정·킬 스위치·자동응답 모드·X 예산·응답 속도를 JSON으로 돌려줍니다.
- `/webhooks/line` — 서명 검증 후 즉시 200 OK, 백그라운드 태스크에서 랜덤 지연 후 replyMessage 발송
  (LINE 플랫폼 타임아웃 회피). `/webhooks/x` — CRC(GET) + 이벤트(POST) 서명 검증 후 백그라운드 처리.
- `/webhook/kakao` — 카카오 i 오픈빌더 스킬 서버. 스킬 요청(JSON)을 받아 자동응답을 만들고
  오픈빌더 스킬 응답(v2.0: simpleText + quickReplies)을 5초 안에 동기로 돌려줍니다.
"""

from __future__ import annotations

import hmac
import inspect
import json
import logging
import time
from typing import Any

from . import __version__, config
from .util import now_iso

logger = logging.getLogger("talkbridge_mcp.remote")

TRANSPORTS = ("stdio", "sse", "streamable-http")
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
HEALTHZ_PATH = "/healthz"
STREAMABLE_HTTP_PATH = "/mcp"
SSE_PATH = "/sse"
SSE_MESSAGE_PATH = "/messages/"
LINE_WEBHOOK_PATH = "/webhooks/line"
X_WEBHOOK_PATH = "/webhooks/x"
KAKAO_WEBHOOK_PATH = "/webhook/kakao"
KAKAO_WEBHOOK_ALIAS_PATH = "/webhooks/kakao"
WEBHOOK_PATHS = (LINE_WEBHOOK_PATH, X_WEBHOOK_PATH, KAKAO_WEBHOOK_PATH, KAKAO_WEBHOOK_ALIAS_PATH)
_AUTH_EXEMPT = (HEALTHZ_PATH, LINE_WEBHOOK_PATH, X_WEBHOOK_PATH, KAKAO_WEBHOOK_PATH, KAKAO_WEBHOOK_ALIAS_PATH)

_RUNTIME: dict[str, Any] = {
    "transport": "stdio",
    "auth_enabled": False,
    "started_at": None,
    "started_at_epoch": None,
}


def set_runtime(transport: str = "stdio", auth_enabled: bool = False) -> None:
    """현재 프로세스가 어떤 전송·인증 설정으로 떠 있는지 기록(/healthz용)."""
    _RUNTIME.update(
        {
            "transport": transport,
            "auth_enabled": bool(auth_enabled),
            "started_at": now_iso(),
            "started_at_epoch": time.time(),
        }
    )


def runtime_info() -> dict[str, Any]:
    return dict(_RUNTIME)


def _env_get(env: dict[str, str], suffix: str, default: str = "") -> str:
    val = env.get(f"TALKBRIDGE_{suffix}")
    return str(val).strip() if val is not None and str(val).strip() != "" else default


def resolve_remote_config(
    cli_transport: str | None = None,
    cli_host: str | None = None,
    cli_port: int | str | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """CLI 인자 > 환경변수 > 기본값 순으로 원격 서버 설정을 확정한다.

    반환 dict에는 `auth_token`(비밀)이 들어 있으므로 출력·로그에는 반드시 `public_view()`를 사용하세요.
    """
    env = config.load_env() if env is None else env

    raw_transport = (cli_transport or _env_get(env, "TRANSPORT", "stdio") or "stdio").strip().lower()
    if raw_transport not in TRANSPORTS:
        raise ValueError(f"지원하지 않는 transport '{raw_transport}'. 사용 가능: {', '.join(TRANSPORTS)}")

    host = (cli_host or _env_get(env, "HOST", DEFAULT_HOST) or DEFAULT_HOST).strip() or DEFAULT_HOST

    raw_port: Any = cli_port if cli_port is not None else (_env_get(env, "PORT", str(DEFAULT_PORT)) or DEFAULT_PORT)
    try:
        port = int(str(raw_port).strip())
    except (TypeError, ValueError):
        raise ValueError(f"잘못된 포트 값 '{raw_port}'. 1~65535 사이의 숫자여야 합니다.") from None
    if not (1 <= port <= 65535):
        raise ValueError(f"잘못된 포트 값 '{port}'. 1~65535 사이의 숫자여야 합니다.")

    token = _env_get(env, "AUTH_TOKEN", "")

    if raw_transport == "streamable-http":
        endpoint: str | None = STREAMABLE_HTTP_PATH
        message_path: str | None = None
    elif raw_transport == "sse":
        endpoint = SSE_PATH
        message_path = SSE_MESSAGE_PATH
    else:
        endpoint = None
        message_path = None

    return {
        "transport": raw_transport,
        "host": host,
        "port": port,
        "auth_enabled": bool(token),
        "auth_token": token or None,
        "healthz_path": HEALTHZ_PATH,
        "endpoint": endpoint,
        "sse_message_path": message_path,
        "webhook_paths": {"line": LINE_WEBHOOK_PATH, "x": X_WEBHOOK_PATH, "kakao_biz": KAKAO_WEBHOOK_PATH},
    }


def public_view(cfg: dict[str, Any]) -> dict[str, Any]:
    """토큰을 제외한 출력용 설정."""
    return {k: v for k, v in cfg.items() if k != "auth_token"}


def health_payload(
    settings: config.Settings | None = None,
    transport: str | None = None,
    auth_enabled: bool | None = None,
) -> dict[str, Any]:
    """`/healthz` 응답 JSON — 서버 버전·전송·DB 카운트·플랫폼 설정·킬 스위치·자동응답 모드·X 예산."""
    settings = settings or config.get_settings()
    runtime = runtime_info()
    transport = transport if transport is not None else runtime.get("transport")
    if auth_enabled is None:
        auth_enabled = bool(runtime.get("auth_enabled"))

    payload: dict[str, Any] = {
        "ok": False,
        "status": "degraded",
        "server": config.APP_NAME,
        "version": __version__,
        "time": now_iso(),
        "transport": transport,
        "auth_enabled": bool(auth_enabled),
        "healthz_path": HEALTHZ_PATH,
        "webhook_paths": {"line": LINE_WEBHOOK_PATH, "x": X_WEBHOOK_PATH, "kakao_biz": KAKAO_WEBHOOK_PATH},
        "live_ready": settings.live_ready(),
    }
    started_epoch = runtime.get("started_at_epoch")
    if started_epoch:
        payload["started_at"] = runtime.get("started_at")
        payload["uptime_sec"] = max(0, int(time.time() - float(started_epoch)))

    try:
        from . import db, engine as engine_mod, guard as guard_mod

        with db.session(settings.db_path, settings) as conn:
            counts = db.get_counts(conn)
            kill = guard_mod.kill_switch_reasons(conn, settings)
            mode_info = engine_mod.auto_reply_mode_info(conn, settings)
            spent = db.cost_spent_on_day(conn, "x")
            speed = engine_mod.reply_speed_report(conn, settings)
        payload["data"] = {
            "platforms": {
                "line": {"configured": settings.line_configured(), "webhook_secret_set": bool(settings.line_channel_secret)},
                "x": {
                    "configured": settings.x_configured(),
                    "webhook_secret_set": bool(settings.x_consumer_secret),
                    "bot_user_id_set": bool(settings.x_bot_user_id),
                },
                "kakao_biz": {
                    "configured": settings.kakao_configured(),
                    "skill_configured": settings.kakao_skill_configured(),
                    "outbound_configured": settings.kakao_outbound_configured(),
                    "provider": settings.kakao_provider or None,
                    "webhook_path": KAKAO_WEBHOOK_PATH,
                    "webhook_secret_set": bool(settings.kakao_webhook_secret),
                },
            },
            "llm_provider": settings.llm_provider(),
            "google_calendar_configured": settings.google_calendar_configured(),
            "counts": counts,
            "auto_reply_mode": mode_info["mode"],
            "kill_switch_active": bool(kill),
            "kill_switch_reasons": kill,
            "x_budget": {
                "daily_budget_usd": settings.x_daily_budget_usd,
                "spent_today_usd": round(spent, 6),
                "remaining_today_usd": None if settings.x_daily_budget_usd <= 0 else round(max(0.0, settings.x_daily_budget_usd - spent), 6),
                "unlimited": settings.x_daily_budget_usd <= 0,
            },
            "reply_speed": speed,
            "sample_seeded": counts.get("sample_conversations", 0) > 0,
        }
        payload["ok"] = True
    except Exception as exc:  # noqa: BLE001
        payload["data"] = {"error": f"{type(exc).__name__}: {exc}"[:300]}

    payload["status"] = "ok" if payload["ok"] else "degraded"
    return payload


# ---------------------------------------------------------------------------
# 웹훅 처리 헬퍼
# ---------------------------------------------------------------------------
def prepare_line_webhook(body: bytes, signature: str, settings: config.Settings | None = None) -> tuple[int, dict[str, Any], list[dict[str, Any]]]:
    """X-Line-Signature 검증 → (HTTP 상태, 응답 JSON, 정규화 이벤트 목록). 200 이면 즉시 반환하고 백그라운드 처리."""
    from .adapters import line as line_adapter

    settings = settings or config.get_settings()
    if not settings.line_channel_secret:
        return (
            503,
            {"ok": False, "error": "LineChannelSecretNotConfigured", "message": "TALKBRIDGE_LINE_CHANNEL_SECRET 이 비어 있어 X-Line-Signature 를 검증할 수 없습니다."},
            [],
        )
    if not line_adapter.verify_signature(settings.line_channel_secret, body or b"", signature):
        return 401, {"ok": False, "error": "InvalidSignature", "message": "X-Line-Signature 검증 실패"}, []
    try:
        payload = json.loads((body or b"{}").decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return 400, {"ok": False, "error": "InvalidJson", "message": "요청 본문이 JSON 이 아닙니다."}, []
    events = line_adapter.parse_webhook(payload)
    view = [
        {
            "event_id": e.get("event_id"),
            "event_type": e.get("event_type"),
            "user_id": e.get("user_id"),
            "is_text": e.get("is_text"),
            "has_reply_token": bool(e.get("reply_token")),
        }
        for e in events
    ]
    return (
        200,
        {
            "ok": True,
            "platform": "line",
            "accepted": len(events),
            "processing": "background",
            "events": view,
            "note": "200 OK 를 먼저 반환하고 백그라운드 태스크에서 랜덤 지연 후 replyMessage 를 발송합니다.",
        },
        events,
    )


def prepare_x_webhook(body: bytes, signature: str, settings: config.Settings | None = None) -> tuple[int, dict[str, Any], list[dict[str, Any]]]:
    """X 웹훅 — consumer secret 이 있으면 x-twitter-webhooks-signature 를 검증한다."""
    from .adapters import x as x_adapter

    settings = settings or config.get_settings()
    if settings.x_consumer_secret:
        if not x_adapter.verify_webhook_signature(settings.x_consumer_secret, body or b"", signature):
            return 401, {"ok": False, "error": "InvalidSignature", "message": "x-twitter-webhooks-signature 검증 실패"}, []
    try:
        payload = json.loads((body or b"{}").decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return 400, {"ok": False, "error": "InvalidJson", "message": "요청 본문이 JSON 이 아닙니다."}, []
    events = x_adapter.parse_webhook(payload, bot_user_id=settings.x_bot_user_id)
    view = [
        {
            "event_id": e.get("event_id"),
            "event_type": e.get("event_type"),
            "user_id": e.get("user_id"),
            "is_self": e.get("is_self"),
            "is_sample": e.get("is_sample"),
        }
        for e in events
    ]
    return (
        200,
        {
            "ok": True,
            "platform": "x",
            "accepted": len(events),
            "processing": "background",
            "events": view,
            "signature_verified": bool(settings.x_consumer_secret),
            "note": "200 OK 를 먼저 반환하고 백그라운드 태스크에서 랜덤 지연 후 답글/DM 을 발송합니다.",
        },
        events,
    )


def x_crc_response(crc_token: str, settings: config.Settings | None = None) -> tuple[int, dict[str, Any]]:
    """X Account Activity CRC 챌린지 — GET /webhooks/x?crc_token=... → {"response_token": "sha256=..."}."""
    from .adapters import x as x_adapter

    settings = settings or config.get_settings()
    if not settings.x_consumer_secret:
        return 503, {"ok": False, "error": "XConsumerSecretNotConfigured", "message": "TALKBRIDGE_X_CONSUMER_SECRET 이 비어 있습니다."}
    if not str(crc_token or "").strip():
        return 400, {"ok": False, "error": "MissingCrcToken", "message": "crc_token 쿼리가 필요합니다."}
    return 200, {"response_token": x_adapter.crc_response(settings.x_consumer_secret, crc_token)}


def prepare_kakao_webhook(body: bytes, secret_header: str = "", settings: config.Settings | None = None) -> tuple[int, dict[str, Any], list[dict[str, Any]]]:
    """카카오 i 오픈빌더 스킬 요청 검증 → (HTTP 상태, 요약/오류 JSON, 정규화 이벤트 목록).

    TALKBRIDGE_KAKAO_WEBHOOK_SECRET 이 설정돼 있으면 X-TalkBridge-Secret 헤더가 일치해야 합니다(선택).
    오픈빌더는 스킬 응답을 5초 안에 받아야 하므로, 이 함수 뒤 handle_kakao_skill 이 동기로 스킬 응답을 돌려줍니다.
    """
    from .adapters import kakao as kakao_adapter

    settings = settings or config.get_settings()
    if settings.kakao_webhook_secret:
        if not kakao_adapter.verify_webhook_secret(settings.kakao_webhook_secret, secret_header):
            return 401, {"ok": False, "error": "InvalidSecret", "message": "X-TalkBridge-Secret 헤더 검증 실패"}, []
    try:
        payload = json.loads((body or b"{}").decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return 400, {"ok": False, "error": "InvalidJson", "message": "요청 본문이 JSON 이 아닙니다."}, []
    events = kakao_adapter.parse_webhook(payload)
    if not events:
        return (
            400,
            {"ok": False, "error": "InvalidSkillRequest", "message": "카카오 i 오픈빌더 스킬 요청(userRequest.utterance)이 아닙니다."},
            [],
        )
    view = [
        {
            "event_id": e.get("event_id") or None,
            "event_type": e.get("event_type"),
            "user_id": e.get("user_id"),
            "is_text": e.get("is_text"),
            "reply_via": e.get("reply_via"),
            "bot_id": e.get("bot_id") or None,
            "intent_id": e.get("intent_id") or None,
        }
        for e in events
    ]
    return 200, {"ok": True, "platform": "kakao_biz", "accepted": len(events), "processing": "sync_skill_response", "events": view}, events


def handle_kakao_skill(
    body: bytes,
    secret_header: str = "",
    settings: config.Settings | None = None,
    delay_override: float | None = 0.0,
) -> tuple[int, dict[str, Any]]:
    """오픈빌더 스킬 요청 1건을 처리해 오픈빌더 스킬 응답(v2.0)을 돌려준다.

    - 정상: 200 + {"version":"2.0","template":{"outputs":[{"simpleText":{"text":"..."}}], "quickReplies":[...]}}
    - 드라이런(TALKBRIDGE_ENABLE_LIVE=0 등): 미리보기 문구에 [DRY-RUN] 표시를 붙여 응답(실제 발송 안 함을 명시)
    - 킬 스위치: 503 (오픈빌더가 스킬 오류로 처리해 블록의 실패 메시지를 보여 줌)
    """
    from . import db, engine as engine_mod, persona as persona_mod
    from .adapters import kakao as kakao_adapter

    settings = settings or config.get_settings()
    status, prep, events = prepare_kakao_webhook(body, secret_header, settings)
    if status != 200 or not events:
        return status, prep
    event = events[0]
    if not event.get("text"):
        return 200, kakao_adapter.build_skill_response("텍스트로 말씀해 주시면 더 정확하게 도와드릴 수 있어요 🙂")

    try:
        with db.session(settings.db_path, settings) as conn:
            persona = persona_mod.resolve_persona(conn, "kakao_biz")
            res = engine_mod.process_incoming_event(conn, settings, event, delay_override=delay_override, source="webhook")
            preset = persona_mod.get_tone_preset(persona.get("tone_preset"))
    except Exception as exc:  # noqa: BLE001 - 오픈빌더에는 항상 JSON 으로 답한다
        logger.exception("카카오 스킬 처리 실패: %s", exc)
        return 500, {"ok": False, "error": type(exc).__name__, "message": str(exc)[:300]}

    action = str(res.get("action") or "")
    send = res.get("send") or {}
    send_status = str(send.get("status") or "")
    reply_view = res.get("reply") or {}
    reply_text = str(reply_view.get("text") or "")

    if action == "blocked" or send_status in ("blocked_kill_switch", "blocked_budget") or res.get("reason") == "kill_switch":
        return 503, {"ok": False, "error": "Blocked", "message": res.get("reason") or send.get("blocked_reason") or "자동응답이 차단되어 있습니다."}
    if action == "failed":
        return 503, {"ok": False, "error": "SendFailed", "message": send.get("error") or "응답 생성 실패"}
    if action == "skipped" or not reply_text:
        if res.get("reason") == "auto_reply_mode_off":
            return 200, kakao_adapter.build_skill_response("지금은 자동응답이 잠시 꺼져 있어요. 메시지는 저장해 두었고, 확인 후 답변드릴게요.")
        if action == "ignored" and res.get("reason") == "non_text_message":
            return 200, kakao_adapter.build_skill_response("텍스트로 말씀해 주시면 더 정확하게 도와드릴 수 있어요 🙂")
        if action == "ignored":
            return 200, kakao_adapter.build_skill_response("확인하고 있어요. 잠시만 기다려 주세요!")
        return 200, kakao_adapter.build_skill_response(str(preset.get("fallback_reply") or "확인 후 안내드리겠습니다."))

    dry_run = send_status == "dry_run" or action == "dry_run"
    text = reply_text
    if dry_run:
        text = f"[DRY-RUN 미리보기] {reply_text}\n— TALKBRIDGE_ENABLE_LIVE=1 로 켜면 이 답장이 그대로 전송됩니다."
    quick: list[str] = []
    if not dry_run and action not in ("escalated",):
        quick = [str(x) for x in (preset.get("scenario_examples") or [])][:4]
    data = {
        "talkbridge": {
            "platform": "kakao_biz",
            "conversation_id": res.get("conversation_id"),
            "action": action,
            "send_status": send_status or None,
            "channel": send.get("channel") or "kakao_skill",
            "tone_preset": preset.get("preset_id"),
            "dry_run": dry_run,
            "escalated": action == "escalated",
        }
    }
    return 200, kakao_adapter.build_skill_response(text, quick_replies=quick, data=data)


def process_events_bg(events: list[dict[str, Any]], settings: config.Settings | None = None, delay_override: float | None = None) -> dict[str, Any]:
    """백그라운드 태스크 — 이벤트별로 (랜덤 지연 → 발송 → 기록) 파이프라인을 실행한다.

    Starlette BackgroundTask 는 sync 함수를 threadpool 에서 실행하므로 `time.sleep` 지연이
    이벤트 루프·HTTP 응답을 막지 않는다. (TALKBRIDGE_TEST_NO_SLEEP=1 이면 sleep 생략)
    """
    from . import db, engine as engine_mod
    from .adapters import x as x_adapter

    settings = settings or config.get_settings()
    results: list[dict[str, Any]] = []
    for ev in events or []:
        try:
            with db.session(settings.db_path, settings) as conn:
                if ev.get("platform") == "x" and not ev.get("is_sample") and not ev.get("is_self"):
                    try:
                        op = x_adapter.INGRESS_OPERATION.get(ev.get("event_type"), "mention_read")
                        engine_mod._register_x_cost(conn, settings, op, 1, meta={"event_id": ev.get("event_id"), "source": "webhook"})
                    except Exception:  # noqa: BLE001
                        pass
                res = engine_mod.process_incoming_event(conn, settings, ev, delay_override=delay_override, source="webhook")
                results.append(res)
        except Exception as exc:  # noqa: BLE001
            logger.exception("webhook 이벤트 처리 실패: %s", exc)
            results.append({"ok": False, "event_id": ev.get("event_id"), "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
    ok_results = [r for r in results if r.get("ok")]
    return {"ok": True, "processed": len(results), "summary": engine_mod.summarize_results(ok_results), "results": results}


# ---------------------------------------------------------------------------
# Bearer 인증 · DNS 리바인딩 보호 · HTTP 앱
# ---------------------------------------------------------------------------
class BearerAuthMiddleware:
    """`Authorization: Bearer <token>` 검사(순수 ASGI 미들웨어, 추가 패키지 불필요)."""

    def __init__(self, app: Any, token: str, exempt_paths: tuple[str, ...] | list[str] = _AUTH_EXEMPT) -> None:
        self.app = app
        self.token = (token or "").encode("utf-8")
        self.exempt_paths = frozenset(exempt_paths)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or not self.token:
            await self.app(scope, receive, send)
            return
        if scope.get("path", "") in self.exempt_paths:
            await self.app(scope, receive, send)
            return
        header_value = ""
        for key, value in scope.get("headers") or []:
            if key.lower() == b"authorization":
                header_value = value.decode("latin-1")
                break
        scheme, _, credentials = header_value.partition(" ")
        authorized = scheme.strip().lower() == "bearer" and hmac.compare_digest(credentials.strip().encode("utf-8"), self.token)
        if authorized:
            await self.app(scope, receive, send)
            return
        body = json.dumps(
            {"ok": False, "error": "Unauthorized", "message": "Authorization: Bearer <TALKBRIDGE_AUTH_TOKEN> 헤더가 필요합니다."},
            ensure_ascii=False,
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"www-authenticate", b"Bearer"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def _allowed_hosts_security(env: dict[str, str]):
    """TALKBRIDGE_ALLOWED_HOSTS(쉼표 구분)가 있으면 해당 Host만 허용하는 DNS 리바인딩 보호를 만든다."""
    raw = _env_get(env, "ALLOWED_HOSTS", "")
    if not raw:
        return None
    hosts = [h.strip() for h in raw.split(",") if h.strip()]
    if not hosts:
        return None
    try:
        from mcp.server.transport_security import TransportSecuritySettings
    except Exception:  # pragma: no cover
        return None
    origins = [f"http://{h}" for h in hosts] + [f"https://{h}" for h in hosts]
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins)


def _call_app_factory(factory: Any, host: str, transport_security: Any = None) -> Any:
    """mcp 2.x는 sse_app/streamable_http_app이 host 인자를 받고, 1.x는 받지 않는다."""
    try:
        params = inspect.signature(factory).parameters
    except (TypeError, ValueError):  # pragma: no cover
        params = {}
    kwargs: dict[str, Any] = {}
    if "host" in params:
        kwargs["host"] = host
    if transport_security is not None and "transport_security" in params:
        kwargs["transport_security"] = transport_security
    return factory(**kwargs)


def build_http_app(server: Any, transport: str, host: str = DEFAULT_HOST, auth_token: str | None = None):
    """MCPServer(FastMCP)의 Starlette 앱을 만들고 Bearer 인증 미들웨어를 씌운다."""
    security = _allowed_hosts_security(config.load_env())
    if transport == "sse":
        app = _call_app_factory(server.sse_app, host=host, transport_security=security)
    elif transport == "streamable-http":
        app = _call_app_factory(server.streamable_http_app, host=host, transport_security=security)
    else:
        raise ValueError(f"원격 HTTP 앱으로 만들 수 없는 transport: {transport!r}")
    token = (auth_token or "").strip()
    if token:
        app.add_middleware(BearerAuthMiddleware, token=token, exempt_paths=_AUTH_EXEMPT)
    set_runtime(transport, bool(token))
    return app


def serve_http(app: Any, host: str, port: int, log_level: str = "info") -> None:
    """uvicorn으로 Starlette 앱 기동(mcp SDK가 uvicorn을 함께 설치한다)."""
    import uvicorn

    uvicorn.run(app, host=host, port=port, log_level=log_level)
