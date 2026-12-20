"""24시간 자동응답 엔진 + 약속 조율 · 캘린더 · 보고서 오케스트레이션.

흐름 (process_incoming_event):
  정규화 → 자기 메시지/중복/비텍스트 무시 → 대화·메시지 저장(마스킹) → 킬 스위치 → 자동응답 모드
  → 쿨다운 → [약속 목표 수락/거절 감지 → 확정(finalize) 또는 매너 있게 물러나기]
  → 연속 미답변 → 에스컬레이션 트리거(환불·분쟁·결제오류·욕설·금칙어·PII)
  → 루프 가드(연속 상한·일일 상한) → X 일일 비용 상한 → FAQ/LLM/템플릿 응답 구성
  → 랜덤 지연 계산 → 실발송 게이트(ENABLE_LIVE + 킬 스위치 + 자격증명 + 예산) → 발송/드라이런 → 기록
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from . import __version__, calendar as calendar_mod
from . import config, db, delay as delay_mod, guard as guard_mod, memory as memory_mod, persona as persona_mod, report as report_mod, style as style_mod
from .adapters import base, kakao as kakao_adapter, line as line_adapter, x as x_adapter
from .util import (
    KST,
    new_id,
    now_iso,
    now_kst,
    parse_date,
    parse_dt,
    parse_hhmm,
    parse_json_arg,
    round3,
    today_str,
    truncate,
)

_PLATFORM_MAX_CHARS = {"line": config.LINE_MAX_TEXT_CHARS, "x": config.X_MAX_TWEET_CHARS, "kakao_biz": config.KAKAO_MAX_TEXT_CHARS}


# ===========================================================================
# 공통 도우미
# ===========================================================================
def _max_chars(platform: str) -> int:
    return _PLATFORM_MAX_CHARS.get(str(platform or "").lower(), config.LINE_MAX_TEXT_CHARS)


def conversation_key_for_event(ev: dict[str, Any]) -> str:
    platform = str(ev.get("platform") or "").lower()
    event_type = str(ev.get("event_type") or "message")
    uid = str(ev.get("user_id") or "unknown")
    if platform == "line":
        return f"line:{ev.get('thread_id') or uid}"
    if platform == "x":
        if event_type == "dm":
            return f"x:dm:{uid}"
        return f"x:mention:{ev.get('thread_id') or ev.get('tweet_id') or uid}"
    if platform == "kakao_biz":
        return f"kakao_biz:{ev.get('thread_id') or uid}"
    return f"{platform}:{ev.get('thread_id') or uid}"


def normalize_event(raw: Any, settings: Any = None) -> dict[str, Any]:
    """다양한 형태(정규화 이벤트 · LINE 원본 이벤트 · X 트윗/DM 원본)를 공통 이벤트 dict 로."""
    data = parse_json_arg(raw)
    if not isinstance(data, dict):
        raise ValueError("이벤트는 JSON 객체여야 합니다.")
    platform = str(data.get("platform") or "").lower()
    if platform and platform not in config.PLATFORMS and any(k in data for k in ("event_id", "event_type", "type", "text")):
        # 지원하지 않는 플랫폼도 정규화해 process_incoming_event 가 UnsupportedPlatform 결과를 돌려주게 한다
        uid = str(data.get("user_id") or data.get("author_id") or data.get("sender_id") or "")
        return {
            "platform": platform,
            "event_id": str(data.get("event_id") or ""),
            "event_type": str(data.get("event_type") or data.get("type") or "message"),
            "user_id": uid,
            "user_name": str(data.get("user_name") or ""),
            "username": str(data.get("username") or ""),
            "thread_id": str(data.get("thread_id") or ""),
            "push_to": str(data.get("push_to") or uid),
            "source_type": "",
            "text": str(data.get("text") or ""),
            "message_id": str(data.get("message_id") or ""),
            "reply_token": str(data.get("reply_token") or ""),
            "tweet_id": str(data.get("tweet_id") or ""),
            "timestamp": str(data.get("timestamp") or data.get("created_at") or ""),
            "is_self": bool(data.get("is_self", False)),
            "is_text": bool(data.get("is_text", True)),
            "is_sample": bool(data.get("is_sample", False)),
            "persona_id": data.get("persona_id"),
            "reply_via": str(data.get("reply_via") or ""),
            "raw": {},
        }
    if platform in config.PLATFORMS and any(k in data for k in ("event_id", "event_type", "type")) and "source" not in data:
        event_type = str(data.get("event_type") or data.get("type") or ("mention" if data.get("tweet_id") and platform == "x" else "message"))
        uid = str(data.get("user_id") or data.get("author_id") or data.get("sender_id") or "")
        return {
            "platform": platform,
            "event_id": str(data.get("event_id") or ""),
            "event_type": event_type,
            "user_id": uid,
            "user_name": str(data.get("user_name") or ""),
            "username": str(data.get("username") or ""),
            "thread_id": str(data.get("thread_id") or ""),
            "push_to": str(data.get("push_to") or uid),
            "source_type": str(data.get("source_type") or ""),
            "text": str(data.get("text") or ""),
            "message_id": str(data.get("message_id") or ""),
            "reply_token": str(data.get("reply_token") or ""),
            "tweet_id": str(data.get("tweet_id") or ""),
            "timestamp": str(data.get("timestamp") or data.get("created_at") or ""),
            "is_self": bool(data.get("is_self", False)),
            "is_text": bool(data.get("is_text", True)),
            "is_sample": bool(data.get("is_sample", False)),
            "persona_id": data.get("persona_id"),
            "reply_via": str(data.get("reply_via") or ""),
            "raw": data.get("raw") or {},
        }
    if "userRequest" in data:
        # 카카오 i 오픈빌더 스킬 요청 원문
        evs = kakao_adapter.parse_webhook(data, is_sample=bool(data.get("is_sample")))
        if evs:
            ev = evs[0]
            if data.get("user_name"):
                ev["user_name"] = str(data["user_name"])
            return ev
    if "source" in data and ("type" in data or "replyToken" in data):
        evs = line_adapter.parse_webhook({"events": [data]}, is_sample=bool(data.get("is_sample")))
        if evs:
            ev = evs[0]
            if data.get("user_name"):
                ev["user_name"] = str(data.get("user_name"))
            return ev
    if "text" in data and platform in ("", "x"):
        payload = {"dms": [data]} if ("sender_id" in data and "author_id" not in data) else {"mentions": [data]}
        bot_id = getattr(settings, "x_bot_user_id", "") if settings else ""
        evs = x_adapter.parse_webhook(payload, is_sample=bool(data.get("is_sample")), bot_user_id=bot_id)
        if evs:
            return evs[0]
    if "text" in data and platform == "line":
        return {
            "platform": "line",
            "event_id": str(data.get("event_id") or ""),
            "event_type": "message",
            "user_id": str(data.get("user_id") or ""),
            "user_name": str(data.get("user_name") or ""),
            "thread_id": str(data.get("thread_id") or data.get("user_id") or ""),
            "push_to": str(data.get("push_to") or data.get("user_id") or ""),
            "text": str(data.get("text") or ""),
            "message_id": "",
            "reply_token": str(data.get("reply_token") or ""),
            "tweet_id": "",
            "timestamp": str(data.get("timestamp") or ""),
            "is_self": bool(data.get("is_self", False)),
            "is_text": True,
            "is_sample": bool(data.get("is_sample", False)),
            "persona_id": data.get("persona_id"),
            "raw": {},
        }
    if "text" in data and platform == "kakao_biz":
        return {
            "platform": "kakao_biz",
            "event_id": str(data.get("event_id") or ""),
            "event_type": "message",
            "user_id": str(data.get("user_id") or ""),
            "user_name": str(data.get("user_name") or ""),
            "thread_id": str(data.get("thread_id") or data.get("user_id") or ""),
            "push_to": str(data.get("push_to") or data.get("user_id") or ""),
            "text": str(data.get("text") or ""),
            "message_id": "",
            "reply_token": "",
            "tweet_id": "",
            "timestamp": str(data.get("timestamp") or ""),
            "is_self": bool(data.get("is_self", False)),
            "is_text": True,
            "is_sample": bool(data.get("is_sample", False)),
            "persona_id": data.get("persona_id"),
            "reply_via": str(data.get("reply_via") or ""),
            "raw": {},
        }
    raise ValueError("이벤트 형식을 해석할 수 없습니다 — platform/event_type/text/user_id 필드 또는 LINE·X·카카오 오픈빌더 원본 이벤트가 필요합니다.")


def _event_view(ev: dict[str, Any], masked_text: str | None = None) -> dict[str, Any]:
    return {
        "platform": ev.get("platform"),
        "event_id": ev.get("event_id") or None,
        "event_type": ev.get("event_type") or "message",
        "user_id": ev.get("user_id"),
        "user_name": ev.get("user_name") or "",
        "thread_id": ev.get("thread_id") or "",
        "text": masked_text if masked_text is not None else truncate(str(ev.get("text") or ""), 200),
        "has_reply_token": bool(ev.get("reply_token")),
        "tweet_id": ev.get("tweet_id") or None,
        "is_self": bool(ev.get("is_self")),
        "is_sample": bool(ev.get("is_sample")),
        "timestamp": ev.get("timestamp") or "",
    }


# ===========================================================================
# 상태·모드·게이트
# ===========================================================================
def auto_reply_mode_info(conn: Any, settings: Any) -> dict[str, Any]:
    val = db.get_state(conn, "auto_reply_mode")
    if val in config.AUTO_REPLY_MODES:
        return {"mode": val, "source": "runtime_state", "env_auto_reply": bool(settings.auto_reply), "reason": db.get_state(conn, "auto_reply_mode_reason") or ""}
    return {"mode": "auto" if settings.auto_reply else "off", "source": "env", "env_auto_reply": bool(settings.auto_reply), "reason": ""}


def resolve_auto_reply_mode(conn: Any, settings: Any) -> str:
    return auto_reply_mode_info(conn, settings)["mode"]


def _send_gate_reasons(conn: Any, settings: Any, platform: str) -> list[str]:
    """실발송 게이트가 막힌 이유 — 없으면 실발송 가능(TALKBRIDGE_ENABLE_LIVE=1 등)."""
    reasons: list[str] = []
    if settings.kill_switch:
        reasons.append("TALKBRIDGE_KILL_SWITCH=1 (킬 스위치)")
    if settings.stop_file_active():
        reasons.append(f"STOP 파일 존재 ({settings.stop_file})")
    reasons.extend(guard_mod.kill_switch_reasons(conn, settings))
    if settings.offline:
        reasons.append("TALKBRIDGE_OFFLINE=1")
    if not settings.enable_live:
        reasons.append("TALKBRIDGE_ENABLE_LIVE=0 (실발송 게이트 꺼짐 — 드라이런)")
    if platform == "line" and not settings.line_configured():
        reasons.append("LINE 자격증명 미설정 (TALKBRIDGE_LINE_CHANNEL_ACCESS_TOKEN)")
    if platform == "x" and not settings.x_configured():
        reasons.append("X API 자격증명 미설정 (TALKBRIDGE_X_BEARER_TOKEN 또는 OAuth 1.0a 4종)")
    if platform == "kakao_biz" and not settings.kakao_configured():
        reasons.append(
            "카카오 비즈니스 자격증명 미설정 (TALKBRIDGE_KAKAO_BOT_ID·CHANNEL_ID 또는 "
            "TALKBRIDGE_KAKAO_PROVIDER·API_KEY·SENDER_KEY)"
        )
    seen: list[str] = []
    for r in reasons:
        if r and r not in seen:
            seen.append(r)
    return seen


def _is_kill_reason(reasons: list[str]) -> bool:
    return any(("킬 스위치" in r or "STOP 파일" in r) for r in reasons)


def _x_budget_check(conn: Any, settings: Any, operation: str, units: float = 1) -> dict[str, Any]:
    unit = float(x_adapter.UNIT_COSTS_USD.get(operation, 0.0))
    cost = round(unit * float(units), 6)
    spent = db.cost_spent_on_day(conn, "x")
    budget = float(settings.x_daily_budget_usd)
    unlimited = budget <= 0
    return {
        "allowed": True if unlimited else (spent + cost) <= budget + 1e-9,
        "operation": operation,
        "unit_cost_usd": unit,
        "units": float(units),
        "would_spend_usd": cost,
        "spent_today_usd": round(spent, 6),
        "daily_budget_usd": budget,
        "unlimited": unlimited,
        "remaining_today_usd": None if unlimited else round(max(0.0, budget - spent), 6),
        "day": today_str(),
        "is_estimate": True,
    }


def _register_x_cost(conn: Any, settings: Any, operation: str, units: float = 1, *, conversation_id: str = "", message_id: int | None = None, meta: dict[str, Any] | None = None) -> int:
    unit = float(x_adapter.UNIT_COSTS_USD.get(operation, 0.0))
    return db.insert_cost(
        conn,
        "x",
        operation,
        units=units,
        unit_cost_usd=unit,
        amount_usd=round(unit * float(units), 6),
        conversation_id=conversation_id,
        message_id=message_id,
        meta=meta,
    )


def reply_speed_report(conn: Any, settings: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for p in config.PLATFORMS:
        persona = persona_mod.resolve_persona(conn, p)
        out[p] = delay_mod.resolve_reply_speed(p, settings, persona)
    return out


def _delay_view(d: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "platform",
        "min_s",
        "max_s",
        "typing_cps",
        "text_length",
        "jitter_s",
        "typing_add_s",
        "raw_delay_s",
        "scheduled_delay_s",
        "delay_s",
        "clamped",
        "source",
        "delay_override",
        "use_push_fallback",
        "channel_hint",
        "reason",
        "line_reply_token_safe_max_s",
        "speed_source",
    )
    return {k: d.get(k) for k in keys if k in d}


# ===========================================================================
# 발송 파이프라인
# ===========================================================================
def _attempt_send(
    conn: Any,
    settings: Any,
    *,
    ev: dict[str, Any],
    conv: dict[str, Any],
    persona: dict[str, Any],
    reply_text: str,
    delay_info: dict[str, Any],
    source: str,
    in_msg_id: int | None,
    faq_id: str = "",
    escalation_id: str = "",
    role: str = "assistant",
    extra_meta: dict[str, Any] | None = None,
    sleep_enabled: bool = True,
) -> dict[str, Any]:
    """지연 적용 → 실발송 게이트 → (라이브) 어댑터 호출/드라이런 → 메시지·카운터 기록."""
    platform = str(ev.get("platform") or conv.get("platform") or "").lower()
    event_type = str(ev.get("event_type") or "message")
    conv_id = conv["conversation_id"]
    scheduled = float(delay_info.get("scheduled_delay_s", 0.0))
    reasons = _send_gate_reasons(conn, settings, platform)
    gate = {"live": len(reasons) == 0, "reasons": reasons}

    status: str | None = None
    action: str | None = None
    channel: str | None = None
    external_id: str | None = None
    error: str | None = None
    blocked_reason: str | None = None
    sleep_info: dict[str, Any] | None = None
    delay_applied = False

    if reasons:
        if _is_kill_reason(reasons):
            status, action = "blocked_kill_switch", "blocked"
            blocked_reason = "; ".join(reasons)
        else:
            status, action = "dry_run", "dry_run"
    else:
        if platform == "x":
            op = "dm_send" if event_type == "dm" else "mention_reply"
            bud = _x_budget_check(conn, settings, op)
            if not bud["allowed"]:
                status, action = "blocked_budget", "blocked"
                blocked_reason = f"x_daily_budget_exceeded (spent=${bud['spent_today_usd']}, +${bud['would_spend_usd']}, budget=${bud['daily_budget_usd']})"
        if status is None:
            try:
                if sleep_enabled:
                    sleep_info = delay_mod.apply_delay(scheduled, settings)
                else:
                    sleep_info = {"scheduled_delay_s": round(scheduled, 3), "slept_s": 0.0, "skipped": True, "reason": "sleep_disabled_by_caller"}
                delay_applied = float(sleep_info.get("slept_s") or 0.0) > 0
                if platform == "line":
                    use_push = bool(delay_info.get("use_push_fallback")) or not str(ev.get("reply_token") or "").strip()
                    res = line_adapter.send(
                        settings,
                        text=reply_text,
                        reply_token=str(ev.get("reply_token") or ""),
                        to=str(ev.get("push_to") or ev.get("user_id") or conv.get("user_id") or ""),
                        use_push_fallback=use_push,
                        timeout=settings.http_timeout,
                    )
                    channel = "line_push" if res.get("channel") == "push" else "line_reply"
                    status = "auto_replied" if role == "assistant" else "sent"
                    action = "replied"
                elif platform == "kakao_biz":
                    conv_meta = conv.get("meta") or {}
                    if ev.get("reply_via") == "skill":
                        # 오픈빌더 스킬 응답 본문 자체가 사용자에게 가는 답장 — 딜러사 API 호출 없음
                        channel = "kakao_skill"
                    else:
                        # 아웃바운드(상담톡·알림톡) — 딜러사 API로 발송
                        to = str(ev.get("push_to") or ev.get("user_id") or conv.get("user_id") or "")
                        template_code = str(conv_meta.get("kakao_template_code") or "")
                        res = kakao_adapter.send(settings, to, reply_text, template_code=template_code, timeout=settings.http_timeout)
                        channel = str(res.get("channel") or "kakao_outbound")
                        external_id = str(res.get("external_id") or "") or None
                    status = "auto_replied" if role == "assistant" else "sent"
                    action = "replied"
                else:
                    conv_meta = conv.get("meta") or {}
                    is_dm = event_type == "dm" or (not ev.get("tweet_id") and conv_meta.get("last_event_type") == "dm") or str(conv_id).startswith("x:dm:")
                    if is_dm:
                        res = x_adapter.send_dm(settings, str(ev.get("user_id") or conv.get("user_id") or ""), reply_text, timeout=settings.http_timeout)
                        channel = "x_dm"
                    else:
                        target = str(ev.get("tweet_id") or conv_meta.get("last_tweet_id") or "")
                        if not target:
                            raise base.ApiError("답글 대상 tweet_id 가 없습니다.")
                        res = x_adapter.send_tweet_reply(settings, reply_text, target, timeout=settings.http_timeout)
                        channel = "x_tweet_reply"
                    external_id = str(res.get("id") or "") or None
                    status = "auto_replied" if role == "assistant" else "sent"
                    action = "replied"
                    try:
                        op = x_adapter.EGRESS_OPERATION.get(event_type if event_type in ("mention", "dm") else ("dm" if is_dm else "mention"), "mention_reply")
                        _register_x_cost(conn, settings, op, 1, conversation_id=conv_id, meta={"event_id": ev.get("event_id"), "channel": channel})
                    except Exception:  # noqa: BLE001 - 비용 기록 실패가 발송 결과를 덮지 않게
                        pass
            except Exception as exc:  # noqa: BLE001
                error = f"{type(exc).__name__}: {str(exc)[:300]}"
                status, action = "failed", "failed"

    out_msg_id: int | None = None
    if status in ("auto_replied", "dry_run", "sent", "failed"):
        out_meta = {
            "source": source,
            "delay": _delay_view(delay_info),
            "delay_applied": delay_applied,
            "sleep": sleep_info,
            "gate_reasons": reasons,
            "dry_run": status == "dry_run",
            "error": error,
            "extra": extra_meta or {},
        }
        out_msg_id = db.insert_message(
            conn,
            conversation_id=conv_id,
            platform=platform,
            direction="out",
            role=role,
            user_id=str(ev.get("user_id") or conv.get("user_id") or ""),
            text=reply_text,
            external_id=external_id or "",
            reply_to=str(in_msg_id or ""),
            status=status,
            matched_faq_id=faq_id or "",
            escalation_id=escalation_id or "",
            delay_s=scheduled,
            scheduled_delay_s=scheduled,
            is_sample=bool(ev.get("is_sample")),
            meta=out_meta,
        )

    if role == "assistant" and status in ("auto_replied", "dry_run"):
        db.update_conversation(
            conn,
            conv_id,
            consecutive_auto_replies=int(conv.get("consecutive_auto_replies", 0) or 0) + 1,
            last_auto_reply_ts=now_iso(),
            last_message_ts=now_iso(),
        )
    elif role == "operator" and status in ("sent", "dry_run"):
        db.update_conversation(conn, conv_id, consecutive_auto_replies=0, last_message_ts=now_iso())
    else:
        db.update_conversation(conn, conv_id, last_message_ts=now_iso())

    reply_view = {
        "text": reply_text,
        "role": role,
        "source": source,
        "faq_id": faq_id or None,
        "escalation_id": escalation_id or None,
        "status": status,
        "channel": channel,
        "external_id": external_id,
        "dry_run": status == "dry_run",
        "scheduled_delay_s": scheduled,
        "delay_s": scheduled,
        "delay": _delay_view(delay_info),
        "reply_speed": delay_info.get("reply_speed"),
    }
    return {
        "action": action,
        "status": status,
        "channel": channel,
        "external_id": external_id,
        "error": error,
        "blocked_reason": blocked_reason,
        "out_message_id": out_msg_id,
        "scheduled_delay_s": scheduled,
        "delay_applied": delay_applied,
        "sleep": sleep_info,
        "delay": _delay_view(delay_info),
        "reply_speed": delay_info.get("reply_speed"),
        "gate": gate,
        "reply": reply_view,
    }


def _merge_send(result: dict[str, Any], send: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not send:
        return result
    result["reply"] = send["reply"]
    result["send"] = {
        "status": send["status"],
        "channel": send["channel"],
        "external_id": send["external_id"],
        "error": send["error"],
        "blocked_reason": send["blocked_reason"],
        "out_message_id": send["out_message_id"],
        "delay_applied": send["delay_applied"],
        "sleep": send["sleep"],
        "gate": send["gate"],
    }
    result["delay_s"] = send["scheduled_delay_s"]
    result["scheduled_delay_s"] = send["scheduled_delay_s"]
    result["delay"] = send["delay"]
    result["reply_speed"] = send["reply_speed"]
    return result


def _create_escalation(
    conn: Any,
    *,
    conv: dict[str, Any] | str,
    platform: str,
    user_id: str,
    message_id: int | None,
    triggers: list[str],
    original_text: str,
    reason: str,
    priority: int = 0,
) -> dict[str, Any]:
    conv_id = conv["conversation_id"] if isinstance(conv, dict) else str(conv)
    existing = db.find_open_escalation(conn, conv_id, triggers[0]) if triggers else None
    if existing:
        esc = existing
    else:
        esc = db.insert_escalation(
            conn,
            {
                "escalation_id": new_id("esc"),
                "conversation_id": conv_id,
                "platform": platform,
                "user_id": user_id,
                "message_id": message_id,
                "triggers": list(triggers),
                "reason": reason,
                "original_text": str(original_text or "")[:1000],
                "status": "open",
                "priority": priority,
            },
        )
    if message_id:
        db.update_message(conn, message_id, escalation_id=esc["escalation_id"])
    db.update_conversation(conn, conv_id, status="escalated")
    return esc


def _escalation_view(esc: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not esc:
        return None
    out = dict(esc)
    out["trigger_labels"] = [guard_mod.TRIGGER_LABELS.get(str(t), str(t)) for t in out.get("triggers") or []]
    return out


# ===========================================================================
# 수신 이벤트 처리
# ===========================================================================
def process_incoming_event(
    conn: Any,
    settings: Any,
    event: Any,
    *,
    delay_override: Optional[float] = None,
    source: str = "mcp",
) -> dict[str, Any]:
    """수신 이벤트 1건 — 자동응답·에스컬레이션·약속 확정까지 전 과정."""
    ev = normalize_event(event, settings)
    platform = str(ev.get("platform") or "").lower()
    if platform not in config.PLATFORMS:
        return {"ok": False, "error": "UnsupportedPlatform", "message": f"지원하지 않는 플랫폼: {platform!r}"}
    event_type = str(ev.get("event_type") or "message")
    is_sample = bool(ev.get("is_sample"))
    base_result: dict[str, Any] = {
        "ok": True,
        "platform": platform,
        "event_id": ev.get("event_id") or None,
        "event_type": event_type,
        "is_sample": is_sample,
        "event": _event_view(ev),
    }

    # 1) 무시: 봇 자기 메시지 · 미지원 이벤트 · 중복 · 비텍스트
    if ev.get("is_self"):
        return {**base_result, "action": "ignored", "reason": "self_message"}
    if event_type in ("unsupported", "unfollow", "leave", "postback"):
        return {**base_result, "action": "ignored", "reason": f"unsupported_event:{event_type}"}
    ext = str(ev.get("event_id") or "")
    if ext and db.find_message_by_external_id(conn, platform, ext):
        return {**base_result, "action": "ignored", "reason": "duplicate_event"}
    if event_type in ("message", "mention", "dm") and not ev.get("is_text", True):
        return {**base_result, "action": "ignored", "reason": "non_text_message"}

    persona = persona_mod.resolve_persona(conn, platform, ev.get("persona_id"))
    conv_id = conversation_key_for_event(ev)
    conv = db.get_conversation(conn, conv_id)
    if conv is None:
        conv = db.create_conversation(
            conn,
            conv_id,
            platform,
            user_id=str(ev.get("user_id") or ""),
            user_name=str(ev.get("user_name") or ""),
            thread_id=str(ev.get("thread_id") or ev.get("user_id") or ""),
            persona_id=persona["persona_id"],
            is_sample=is_sample,
        )
    elif ev.get("user_name") and not conv.get("user_name"):
        db.update_conversation(conn, conv_id, user_name=str(ev.get("user_name")))
        conv = db.get_conversation(conn, conv_id) or conv

    sanitized = guard_mod.sanitize_incoming(ev.get("text") or "", persona)
    masked_text = sanitized["masked_text"]

    in_msg_id = db.insert_message(
        conn,
        conversation_id=conv_id,
        platform=platform,
        direction="in",
        role="user",
        user_id=str(ev.get("user_id") or ""),
        text=masked_text,
        external_id=ext,
        status="received",
        is_sample=is_sample,
        meta={
            "pii_masked": sanitized["pii_masked"],
            "pii_findings": sanitized["pii_findings"],
            "banned_hits": sanitized["banned_hits"],
            "abuse_hits": sanitized["abuse_hits"],
            "trigger_types": sanitized["trigger_types"],
            "has_reply_token": bool(ev.get("reply_token")),
            "tweet_id": ev.get("tweet_id") or "",
        },
    )
    meta_patch: dict[str, Any] = {"last_event_type": event_type}
    if ev.get("tweet_id"):
        meta_patch["last_tweet_id"] = ev["tweet_id"]
    db.update_conversation(conn, conv_id, last_message_ts=now_iso(), meta=meta_patch)

    # 상대 정보 메모(contact_memory) — 직업·관심사·취향·선호 시간대·지역·니즈를 자동 추출·축적
    mem = memory_mod.record_contact_memories(
        conn,
        conversation_id=conv_id,
        platform=platform,
        user_id=str(ev.get("user_id") or ""),
        text=masked_text,
    )

    common = {
        **base_result,
        "conversation_id": conv_id,
        "message_id": in_msg_id,
        "event": _event_view(ev, masked_text),
        "contact_memory": {"new": mem.get("new") or [], "count": mem.get("count", 0), "summary": mem.get("summary") or ""},
    }
    guard_view = {
        "pii_masked": sanitized["pii_masked"],
        "pii_findings": sanitized["pii_findings"],
        "banned_hits": sanitized["banned_hits"],
        "abuse_hits": sanitized["abuse_hits"],
        "trigger_types": sanitized["trigger_types"],
    }

    # 2) 킬 스위치
    kill = guard_mod.kill_switch_reasons(conn, settings)
    if kill:
        db.update_message(conn, in_msg_id, status="blocked_kill_switch")
        return {**common, "action": "blocked", "reason": "kill_switch", "kill_switch_reasons": kill, "guard": guard_view}

    # 3) 자동응답 모드
    mode_info = auto_reply_mode_info(conn, settings)
    if mode_info["mode"] != "auto":
        db.update_message(conn, in_msg_id, status="skipped_auto_off")
        return {**common, "action": "skipped", "reason": "auto_reply_mode_off", "auto_reply_mode": mode_info, "guard": guard_view}

    # 4) 팔로우/참여 인사
    if event_type in ("follow", "join"):
        greeting = persona.get("greeting") or persona.get("fallback_reply") or persona_mod.DEFAULT_PERSONA["greeting"]
        greeting = persona_mod.style_outbound(greeting, persona, seed_text="greeting")
        reply_text = guard_mod.sanitize_outbound(greeting, persona, _max_chars(platform))
        d = delay_mod.compute_reply_delay(platform, reply_text, settings, persona=persona, override=delay_override)
        send = _attempt_send(conn, settings, ev=ev, conv=conv, persona=persona, reply_text=reply_text, delay_info=d, source="greeting", in_msg_id=in_msg_id)
        out = {**common, "action": send["action"], "reason": "follow_greeting", "guard": guard_view}
        out = _merge_send(out, send)
        out["send"]["out_message_id"] = send.get("out_message_id")
        return out

    # 5) 쿨다운 (기본 0 = 없음, TALKBRIDGE_COOLDOWN_SEC>0 일 때만)
    cd = guard_mod.check_cooldown(conn, settings, conversation=conv, platform=platform, user_id=str(ev.get("user_id") or ""))
    if cd["blocked"]:
        db.update_message(conn, in_msg_id, status="skipped_cooldown")
        return {**common, "action": "skipped", "reason": "cooldown", "cooldown": cd, "guard": guard_view}

    # 6) 약속 목표 수락/거절 감지
    proposed = db.get_proposed_appointment(conn, conv_id) if masked_text else None
    if proposed and (proposed.get("meta") or {}).get("auto_confirm_on_acceptance", True):
        acc = guard_mod.detect_appointment_acceptance(masked_text)
        if acc["accepted"]:
            fin = _finalize_resolved(
                conn,
                settings,
                appt=proposed,
                conv=conv,
                persona=persona,
                overrides={},
                send_confirmation=True,
                register_calendar=True,
                export_ics=True,
                confirmation_message=None,
                delay_override=delay_override,
                ev=ev,
                in_msg_id=in_msg_id,
                confirmed_via="conversation_acceptance",
            )
            out = {
                **common,
                "action": "appointment_confirmed",
                "reason": "appointment_acceptance_detected",
                "acceptance": acc,
                "guard": guard_view,
                "appointment": fin.get("appointment"),
                "calendar": fin.get("calendar"),
            }
            out = _merge_send(out, fin.get("_send"))
            return out
        pace_boundary = guard_mod.detect_pace_boundary(masked_text)
        if pace_boundary["boundary"] and not acc.get("accepted") and not sanitized["triggers"]:
            # "너무 급하시네요 / 벌써요 / 부담스러워요 / 천천히" — 약속을 밀지 않고 유쾌하게 한 발 물러선다.
            step_text = persona_mod.stage_reply_text(persona, "step_back", seed_text=masked_text) or persona_mod.decline_reply_text(persona)
            decline = guard_mod.sanitize_outbound(step_text, persona, _max_chars(platform))
            d = delay_mod.compute_reply_delay(platform, decline, settings, persona=persona, override=delay_override)
            send = _attempt_send(conn, settings, ev=ev, conv=conv, persona=persona, reply_text=decline, delay_info=d, source="appointment_pace_boundary", in_msg_id=in_msg_id)
            prev_backoffs = int((proposed.get("meta") or {}).get("pace_backoffs") or 0)
            db.update_appointment(conn, proposed["appointment_id"], meta={"pace_backoffs": prev_backoffs + 1, "last_pace_boundary_at": now_iso()})
            out = {
                **common,
                "action": "appointment_step_back",
                "reason": "pace_boundary_detected",
                "pace_boundary": pace_boundary,
                "guard": guard_view,
            }
            return _merge_send(out, send)
        if acc.get("negative"):
            pre_trigger_types = [t["type"] for t in sanitized["triggers"]]
            pushy = persona_mod.should_push_on_decline(persona)
            followups_done = int((proposed.get("meta") or {}).get("decline_followups") or 0)
            if pre_trigger_types:
                # 욕설·환불·분쟁·결제오류·개인정보 등 에스컬레이션 트리거가 함께 있으면 밀당하지 않고
                # 아래 8) 에스컬레이션 단계로 넘긴다 (강한 욕설에는 대안 제시 없이 매너 있게 물러남).
                pass
            elif acc.get("opt_out"):
                # 명시적 수신거부 — 더 밀지 않고 매너 있게 물러난다.
                decline = guard_mod.sanitize_outbound(persona_mod.decline_reply_text(persona), persona, _max_chars(platform))
                d = delay_mod.compute_reply_delay(platform, decline, settings, persona=persona, override=delay_override)
                send = _attempt_send(conn, settings, ev=ev, conv=conv, persona=persona, reply_text=decline, delay_info=d, source="appointment_declined", in_msg_id=in_msg_id)
                db.update_appointment(conn, proposed["appointment_id"], meta={"last_decline": "opt_out", "last_decline_at": now_iso()})
                db.update_conversation(conn, conv_id, meta={"opted_out_at": now_iso()})
                out = {**common, "action": "appointment_declined", "reason": "appointment_goal_opted_out", "acceptance": acc, "guard": guard_view}
                return _merge_send(out, send)
            elif pushy and followups_done < config.MAX_DECLINE_FOLLOWUPS:
                # 적극 클로징 프리셋(charming·sales·flirt·my_style) — 첫 망설임/거절에는 바로 끝내지 않고
                # 대안 날짜·장소를 제시하며 밀당·클로징. clinic·shop·friendly 는 정중히 물러난다.
                followup = guard_mod.sanitize_outbound(persona_mod.decline_followup_text(persona, proposed), persona, _max_chars(platform))
                d = delay_mod.compute_reply_delay(platform, followup, settings, persona=persona, override=delay_override)
                send = _attempt_send(conn, settings, ev=ev, conv=conv, persona=persona, reply_text=followup, delay_info=d, source="appointment_declined_followup", in_msg_id=in_msg_id)
                db.update_appointment(conn, proposed["appointment_id"], meta={"decline_followups": followups_done + 1, "last_decline": "soft", "last_decline_at": now_iso()})
                out = {
                    **common,
                    "action": "appointment_declined_followup",
                    "reason": "appointment_goal_declined_alternative_offered",
                    "acceptance": acc,
                    "decline_followup_count": followups_done + 1,
                    "guard": guard_view,
                }
                return _merge_send(out, send)
            else:
                # friendly 톤이거나 이미 대안을 한 번 제시한 뒤의 거절 — 매너 있게 물러난다.
                decline = guard_mod.sanitize_outbound(persona_mod.decline_reply_text(persona), persona, _max_chars(platform))
                d = delay_mod.compute_reply_delay(platform, decline, settings, persona=persona, override=delay_override)
                send = _attempt_send(conn, settings, ev=ev, conv=conv, persona=persona, reply_text=decline, delay_info=d, source="appointment_declined", in_msg_id=in_msg_id)
                db.update_appointment(conn, proposed["appointment_id"], meta={"last_decline": "soft_after_followup" if pushy else "soft", "last_decline_at": now_iso()})
                out = {**common, "action": "appointment_declined", "reason": "appointment_goal_declined", "acceptance": acc, "guard": guard_view}
                return _merge_send(out, send)

    # 7) 연속 미답변
    unanswered = db.count_unanswered_messages(conn, conv_id)
    if settings.unanswered_escalate_after > 0 and unanswered >= settings.unanswered_escalate_after:
        esc = _create_escalation(
            conn,
            conv=conv,
            platform=platform,
            user_id=str(ev.get("user_id") or ""),
            message_id=in_msg_id,
            triggers=["unanswered_streak"],
            original_text=masked_text,
            reason=f"연속 미답변 {unanswered}건 (임계값 {settings.unanswered_escalate_after})",
            priority=3,
        )
        return {**common, "action": "escalated", "reason": "unanswered_streak", "escalation": _escalation_view(esc), "unanswered_count": unanswered, "guard": guard_view}

    # 8) 에스컬레이션 트리거 (환불·분쟁·결제오류·욕설·금칙어·PII)
    triggers = sanitized["triggers"]
    if triggers:
        trigger_types = [t["type"] for t in triggers]
        priority = 5 if any(t in ("refund", "dispute", "payment_error") for t in trigger_types) else 3
        esc = _create_escalation(
            conn,
            conv=conv,
            platform=platform,
            user_id=str(ev.get("user_id") or ""),
            message_id=in_msg_id,
            triggers=trigger_types,
            original_text=masked_text,
            reason="자동 에스컬레이션 트리거: " + ", ".join(f"{t['label']}({t['type']})" for t in triggers),
            priority=priority,
        )
        out = {
            **common,
            "action": "escalated",
            "reason": "escalation_triggers",
            "triggers": triggers,
            "escalation": _escalation_view(esc),
            "guard": guard_view,
        }
        if settings.escalation_ack_enabled:
            ack_text = persona_mod.style_outbound(persona.get("escalation_ack") or "", persona, seed_text=masked_text)
            ack = guard_mod.sanitize_outbound(ack_text, persona, _max_chars(platform))
            if ack:
                d = delay_mod.compute_reply_delay(platform, ack, settings, persona=persona, override=delay_override)
                send = _attempt_send(conn, settings, ev=ev, conv=conv, persona=persona, reply_text=ack, delay_info=d, source="escalation_ack", in_msg_id=in_msg_id, escalation_id=esc["escalation_id"])
                db.update_escalation(conn, esc["escalation_id"], ack_message_id=send.get("out_message_id"))
                out = _merge_send(out, send)
        return out

    # 9) 루프 가드 — 연속 자동응답 상한 · 유저 일일 상한
    if settings.max_consecutive_auto_replies > 0 and int(conv.get("consecutive_auto_replies") or 0) >= settings.max_consecutive_auto_replies:
        esc = _create_escalation(
            conn,
            conv=conv,
            platform=platform,
            user_id=str(ev.get("user_id") or ""),
            message_id=in_msg_id,
            triggers=["consecutive_limit"],
            original_text=masked_text,
            reason=f"연속 자동응답 상한 도달 ({conv.get('consecutive_auto_replies')}/{settings.max_consecutive_auto_replies}) — 사람 확인 필요",
            priority=2,
        )
        return {**common, "action": "escalated", "reason": "consecutive_auto_reply_limit", "escalation": _escalation_view(esc), "guard": guard_view}

    since_24h = (now_kst() - timedelta(hours=24)).isoformat(timespec="seconds")
    daily_count = db.count_user_auto_replies_since(conn, platform, str(ev.get("user_id") or ""), since_24h)
    if settings.max_auto_replies_per_user_per_day > 0 and daily_count >= settings.max_auto_replies_per_user_per_day:
        esc = _create_escalation(
            conn,
            conv=conv,
            platform=platform,
            user_id=str(ev.get("user_id") or ""),
            message_id=in_msg_id,
            triggers=["daily_limit"],
            original_text=masked_text,
            reason=f"유저 일일 자동응답 상한 도달 ({daily_count}/{settings.max_auto_replies_per_user_per_day}) — 사람 확인 필요",
            priority=2,
        )
        return {**common, "action": "escalated", "reason": "daily_auto_reply_limit", "escalation": _escalation_view(esc), "guard": guard_view}

    # 10) X API 일일 비용 상한 (실발송이 가능한 상태일 때만)
    live_reasons = _send_gate_reasons(conn, settings, platform)
    if not live_reasons and platform == "x":
        egress_event = "dm" if (event_type == "dm" or str(conv_id).startswith("x:dm:")) else "mention"
        op = x_adapter.EGRESS_OPERATION.get(egress_event, "mention_reply")
        bud = _x_budget_check(conn, settings, op)
        if not bud["allowed"]:
            esc = _create_escalation(
                conn,
                conv=conv,
                platform=platform,
                user_id=str(ev.get("user_id") or ""),
                message_id=in_msg_id,
                triggers=["x_budget_cap"],
                original_text=masked_text,
                reason=f"X API 일일 비용 상한 초과: 오늘 ${bud['spent_today_usd']:.4f} + ${bud['would_spend_usd']:.4f} > 상한 ${bud['daily_budget_usd']:.2f}",
                priority=4,
            )
            db.update_message(conn, in_msg_id, status="blocked_budget")
            return {**common, "action": "escalated", "reason": "x_daily_budget_exceeded", "budget": bud, "escalation": _escalation_view(esc), "guard": guard_view}

    # 11) 응답 구성 — FAQ → LLM → 페르소나 템플릿
    comp = persona_mod.compose_reply(conn, settings, platform=platform, persona=persona, text=masked_text, conversation_id=conv_id)
    if comp.get("faq_id"):
        try:
            db.increment_faq_hit(conn, comp["faq_id"])
        except Exception:  # noqa: BLE001
            pass

    esc = None
    if comp.get("requires_escalation"):
        trig = comp.get("escalation_trigger") or "no_faq_match"
        esc = _create_escalation(
            conn,
            conv=conv,
            platform=platform,
            user_id=str(ev.get("user_id") or ""),
            message_id=in_msg_id,
            triggers=[trig],
            original_text=masked_text,
            reason=comp.get("reason") or trig,
            priority=2,
        )

    reply_text = guard_mod.sanitize_outbound(comp["text"], persona, _max_chars(platform))
    if not reply_text:
        reply_text = guard_mod.sanitize_outbound(persona.get("fallback_reply") or persona_mod.DEFAULT_PERSONA["fallback_reply"], persona, _max_chars(platform))
    d = delay_mod.compute_reply_delay(platform, reply_text, settings, persona=persona, override=delay_override)
    send = _attempt_send(
        conn,
        settings,
        ev=ev,
        conv=conv,
        persona=persona,
        reply_text=reply_text,
        delay_info=d,
        source=comp["source"],
        in_msg_id=in_msg_id,
        faq_id=comp.get("faq_id") or "",
        escalation_id=(esc or {}).get("escalation_id", ""),
        extra_meta={
            "llm_used": comp.get("llm_used"),
            "llm_provider": comp.get("llm_provider"),
            "llm_error": comp.get("llm_error"),
            "compose_reason": comp.get("reason"),
            "matched_keywords": comp.get("matched_keywords"),
            "tone_preset": persona.get("tone_preset"),
            "stage": (comp.get("stage") or {}).get("stage"),
            "pacing": (comp.get("stage") or {}).get("pacing"),
        },
    )

    if send["status"] == "failed":
        esc_fail = _create_escalation(
            conn,
            conv=conv,
            platform=platform,
            user_id=str(ev.get("user_id") or ""),
            message_id=in_msg_id,
            triggers=["send_failed"],
            original_text=masked_text,
            reason=f"발송 실패: {send.get('error')}",
            priority=4,
        )
        esc = esc or esc_fail

    action = "escalated" if (esc is not None and send["action"] in ("replied", "dry_run")) else send["action"]
    if send["action"] == "failed":
        action = "failed"
    elif send["action"] == "blocked":
        action = "blocked"

    out: dict[str, Any] = {
        **common,
        "action": action,
        "reason": (comp.get("reason") if action != "escalated" else f"{comp.get('source')} 응답 + 에스컬레이션({', '.join((esc or {}).get('triggers') or [])})"),
        "guard": guard_view,
        "compose": {
            "source": comp["source"],
            "faq_id": comp.get("faq_id"),
            "faq_name": comp.get("faq_name"),
            "llm_used": comp.get("llm_used"),
            "llm_provider": comp.get("llm_provider"),
            "llm_error": comp.get("llm_error"),
            "requires_escalation": comp.get("requires_escalation"),
            "matched_keywords": comp.get("matched_keywords"),
            "tone_preset": persona.get("tone_preset"),
            "stage": (comp.get("stage") or {}).get("stage"),
            "pacing": (comp.get("stage") or {}).get("pacing"),
            "turn": (comp.get("stage") or {}).get("turn"),
        },
        "conversation_stage": comp.get("stage"),
        "escalation": _escalation_view(esc),
    }
    out = _merge_send(out, send)
    out["send"]["out_message_id"] = send.get("out_message_id")
    return out


def summarize_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    actions: dict[str, int] = {}
    replies = 0
    escalations = 0
    delays: list[dict[str, Any]] = []
    for r in results:
        a = str(r.get("action") or "unknown")
        actions[a] = actions.get(a, 0) + 1
        if r.get("reply"):
            replies += 1
            delays.append(
                {
                    "event_id": r.get("event_id"),
                    "scheduled_delay_s": r.get("scheduled_delay_s"),
                    "channel_hint": ((r.get("delay") or {}).get("channel_hint")),
                    "use_push_fallback": bool((r.get("delay") or {}).get("use_push_fallback")),
                }
            )
        if r.get("escalation") and a == "escalated":
            escalations += 1
    return {"processed": len(results), "actions": actions, "replies": replies, "escalations": escalations, "delays": delays}


def process_event_input(conn: Any, settings: Any, payload: Any, *, delay_override: Optional[float] = None) -> dict[str, Any]:
    """MCP 도구·데모용 입력 — 정규화 이벤트 1건, LINE 웹훅, X 웹훅/샘플, 이벤트 목록을 모두 받는다."""
    data = parse_json_arg(payload)
    if data is None:
        raise ValueError("event_json 이 비어 있습니다.")
    events: list[dict[str, Any]] = []
    if isinstance(data, list):
        events = [normalize_event(x, settings) for x in data]
    elif isinstance(data, dict):
        if "platform" in data and str(data.get("platform") or "").lower() in config.PLATFORMS:
            events = [normalize_event(data, settings)]
        elif isinstance(data.get("events"), list):
            events = line_adapter.parse_webhook(data, is_sample=bool(data.get("is_sample")))
        elif any(k in data for k in ("mentions", "dms", "tweet_create_events", "direct_message_events")):
            events = x_adapter.parse_webhook(data, is_sample=bool(data.get("is_sample")), bot_user_id=getattr(settings, "x_bot_user_id", ""))
        elif "userRequest" in data:
            events = kakao_adapter.parse_webhook(data, is_sample=bool(data.get("is_sample")))
        elif "source" in data:
            events = [normalize_event(data, settings)]
        else:
            raise ValueError("이벤트 형식을 해석할 수 없습니다 — LINE 웹훅(events) · X(mentions/dms) · 카카오 오픈빌더 스킬(userRequest) · 정규화 이벤트(platform 포함) 중 하나가 필요합니다.")
    else:
        raise ValueError("event_json 은 객체 또는 목록이어야 합니다.")
    results = [process_incoming_event(conn, settings, ev, delay_override=delay_override, source="mcp") for ev in events]
    return {"ok": True, "count": len(results), "summary": summarize_results(results), "results": results}


# ===========================================================================
# 약속 (appointments) — 목표 설정 · 확정 · 캘린더 · ICS
# ===========================================================================
def _appointment_view(appt: dict[str, Any]) -> dict[str, Any]:
    out = dict(appt)
    start = parse_dt(out.get("start_ts"))
    end = parse_dt(out.get("end_ts"))
    out["start_local"] = start.strftime("%Y-%m-%d %H:%M") if start else ""
    out["end_local"] = end.strftime("%Y-%m-%d %H:%M") if end else ""
    return out


def _build_start_end(date_obj, start_hm: tuple[int, int], end_hm: Optional[tuple[int, int]], duration_minutes: int, tz_name: str) -> tuple[str, str]:
    tz = ZoneInfo(tz_name)
    start_local = datetime(date_obj.year, date_obj.month, date_obj.day, start_hm[0], start_hm[1], 0, tzinfo=tz)
    if end_hm is not None:
        end_local = datetime(date_obj.year, date_obj.month, date_obj.day, end_hm[0], end_hm[1], 0, tzinfo=tz)
        if end_local <= start_local:
            end_local = start_local + timedelta(minutes=max(5, int(duration_minutes)))
    else:
        end_local = start_local + timedelta(minutes=max(5, int(duration_minutes)))
    return start_local.isoformat(timespec="seconds"), end_local.isoformat(timespec="seconds")


def set_appointment_goal(
    conn: Any,
    settings: Any,
    *,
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
) -> dict[str, Any]:
    """대화 상대에 대한 약속 목표(날짜·시간대·장소·제목·메모)를 proposed 상태로 저장."""
    errors: list[str] = []
    conv: Optional[dict[str, Any]] = None
    created_conv = False
    if conversation_id:
        conv = db.get_conversation(conn, str(conversation_id))
        if conv is None and ":" in str(conversation_id):
            p, _, rest = str(conversation_id).partition(":")
            if p in config.PLATFORMS and rest:
                conv = db.create_conversation(conn, str(conversation_id), p, user_id=rest, thread_id=rest, persona_id="default")
                created_conv = True
        if conv is None:
            return {"ok": False, "error": "ConversationNotFound", "message": f"대화를 찾을 수 없습니다: {conversation_id}"}
    elif platform and user_id:
        p = str(platform).lower()
        if p not in config.PLATFORMS:
            return {"ok": False, "error": "InvalidPlatform", "message": f"platform 은 {config.PLATFORMS} 중 하나여야 합니다."}
        conv = db.find_latest_conversation_by_user(conn, p, str(user_id))
        if conv is None:
            if p == "line":
                cid = f"line:{user_id}"
            elif p == "kakao_biz":
                cid = f"kakao_biz:{user_id}"
            else:
                cid = f"x:dm:{user_id}"
            conv = db.create_conversation(conn, cid, p, user_id=str(user_id), thread_id=str(user_id), persona_id="default")
            created_conv = True
    else:
        return {"ok": False, "error": "InvalidArgument", "message": "conversation_id 또는 platform+user_id 가 필요합니다."}

    d = parse_date(date)
    if d is None:
        errors.append("date 는 YYYY-MM-DD 형식이어야 합니다.")
    ts = parse_hhmm(time_start)
    if ts is None:
        errors.append("time_start 는 HH:MM 형식이어야 합니다.")
    te = parse_hhmm(time_end) if str(time_end or "").strip() else None
    if str(time_end or "").strip() and te is None:
        errors.append("time_end 는 HH:MM 형식이어야 합니다.")
    try:
        duration_minutes = int(duration_minutes)
    except (TypeError, ValueError):
        errors.append("duration_minutes 는 정수여야 합니다.")
        duration_minutes = 60
    if not (5 <= duration_minutes <= 720):
        errors.append("duration_minutes 는 5~720 사이여야 합니다.")
    tz_name = str(timezone or "Asia/Seoul")
    try:
        ZoneInfo(tz_name)
    except Exception:  # noqa: BLE001
        errors.append(f"timezone 을 해석할 수 없습니다: {tz_name}")
    if errors:
        return {"ok": False, "error": "ValidationError", "errors": errors}

    start_iso, end_iso = _build_start_end(d, ts, te, duration_minutes, tz_name)
    conv_id = conv["conversation_id"]
    existing = db.get_proposed_appointment(conn, conv_id)
    # 제목을 비워 두면 현재 컨셉 프리셋의 추천 캘린더 제목 템플릿으로 채운다 (예: 🏥 김민수 진료 예약)
    goal_persona = persona_mod.resolve_persona(conn, conv["platform"], conv.get("persona_id") if conv.get("persona_id") != "default" else None)
    recommended = persona_mod.recommended_calendar(goal_persona, user_name=conv.get("user_name") or "", place=location or "")
    if not str(title or "").strip():
        title = (existing or {}).get("title") or recommended.get("suggested_title") or "약속"
    meta = {
        "desired_date": str(d),
        "time_start": f"{ts[0]:02d}:{ts[1]:02d}",
        "time_end": (f"{te[0]:02d}:{te[1]:02d}" if te else ""),
        "duration_minutes": duration_minutes,
        "timezone": tz_name,
        "auto_confirm_on_acceptance": bool(auto_confirm_on_acceptance),
        "goal_set_at": now_iso(),
    }
    if existing:
        appointment_id = existing["appointment_id"]
        db.update_appointment(
            conn,
            appointment_id,
            title=title or existing.get("title") or "약속",
            memo=memo or existing.get("memo") or "",
            location=location or existing.get("location") or "",
            user_name=conv.get("user_name") or existing.get("user_name") or "",
            start_ts=start_iso,
            end_ts=end_iso,
            timezone=tz_name,
            status="proposed",
            source="goal",
            meta=meta,
        )
        created = False
    else:
        appointment_id = new_id("apt")
        db.insert_appointment(
            conn,
            {
                "appointment_id": appointment_id,
                "conversation_id": conv_id,
                "platform": conv["platform"],
                "user_id": conv.get("user_id") or "",
                "user_name": conv.get("user_name") or "",
                "title": title or "약속",
                "memo": memo,
                "location": location,
                "start_ts": start_iso,
                "end_ts": end_iso,
                "timezone": tz_name,
                "status": "proposed",
                "source": "goal",
                "meta": meta,
            },
        )
        created = True
    appt = db.get_appointment(conn, appointment_id) or {}
    return {
        "ok": True,
        "created": created,
        "awaiting_acceptance": True,
        "appointment": _appointment_view(appt),
        "conversation": {
            "conversation_id": conv_id,
            "platform": conv["platform"],
            "user_id": conv.get("user_id"),
            "user_name": conv.get("user_name"),
            "created": created_conv,
        },
        "acceptance_detection": {
            "enabled": bool(auto_confirm_on_acceptance),
            "sample_accept_phrases": guard_mod.ACCEPT_PHRASES[:6] + ["네 좋아요, 그때 뵐게요"],
            "sample_decline_phrases": guard_mod.NEGATIVE_PHRASES[:5],
        },
        "reply_speed": reply_speed_report(conn, settings),
        "recommended_calendar": recommended,
        "note": "상대가 수락하면(예: '좋아요', '그때 뵐게요') 자동 감지로 confirmed 확정 + .ics/캘린더 등록 + 확정 안내 답장이 진행됩니다. finalize_appointment 로 직접 확정할 수도 있습니다.",
    }


def _calendar_live_blocked(conn: Any, settings: Any) -> Optional[str]:
    if settings.offline:
        return "TALKBRIDGE_OFFLINE=1"
    kill = guard_mod.kill_switch_reasons(conn, settings)
    if kill:
        return "; ".join(kill)
    if not settings.enable_live:
        return "TALKBRIDGE_ENABLE_LIVE=0 (실발송 게이트 꺼짐 — 드라이런)"
    return None


def _finalize_resolved(
    conn: Any,
    settings: Any,
    *,
    appt: dict[str, Any],
    conv: dict[str, Any],
    persona: dict[str, Any],
    overrides: dict[str, Any],
    send_confirmation: bool,
    register_calendar: bool,
    export_ics: bool,
    confirmation_message: Optional[str],
    delay_override: Optional[float],
    ev: Optional[dict[str, Any]],
    in_msg_id: Optional[int],
    confirmed_via: str,
) -> dict[str, Any]:
    """확정 약속 저장 → .ics 생성 → Google Calendar 등록(가드) → 확정 안내 답장."""
    appt_id = appt['appointment_id']
    platform = appt.get("platform") or conv.get("platform") or "line"
    tz_name = str(appt.get("timezone") or "Asia/Seoul")
    try:
        tz = ZoneInfo(tz_name)
    except Exception:  # noqa: BLE001
        tz, tz_name = KST, "Asia/Seoul"

    old_start = parse_dt(appt.get("start_ts"))
    old_end = parse_dt(appt.get("end_ts"))
    errors: list[str] = []

    date_val = overrides.get("date")
    start_val = overrides.get("start_time")
    end_val = overrides.get("end_time")
    dur_val = overrides.get("duration_minutes")

    base_date = parse_date(date_val) if date_val else (old_start.astimezone(tz).date() if old_start else None)
    if base_date is None:
        return {"ok": False, "error": "ValidationError", "errors": ["약속 날짜가 없습니다 — date 를 지정해 주세요."]}
    if start_val:
        start_hm = parse_hhmm(start_val)
        if start_hm is None:
            return {"ok": False, "error": "ValidationError", "errors": [f"start_time 형식이 올바르지 않습니다: {start_val!r}"]}
    elif old_start:
        s_local = old_start.astimezone(tz)
        start_hm = (s_local.hour, s_local.minute)
    else:
        return {"ok": False, "error": "ValidationError", "errors": ["약속 시작 시각이 없습니다 — start_time 을 지정해 주세요."]}

    old_dur_min = 60
    if old_start and old_end:
        old_dur_min = max(5, int(round((old_end - old_start).total_seconds() / 60)))
    meta_dur = (appt.get("meta") or {}).get("duration_minutes")
    if meta_dur and not (old_start and old_end):
        old_dur_min = int(meta_dur)

    tzinfo = ZoneInfo(tz_name) if tz_name != "Asia/Seoul" else KST
    start_local = datetime(base_date.year, base_date.month, base_date.day, start_hm[0], start_hm[1], 0, tzinfo=tzinfo)
    if end_val:
        end_hm = parse_hhmm(end_val)
        if end_hm is None:
            return {"ok": False, "error": "ValidationError", "errors": [f"end_time 형식이 올바르지 않습니다: {end_val!r}"]}
        end_local = datetime(base_date.year, base_date.month, base_date.day, end_hm[0], end_hm[1], 0, tzinfo=tzinfo)
        if end_local <= start_local:
            end_local = start_local + timedelta(minutes=old_dur_min)
    elif dur_val is not None:
        try:
            dur_val = int(dur_val)
        except (TypeError, ValueError):
            return {"ok": False, "error": "ValidationError", "errors": ["duration_minutes 는 정수여야 합니다."]}
        if not (5 <= dur_val <= 720):
            return {"ok": False, "error": "ValidationError", "errors": ["duration_minutes 는 5~720 사이여야 합니다."]}
        end_local = start_local + timedelta(minutes=dur_val)
    else:
        end_local = start_local + timedelta(minutes=old_dur_min)
    if end_local <= start_local:
        end_local = start_local + timedelta(minutes=old_dur_min)

    start_iso = start_local.isoformat(timespec="seconds")
    end_iso = end_local.isoformat(timespec="seconds")
    title = overrides.get("title") or appt.get("title") or "약속"
    location = overrides.get("location") if overrides.get("location") not in (None, "") else (appt.get("location") or "")
    memo = overrides.get("memo") if overrides.get("memo") not in (None, "") else (appt.get("memo") or "")
    new_source = appt.get("source") or "goal"
    if "finalize" not in new_source and confirmed_via == "finalize":
        new_source = f"{new_source}+finalize"

    fields: dict[str, Any] = {
        "title": title,
        "location": location,
        "memo": memo,
        "start_ts": start_iso,
        "end_ts": end_iso,
        "timezone": tz_name,
        "status": "confirmed",
        "source": new_source,
        "confirmed_at": appt.get("confirmed_at") or now_iso(),
        "user_name": conv.get("user_name") or appt.get("user_name") or "",
    }
    if overrides.get("date"):
        meta = dict(appt.get("meta") or {})
        meta["desired_date"] = str(parse_date(overrides["date"]))
        meta["time_start"] = f"{start_hm[0]:02d}:{start_hm[1]:02d}"
        fields["meta"] = meta
    db.update_appointment(conn, appt_id, **fields)
    appt = db.get_appointment(conn, appt_id) or appt

    # 1) .ics 생성
    ics_info: dict[str, Any] = {"created": False, "path": appt.get("ics_path") or ""}
    if export_ics:
        try:
            ics_res = calendar_mod.export_ics(appt, settings)
            ics_info = {"created": True, "path": ics_res["path"], "abs_path": ics_res["abs_path"], "bytes": ics_res["bytes"]}
            db.update_appointment(conn, appt_id, ics_path=ics_res["path"], calendar_provider=appt.get("calendar_provider") or "ics_only")
            appt = db.get_appointment(conn, appt_id) or appt
        except Exception as exc:  # noqa: BLE001
            ics_info = {"created": False, "path": "", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}

    # 2) Google Calendar 등록 (실발송 게이트 + 자격증명 있을 때만)
    google: dict[str, Any]
    if not register_calendar:
        google = {"provider": "skipped", "configured": calendar_mod.google_calendar_configured(settings), "registered": False, "reason": "register_calendar=false"}
    else:
        block = _calendar_live_blocked(conn, settings)
        if calendar_mod.google_calendar_configured(settings) and not block:
            google = calendar_mod.register_google_event(settings, appt)
            if google.get("registered"):
                db.update_appointment(
                    conn,
                    appt_id,
                    calendar_event_id=google.get("event_id") or "",
                    calendar_link=google.get("html_link") or "",
                    calendar_provider="google",
                )
        elif calendar_mod.google_calendar_configured(settings) and block:
            google = {
                "provider": "google",
                "configured": True,
                "registered": False,
                "reason": f"실발송 게이트 차단: {block}",
                "event_payload": calendar_mod.build_calendar_event(appt),
            }
        else:
            google = calendar_mod.register_google_event(settings, appt)
    appt = db.get_appointment(conn, appt_id) or appt

    # 3) 확정 안내 답장
    send: Optional[dict[str, Any]] = None
    reply_speed = delay_mod.resolve_reply_speed(platform, settings, persona)
    if send_confirmation:
        text = confirmation_message or persona_mod.appointment_confirmation_text(persona, appt)
        reply_text = guard_mod.sanitize_outbound(text, persona, _max_chars(platform))
        d = delay_mod.compute_reply_delay(platform, reply_text, settings, persona=persona, override=delay_override)
        if ev is None:
            event_type = "dm" if str(conv.get("conversation_id") or "").startswith("x:dm:") else ("mention" if str(conv.get("conversation_id") or "").startswith("x:mention:") else "message")
            ev = {
                "platform": platform,
                "event_type": event_type,
                "event_id": f"appointment-{appt_id}",
                "user_id": conv.get("user_id") or appt.get("user_id") or "",
                "push_to": conv.get("user_id") or appt.get("user_id") or "",
                "reply_token": "",
                "tweet_id": (conv.get("meta") or {}).get("last_tweet_id") or "",
                "is_sample": bool(conv.get("is_sample")),
            }
        send = _attempt_send(
            conn,
            settings,
            ev=ev,
            conv=conv,
            persona=persona,
            reply_text=reply_text,
            delay_info=d,
            source="appointment_confirmation",
            in_msg_id=in_msg_id,
            extra_meta={"appointment_id": appt_id, "confirmed_via": confirmed_via},
        )
        reply_speed = d.get("reply_speed") or reply_speed

    appt = db.get_appointment(conn, appt_id) or appt
    result: dict[str, Any] = {
        "ok": True,
        "confirmed": True,
        "confirmed_via": confirmed_via,
        "appointment": _appointment_view(appt),
        "calendar": {
            "export_ics": bool(export_ics),
            "ics_path": appt.get("ics_path") or ics_info.get("path") or "",
            "ics": ics_info,
            "google": google,
            "provider": appt.get("calendar_provider") or ("google" if google.get("registered") else ("ics_only" if ics_info.get("created") else "none")),
        },
        "reply_speed": reply_speed,
        "_send": send,
    }
    if send is not None:
        result["reply"] = send["reply"]
        result["delay_s"] = send["scheduled_delay_s"]
        result["scheduled_delay_s"] = send["scheduled_delay_s"]
        result["delay"] = send["delay"]
        result["send"] = {
            "status": send["status"],
            "channel": send["channel"],
            "external_id": send["external_id"],
            "error": send["error"],
            "out_message_id": send["out_message_id"],
            "delay_applied": send["delay_applied"],
            "gate": send["gate"],
        }
    return result


def finalize_appointment(
    conn: Any,
    settings: Any,
    *,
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
) -> dict[str, Any]:
    """약속을 confirmed 로 확정 → .ics 생성 → (가능하면) Google Calendar 등록 → 확정 안내 답장."""
    appt: Optional[dict[str, Any]] = None
    if appointment_id:
        appt = db.get_appointment(conn, str(appointment_id))
        if appt is None:
            return {"ok": False, "error": "AppointmentNotFound", "message": f"약속을 찾을 수 없습니다: {appointment_id}"}
    elif conversation_id:
        appt = db.get_proposed_appointment(conn, str(conversation_id)) or db.get_latest_appointment(conn, str(conversation_id))
        if appt is None:
            if date and start_time:
                goal = set_appointment_goal(
                    conn,
                    settings,
                    conversation_id=str(conversation_id),
                    title=title or "",
                    date=str(date),
                    time_start=str(start_time),
                    time_end=str(end_time or ""),
                    duration_minutes=int(duration_minutes or 60),
                    location=location or "",
                    memo=memo or "",
                )
                if not goal.get("ok"):
                    return goal
                appt = db.get_appointment(conn, goal["appointment"]["appointment_id"])
            else:
                return {
                    "ok": False,
                    "error": "AppointmentGoalNotFound",
                    "message": "이 대화에 확정할 약속 목표가 없습니다. set_appointment_goal 을 먼저 호출하거나 date/start_time 을 함께 넘겨 주세요.",
                }
    else:
        return {"ok": False, "error": "InvalidArgument", "message": "appointment_id 또는 conversation_id 가 필요합니다."}
    if appt is None:
        return {"ok": False, "error": "AppointmentNotFound", "message": "약속을 찾을 수 없습니다."}

    conv = db.get_conversation(conn, str(appt.get("conversation_id") or ""))
    if conv is None:
        cid = str(appt.get("conversation_id") or f"{appt.get('platform')}:{appt.get('user_id')}")
        conv = db.create_conversation(conn, cid, str(appt.get("platform") or "line"), user_id=str(appt.get("user_id") or ""), user_name=str(appt.get("user_name") or ""))
    persona = persona_mod.resolve_persona(conn, str(appt.get("platform") or conv.get("platform") or "line"), conv.get("persona_id") if conv.get("persona_id") != "default" else None)

    overrides = {
        "date": date,
        "start_time": start_time,
        "end_time": end_time,
        "duration_minutes": duration_minutes,
        "location": location,
        "title": title,
        "memo": memo,
    }
    res = _finalize_resolved(
        conn,
        settings,
        appt=appt,
        conv=conv,
        persona=persona,
        overrides=overrides,
        send_confirmation=bool(send_confirmation),
        register_calendar=bool(register_calendar),
        export_ics=bool(export_ics),
        confirmation_message=confirmation_message,
        delay_override=delay_override,
        ev=None,
        in_msg_id=None,
        confirmed_via="finalize",
    )
    res.pop("_send", None)
    return res


def list_appointments(
    conn: Any,
    settings: Any,
    *,
    status: str = "all",
    conversation_id: Optional[str] = None,
    platform: Optional[str] = None,
    limit: int = 50,
    include_sample: bool = True,
) -> dict[str, Any]:
    rows = db.list_appointments_db(
        conn,
        status=None if (not status or status == "all") else str(status),
        conversation_id=conversation_id,
        platform=None if (not platform or platform == "all") else platform,
        limit=max(1, min(200, int(limit or 50))),
    )
    if not include_sample:
        rows = [a for a in rows if not a.get("is_sample")]
    return {"ok": True, "count": len(rows), "appointments": [_appointment_view(a) for a in rows]}


def export_calendar_ics(conn: Any, settings: Any, *, appointment_id: Optional[str] = None, conversation_id: Optional[str] = None) -> dict[str, Any]:
    """확정 약속을 표준 iCalendar(.ics) 파일로 저장하고 경로·내용을 돌려준다."""
    appts: list[dict[str, Any]] = []
    if appointment_id:
        a = db.get_appointment(conn, str(appointment_id))
        if a is None:
            return {"ok": False, "error": "AppointmentNotFound", "message": f"약속을 찾을 수 없습니다: {appointment_id}"}
        appts = [a]
    elif conversation_id:
        a = db.get_latest_appointment(conn, str(conversation_id), status="confirmed") or db.get_latest_appointment(conn, str(conversation_id))
        if a is None:
            return {"ok": False, "error": "AppointmentNotFound", "message": f"이 대화에 약속이 없습니다: {conversation_id}"}
        appts = [a]
    else:
        appts = db.list_appointments_db(conn, status="confirmed", limit=200)
    exports: list[dict[str, Any]] = []
    for a in appts:
        res = calendar_mod.export_ics(a, settings)
        db.update_appointment(conn, a["appointment_id"], ics_path=res["path"], calendar_provider=a.get("calendar_provider") or "ics_only")
        exports.append(
            {
                "appointment_id": a["appointment_id"],
                "title": a.get("title"),
                "status": a.get("status"),
                "start_ts": a.get("start_ts"),
                "end_ts": a.get("end_ts"),
                "location": a.get("location"),
                "ics_path": res["path"],
                "abs_path": res["abs_path"],
                "bytes": res["bytes"],
                "ics_content": res["content"] if len(appts) == 1 else None,
            }
        )
    return {"ok": True, "count": len(exports), "exports": exports}


# ===========================================================================
# 대화 조회 · 운영 도구
# ===========================================================================
def list_conversations(conn: Any, settings: Any, *, platform: str = "all", status: str = "all", limit: int = 50, include_sample: bool = True) -> dict[str, Any]:
    rows = db.list_conversations(conn, platform=platform, status=status, limit=max(1, min(200, int(limit or 50))), include_sample=include_sample)
    for c in rows:
        try:
            mem = memory_mod.contact_memory_summary(conn, str(c.get("conversation_id") or ""))
            c["memory_count"] = mem.get("count", 0)
            c["memory_tags"] = mem.get("tags", [])
            c["memory_summary"] = mem.get("summary", "")
        except Exception:  # noqa: BLE001
            c["memory_count"] = 0
            c["memory_tags"] = []
            c["memory_summary"] = ""
    return {"ok": True, "count": len(rows), "conversations": rows}


def get_conversation_history(
    conn: Any,
    settings: Any,
    *,
    conversation_id: Optional[str] = None,
    platform: Optional[str] = None,
    user_id: Optional[str] = None,
    limit: int = 100,
) -> dict[str, Any]:
    conv: Optional[dict[str, Any]] = None
    if conversation_id:
        conv = db.get_conversation(conn, str(conversation_id))
    elif platform and user_id:
        conv = db.find_latest_conversation_by_user(conn, str(platform).lower(), str(user_id))
    else:
        return {"ok": False, "error": "InvalidArgument", "message": "conversation_id 또는 platform+user_id 가 필요합니다."}
    if conv is None:
        return {"ok": False, "error": "ConversationNotFound", "message": "대화를 찾을 수 없습니다."}
    cid = conv["conversation_id"]
    messages = db.list_messages(conn, cid, limit=max(1, min(500, int(limit or 100))))
    escalations = db.list_escalations_db(conn, status="all", conversation_id=cid, limit=50)
    appointments = db.list_appointments_db(conn, conversation_id=cid, limit=50)
    return {
        "ok": True,
        "conversation": conv,
        "message_count": len(messages),
        "messages": messages,
        "escalations": [_escalation_view(e) for e in escalations],
        "appointments": [_appointment_view(a) for a in appointments],
        "contact_memory": memory_mod.contact_memory_summary(conn, cid),
        "is_sample": bool(conv.get("is_sample")),
    }


def send_reply(
    conn: Any,
    settings: Any,
    conversation_id: str,
    text: str,
    *,
    apply_delay: bool = False,
    delay_override: Optional[float] = None,
) -> dict[str, Any]:
    """사람(운영자) 답장 — 실발송 게이트를 따르며, 연속 자동응답 카운터를 초기화한다."""
    conv = db.get_conversation(conn, str(conversation_id or ""))
    if conv is None:
        return {"ok": False, "error": "ConversationNotFound", "message": f"대화를 찾을 수 없습니다: {conversation_id}"}
    if not str(text or "").strip():
        return {"ok": False, "error": "InvalidArgument", "message": "text 는 비어 있을 수 없습니다."}
    platform = str(conv.get("platform") or "line")
    persona = persona_mod.resolve_persona(conn, platform, conv.get("persona_id") if conv.get("persona_id") != "default" else None)
    reply_text = guard_mod.sanitize_outbound(text, persona, _max_chars(platform))
    d = delay_mod.compute_reply_delay(platform, reply_text, settings, persona=persona, override=delay_override)
    cid = str(conv.get("conversation_id") or conversation_id)
    if cid.startswith("x:dm:"):
        event_type = "dm"
    elif cid.startswith("x:mention:"):
        event_type = "mention"
    else:
        event_type = "message"
    ev = {
        "platform": platform,
        "event_type": event_type,
        "event_id": f"operator-{new_id('msg', 6)}",
        "user_id": conv.get("user_id") or "",
        "push_to": conv.get("user_id") or "",
        "reply_token": "",
        "tweet_id": (conv.get("meta") or {}).get("last_tweet_id") or "",
        "is_sample": bool(conv.get("is_sample")),
    }
    send = _attempt_send(
        conn,
        settings,
        ev=ev,
        conv=conv,
        persona=persona,
        reply_text=reply_text,
        delay_info=d,
        source="operator",
        in_msg_id=None,
        role="operator",
        sleep_enabled=bool(apply_delay),
    )
    out: dict[str, Any] = {
        "ok": True,
        "conversation_id": cid,
        "platform": platform,
        "role": "operator",
        "action": send["action"],
        "consecutive_auto_replies_reset": True,
        "delay_s": send["scheduled_delay_s"],
        "scheduled_delay_s": send["scheduled_delay_s"],
        "delay": send["delay"],
        "reply_speed": send["reply_speed"],
    }
    out = _merge_send(out, send)
    out["send"]["out_message_id"] = send.get("out_message_id")
    if send["action"] == "dry_run":
        out["note"] = "TALKBRIDGE_ENABLE_LIVE=0 상태라 실제 발송 없이 드라이런으로 기록했습니다."
    return out


def configure_persona(
    conn: Any,
    settings: Any,
    *,
    persona_id: str = "default",
    name: Optional[str] = None,
    tone: Optional[str] = None,
    tone_preset: Optional[str] = None,
    system_prompt: Optional[str] = None,
    banned_words: Any = None,
    fallback_reply: Optional[str] = None,
    greeting: Optional[str] = None,
    escalation_ack: Optional[str] = None,
    delay_min_s: Optional[float] = None,
    delay_max_s: Optional[float] = None,
    typing_cps: Optional[float] = None,
    pacing: Optional[str] = None,
    reset_speed_profile: bool = False,
    clear_style_profile: bool = False,
) -> dict[str, Any]:
    """페르소나(이름·톤 프리셋·시스템 지침·금칙어·템플릿·응답 속도 프로파일·호흡(pacing)·말투 지문) 설정."""
    pid = str(persona_id or "default").strip() or "default"
    existing = db.get_persona(conn, pid)
    created = existing is None
    if existing:
        base = dict(existing)
    else:
        template = db.get_persona(conn, "default") or persona_mod.build_default_persona()
        base = dict(template)
        base["persona_id"] = pid
    base.pop("created_at", None)
    base.pop("updated_at", None)
    errors: list[str] = []

    if tone_preset is not None:
        tp = str(tone_preset).strip().lower()
        if tp not in persona_mod.TONE_PRESETS:
            errors.append(f"tone_preset 은 {list(persona_mod.TONE_PRESETS)} 중 하나여야 합니다 ({tone_preset!r})")
        else:
            preset = persona_mod.TONE_PRESETS[tp]
            base["tone_preset"] = tp
            base["tone"] = preset["tone"]
            base["greeting"] = preset["greeting"]
            base["fallback_reply"] = preset["fallback_reply"]
            base["escalation_ack"] = preset["escalation_ack"]
            # 컨셉을 바꾸면 그 컨셉의 기본 호흡(예: clinic·shop=fast, flirt=slow)으로 맞춘다 — 같은 호출의 pacing 이 우선
            base["pacing"] = preset.get("default_pacing") or "normal"

    if pacing is not None:
        pv = str(pacing).strip().lower()
        if pv not in guard_mod.PACE_MIN_TURNS:
            errors.append(f"pacing 은 {guard_mod.PACE_OPTIONS} 중 하나여야 합니다 ({pacing!r})")
        else:
            base["pacing"] = pv

    if name is not None:
        base["name"] = str(name).strip() or base.get("name") or "토키"
    if tone is not None:
        base["tone"] = str(tone)
    if system_prompt is not None:
        base["system_prompt"] = str(system_prompt)
    if banned_words is not None:
        if isinstance(banned_words, str):
            words = [w.strip() for w in banned_words.split(",") if w.strip()]
        elif isinstance(banned_words, (list, tuple)):
            words = [str(w).strip() for w in banned_words if str(w).strip()]
        else:
            errors.append("banned_words 는 리스트 또는 쉼표 문자열이어야 합니다.")
            words = list(base.get("banned_words") or [])
        base["banned_words"] = list(dict.fromkeys(words))
    if fallback_reply is not None:
        base["fallback_reply"] = str(fallback_reply)
    if greeting is not None:
        base["greeting"] = str(greeting)
    if escalation_ack is not None:
        base["escalation_ack"] = str(escalation_ack)

    if reset_speed_profile:
        base["delay_min_s"] = None
        base["delay_max_s"] = None
        base["typing_cps"] = None
    if clear_style_profile:
        base["style_profile"] = {}
        base["few_shot_examples"] = []

    def _speed_num(key: str, value: Any, lo: float, hi: float) -> None:
        try:
            v = float(value)
        except (TypeError, ValueError):
            errors.append(f"{key} 는 숫자여야 합니다 ({value!r})")
            return
        if v < lo or v > hi:
            errors.append(f"{key} 는 {lo}~{hi} 사이여야 합니다 ({value!r})")
            return
        base[key] = v

    if delay_min_s is not None:
        _speed_num("delay_min_s", delay_min_s, 0.0, 600.0)
    if delay_max_s is not None:
        _speed_num("delay_max_s", delay_max_s, 0.0, 600.0)
    if typing_cps is not None:
        _speed_num("typing_cps", typing_cps, 0.1, 500.0)
    if base.get("delay_min_s") is not None and base.get("delay_max_s") is not None:
        if float(base["delay_min_s"]) > float(base["delay_max_s"]):
            errors.append("delay_min_s 는 delay_max_s 보다 클 수 없습니다.")
    if errors:
        return {"ok": False, "error": "ValidationError", "errors": errors}

    saved = db.upsert_persona(conn, base)
    speed = reply_speed_report(conn, settings)
    preview: dict[str, Any] = {}
    for p in config.PLATFORMS:
        persona_for_p = persona_mod.resolve_persona(conn, p)
        d = delay_mod.sample_delay_preview(p, settings, persona=persona_for_p)
        preview[p] = {
            "speed": delay_mod.resolve_reply_speed(p, settings, persona_for_p),
            "sample_delay_s": d["scheduled_delay_s"],
            "delay": _delay_view(d),
        }
    preset = persona_mod.get_tone_preset(saved.get("tone_preset"))
    return {
        "ok": True,
        "created": created,
        "persona": {
            "persona_id": saved["persona_id"],
            "name": saved.get("name"),
            "tone_preset": saved.get("tone_preset"),
            "tone": saved.get("tone"),
            "system_prompt": saved.get("system_prompt"),
            "banned_words": saved.get("banned_words") or [],
            "fallback_reply": saved.get("fallback_reply"),
            "greeting": saved.get("greeting"),
            "escalation_ack": saved.get("escalation_ack"),
            "delay_min_s": saved.get("delay_min_s"),
            "delay_max_s": saved.get("delay_max_s"),
            "typing_cps": saved.get("typing_cps"),
            "pacing": saved.get("pacing") or "",
            "effective_pacing": persona_mod.pacing_for(saved),
            "enabled": saved.get("enabled"),
            "has_style_profile": bool(saved.get("style_profile")),
            "style_summary": (saved.get("style_profile") or {}).get("summary"),
            "updated_at": saved.get("updated_at"),
        },
        "tone_preset_info": {
            "preset_id": preset["preset_id"],
            "emoji": preset.get("emoji") or "",
            "ko": preset.get("ko") or "",
            "label": preset["label"],
            "tagline": preset.get("tagline") or "",
            "summary": preset["summary"],
            "push_on_decline": bool(preset.get("push_on_decline")),
            "decline_reply": preset.get("decline_reply"),
            "decline_followup": preset.get("decline_followup"),
            "appointment_confirmation": preset.get("appointment_confirmation"),
            "faq_prefix_options": preset.get("faq_prefix_options") or [],
            "faq_suffix_options": preset.get("faq_suffix_options") or [],
            "system_prompt_suffix": preset.get("system_prompt_suffix"),
            "safety_note": preset.get("safety_note"),
            "calendar_title_template": preset.get("calendar_title_template"),
            "calendar_location_template": preset.get("calendar_location_template"),
            "calendar_place_hint": preset.get("calendar_place_hint"),
            "scenario_examples": list(preset.get("scenario_examples") or []),
            "default_pacing": preset.get("default_pacing") or "normal",
            "stage_replies": {k: list(v) for k, v in (preset.get("stage_replies") or {}).items()},
        },
        "pacing_info": {
            "selected": saved.get("pacing") or "",
            "effective": persona_mod.pacing_for(saved),
            "default_for_preset": preset.get("default_pacing") or "normal",
            "options": list(guard_mod.PACE_OPTIONS),
            "labels": dict(guard_mod.PACE_LABELS),
            "min_turns": dict(guard_mod.PACE_MIN_TURNS),
        },
        "recommended_calendar": persona_mod.recommended_calendar(saved),
        "reply_speed": speed,
        "sample_delay_s": {p: preview[p]["sample_delay_s"] for p in preview},
        "delay_preview": preview,
    }


def learn_style_profile(
    conn: Any,
    settings: Any,
    samples: Any = None,
    *,
    persona_id: str = "default",
    tone_preset: Optional[str] = None,
) -> dict[str, Any]:
    """내 말투 복제(Style Clone) — 평소 보낸 실제 문장 샘플(10~30줄)에서 말투 지문(style_profile)과
    Few-shot 예시(5~10개)를 추출해 페르소나(personas 테이블)에 저장한다.

    - tone_preset 을 비우면 'my_style'(내 말투 지문으로 답장)로 설정한다.
    - tone_preset='charming'|'friendly' 를 주면 그 톤 위에 내 말투 지문을 오버레이한다.
    - LLM 키가 있으면 시스템 프롬프트에 지문+예시가 주입되고, 템플릿 폴백에도 지문이 반영된다.
    """
    raw_samples = samples
    if isinstance(raw_samples, str):
        text = raw_samples.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    raw_samples = parsed
            except (ValueError, TypeError):
                pass
    lines = style_mod.split_samples(raw_samples)
    if len(lines) < style_mod.MIN_SAMPLES:
        return {
            "ok": False,
            "error": "ValidationError",
            "errors": [f"말투 분석에는 최소 {style_mod.MIN_SAMPLES}줄 이상의 실제 문장 샘플이 필요합니다. 카톡·문자·DM에서 평소 보낸 문장 10~30줄을 줄바꿈으로 보내 주세요."],
            "sample_count": len(lines),
        }
    pid = str(persona_id or "default").strip() or "default"
    existing = db.get_persona(conn, pid)
    created = existing is None
    if existing:
        base = dict(existing)
    else:
        template = db.get_persona(conn, "default") or persona_mod.build_default_persona()
        base = dict(template)
        base["persona_id"] = pid
        base["style_profile"] = {}
        base["few_shot_examples"] = []
    base.pop("created_at", None)
    base.pop("updated_at", None)
    if tone_preset is not None:
        tp = str(tone_preset).strip().lower()
        if tp not in persona_mod.TONE_PRESETS:
            return {"ok": False, "error": "ValidationError", "errors": [f"tone_preset 은 {list(persona_mod.TONE_PRESETS)} 중 하나여야 합니다 ({tone_preset!r})"]}
    else:
        tp = "my_style"
    preset = persona_mod.TONE_PRESETS[tp]
    base["tone_preset"] = tp
    base["tone"] = preset["tone"]
    base["greeting"] = preset["greeting"]
    base["fallback_reply"] = preset["fallback_reply"]
    base["escalation_ack"] = preset["escalation_ack"]

    profile = style_mod.extract_style_profile(lines)
    few_shot = list(profile.get("few_shot_examples") or [])[: style_mod.MAX_FEW_SHOT]
    profile["few_shot_examples"] = few_shot
    base["style_profile"] = profile
    base["few_shot_examples"] = few_shot
    saved = db.upsert_persona(conn, base)
    return {
        "ok": True,
        "created": created,
        "persona_id": pid,
        "tone_preset": tp,
        "overlay": tp != "my_style",
        "sample_count": profile["sample_count"],
        "sentence_count": profile["sentence_count"],
        "summary": profile["summary"],
        "style_profile": style_mod.profile_public_view(profile),
        "few_shot_examples": few_shot,
        "persona": {
            "persona_id": saved["persona_id"],
            "name": saved.get("name"),
            "tone_preset": saved.get("tone_preset"),
            "has_style_profile": bool(saved.get("style_profile")),
            "style_summary": (saved.get("style_profile") or {}).get("summary"),
        },
        "usage": (
            "이제 이 페르소나가 자동응답에 적용됩니다. LLM 키가 있으면 시스템 프롬프트에 말투 지문 + Few-shot 예시가 자동 주입되고, "
            "LLM 키가 없어도 템플릿 폴백 답장에 종결어미·ㅋㅋ·이모지·추임새가 반영됩니다. simulate_reply 로 미리 확인해 보세요."
        ),
    }


def clone_my_style(
    conn: Any,
    settings: Any,
    samples: Any = None,
    *,
    persona_id: str = "default",
    tone_preset: Optional[str] = None,
) -> dict[str, Any]:
    """learn_style_profile 별칭 — 내 실제 문장 샘플로 말투 복제(Style Clone)를 켠다."""
    return learn_style_profile(conn, settings, samples, persona_id=persona_id, tone_preset=tone_preset)


def upsert_faq_rule(conn: Any, settings: Any, rule_json: Any) -> dict[str, Any]:
    try:
        payload = parse_json_arg(rule_json)
    except (ValueError, TypeError) as exc:
        return {"ok": False, "error": "InvalidFaqRule", "errors": [f"JSON 파싱 실패: {exc}"]}
    existing = None
    if isinstance(payload, dict) and payload.get("faq_id"):
        existing = db.get_faq_rule(conn, str(payload["faq_id"]))
    rule, errors = persona_mod.validate_faq_rule(payload, existing=existing)
    if errors or rule is None:
        return {"ok": False, "error": "InvalidFaqRule", "errors": errors}
    already = db.get_faq_rule(conn, rule["faq_id"])
    created = already is None
    saved = db.upsert_faq_rule_db(conn, rule)
    return {"ok": True, "created": created, "rule": saved}


def list_faq_rules(conn: Any, settings: Any, *, platform: str = "all", enabled_only: bool = False) -> dict[str, Any]:
    rules = db.list_faq_rules_db(conn)
    if platform and platform != "all":
        rules = [r for r in rules if r.get("platform") in ("all", platform)]
    if enabled_only:
        rules = [r for r in rules if r.get("enabled")]
    return {"ok": True, "count": len(rules), "rules": rules}


def _sim_prior_customer_texts(conn: Any, conversation_id: Optional[str], current_text: str) -> list[str]:
    """시뮬레이션용 — 이번 메시지 이전의 고객 발화 목록."""
    if not conversation_id:
        return []
    try:
        rows = db.list_messages(conn, str(conversation_id), limit=200)
    except Exception:  # noqa: BLE001
        return []
    in_texts = [str(m.get("text") or "") for m in rows if m.get("direction") == "in"]
    cur = str(current_text or "").strip()
    if in_texts and cur and in_texts[-1].strip() == cur:
        return in_texts[:-1]
    return in_texts


def _sim_current_is_stored(conn: Any, conversation_id: Optional[str], current_text: str) -> bool:
    if not conversation_id:
        return False
    try:
        rows = db.list_messages(conn, str(conversation_id), limit=200)
    except Exception:  # noqa: BLE001
        return False
    in_texts = [str(m.get("text") or "").strip() for m in rows if m.get("direction") == "in"]
    cur = str(current_text or "").strip()
    return bool(cur and in_texts and in_texts[-1] == cur)


def simulate_reply(
    conn: Any,
    settings: Any,
    *,
    platform: str = "line",
    text: str = "",
    conversation_id: Optional[str] = None,
    user_id: Optional[str] = None,
    persona_id: Optional[str] = None,
    use_llm: Optional[bool] = None,
    delay_override: Optional[float] = None,
) -> dict[str, Any]:
    """DB 에 아무것도 쓰지 않고 응답 초안·에스컬레이션·지연을 미리 계산한다."""
    p = str(platform or "line").lower()
    conv = db.get_conversation(conn, str(conversation_id)) if conversation_id else None
    if conversation_id and conv is None:
        return {"ok": False, "error": "ConversationNotFound", "message": f"대화를 찾을 수 없습니다: {conversation_id}"}
    if conv is not None:
        p = str(conv.get("platform") or p)
    if p not in config.PLATFORMS:
        return {"ok": False, "error": "InvalidPlatform", "message": f"platform 은 {config.PLATFORMS} 중 하나여야 합니다."}
    persona = persona_mod.resolve_persona(conn, p, persona_id or (conv.get("persona_id") if conv else None))
    sanitized = guard_mod.sanitize_incoming(text, persona)
    masked_text = sanitized["masked_text"]

    triggers = sanitized["triggers"]
    escalation_triggers = [t["type"] for t in triggers]
    comp: Optional[dict[str, Any]] = None
    style_applied: list[str] = []
    if triggers:
        source = "escalation_ack"
        ack_base = persona_mod.style_outbound(persona.get("escalation_ack") or "", persona, seed_text=masked_text)
        reply_text = guard_mod.sanitize_outbound(ack_base, persona, _max_chars(p)) if settings.escalation_ack_enabled else ""
        decision = "escalate"
        reason = "에스컬레이션 트리거: " + ", ".join(t["label"] for t in triggers)
    else:
        comp = persona_mod.compose_reply(conn, settings, platform=p, persona=persona, text=masked_text, conversation_id=str(conversation_id) if conversation_id else None, use_llm=use_llm)
        source = comp["source"]
        style_applied = list(comp.get("style_applied") or [])
        reply_text = guard_mod.sanitize_outbound(comp["text"], persona, _max_chars(p))
        reason = comp.get("reason") or ""
        if comp.get("requires_escalation"):
            escalation_triggers.append(comp.get("escalation_trigger") or "no_faq_match")
        stage_now = (comp.get("stage") or {}).get("stage")
        if stage_now == "step_back":
            decision = "step_back"
            reason = "속도 경계 표현 감지 — 약속을 밀지 않고 한 발 물러서는 답장"
        elif comp.get("requires_escalation"):
            decision = "escalate"
        elif stage_now == "rapport":
            decision = "auto_reply"
            reason = "첫 인사·라포 — 약속 제안 없이 인사와 가벼운 질문"
        else:
            decision = "auto_reply"

    loop_guard: dict[str, Any] = {}
    if conv is not None:
        cd = guard_mod.check_cooldown(conn, settings, conversation=conv, platform=p, user_id=str(user_id or conv.get("user_id") or ""))
        since_24h = (now_kst() - timedelta(hours=24)).isoformat(timespec="seconds")
        daily = db.count_user_auto_replies_since(conn, p, str(user_id or conv.get("user_id") or ""), since_24h)
        consecutive = int(conv.get("consecutive_auto_replies") or 0)
        consecutive_exceeded = settings.max_consecutive_auto_replies > 0 and consecutive >= settings.max_consecutive_auto_replies
        daily_exceeded = settings.max_auto_replies_per_user_per_day > 0 and daily >= settings.max_auto_replies_per_user_per_day
        loop_guard = {
            "cooldown_blocked": cd["blocked"],
            "cooldown_remaining_s": cd.get("remaining_s", 0.0),
            "consecutive_auto_replies": consecutive,
            "consecutive_limit": settings.max_consecutive_auto_replies,
            "consecutive_exceeded": consecutive_exceeded,
            "daily_auto_replies": daily,
            "daily_limit": settings.max_auto_replies_per_user_per_day,
            "daily_exceeded": daily_exceeded,
        }
        if decision != "escalate":
            if cd["blocked"]:
                decision = "skip_cooldown"
                reason = f"쿨다운 {cd.get('cooldown_sec')}초 — 남은 {cd.get('remaining_s')}초"
            elif consecutive_exceeded:
                decision = "escalate"
                escalation_triggers.append("consecutive_limit")
                reason = f"연속 자동응답 상한 도달 ({consecutive}/{settings.max_consecutive_auto_replies})"
            elif daily_exceeded:
                decision = "escalate"
                escalation_triggers.append("daily_limit")
                reason = f"유저 일일 자동응답 상한 도달 ({daily}/{settings.max_auto_replies_per_user_per_day})"

    acceptance = guard_mod.detect_appointment_acceptance(masked_text) if masked_text else {"accepted": False, "negative": False, "opt_out": False, "soft_decline": False, "matched": [], "opt_out_matched": [], "time_hints": [], "has_time_hint": False}
    proposed = db.get_proposed_appointment(conn, str(conv.get("conversation_id"))) if conv else None
    would_confirm_appointment = bool(proposed and acceptance.get("accepted"))
    if would_confirm_appointment and decision == "auto_reply":
        decision = "appointment_confirmation"
        reason = "약속 목표 수락 감지 → 확정 + 확정 안내 답장"
    followups_done = int(((proposed or {}).get("meta") or {}).get("decline_followups") or 0)
    would_decline_followup = bool(
        proposed
        and acceptance.get("negative")
        and acceptance.get("soft_decline")
        and not acceptance.get("opt_out")
        and not triggers
        and persona_mod.should_push_on_decline(persona)
        and followups_done < config.MAX_DECLINE_FOLLOWUPS
    )
    if would_decline_followup:
        decision = "appointment_decline_followup"
        reason = f"첫 망설임·거절 → 대안 날짜·장소 제시하며 다시 클로징({persona.get('tone_preset') or 'charming'} 적극 클로징)"
        reply_text = guard_mod.sanitize_outbound(persona_mod.decline_followup_text(persona, proposed), persona, _max_chars(p))
        source = "appointment_declined_followup"
        escalation_triggers = []
        style_applied = []

    d = delay_mod.compute_reply_delay(p, reply_text, settings, persona=persona, override=delay_override)
    profile = delay_mod.resolve_reply_speed(p, settings, persona)
    stage_info = (comp or {}).get("stage") or guard_mod.detect_conversation_stage(
        masked_text,
        prior_customer_texts=_sim_prior_customer_texts(conn, conversation_id, masked_text),
        pacing=persona_mod.pacing_for(persona),
    )
    already_stored = bool(conversation_id and _sim_current_is_stored(conn, conversation_id, masked_text))
    sim_mem = memory_mod.extract_contact_memories(masked_text)
    known_mem = memory_mod.contact_memory_summary(conn, str(conversation_id)) if conversation_id else {"count": 0, "items": [], "grouped": {}, "tags": [], "summary": ""}
    known_pairs = {(i.get("category"), i.get("value")) for i in known_mem.get("items") or []}
    would_step_back = bool(stage_info.get("stage") == "step_back") or decision in ("appointment_step_back",)
    return {
        "ok": True,
        "simulated": True,
        "platform": p,
        "pacing": persona_mod.pacing_for(persona),
        "conversation_stage": stage_info,
        "would_step_back": would_step_back,
        "contact_memory": {
            "extracted": sim_mem,
            "new": [i for i in sim_mem if (i.get("category"), i.get("value")) not in known_pairs],
            "known": known_mem,
        },
        "conversation_id": conversation_id,
        "user_id": user_id,
        "persona_id": persona.get("persona_id"),
        "tone_preset": persona.get("tone_preset"),
        "input": {
            "text_length": len(text or ""),
            "masked_text": masked_text,
            "pii_masked": sanitized["pii_masked"],
            "pii_findings": sanitized["pii_findings"],
            "masked_banned_words": sanitized["masked_banned_words"],
            "banned_hits": sanitized["banned_hits"],
            "abuse_hits": sanitized["abuse_hits"],
            "triggers": triggers,
            "trigger_types": [t["type"] for t in triggers],
        },
        "decision": decision,
        "would_escalate": decision == "escalate",
        "escalation_triggers": escalation_triggers,
        "reply_text": reply_text,
        "reply_source": source,
        "faq_id": (comp or {}).get("faq_id"),
        "faq_name": (comp or {}).get("faq_name"),
        "llm_used": bool((comp or {}).get("llm_used")),
        "llm_provider": (comp or {}).get("llm_provider") or settings.llm_provider(),
        "llm_error": (comp or {}).get("llm_error"),
        "reason": reason,
        "delay_s": d["scheduled_delay_s"],
        "scheduled_delay_s": d["scheduled_delay_s"],
        "delay": _delay_view(d),
        "delay_profile": profile,
        "reply_speed": profile,
        "appointment_acceptance": acceptance,
        "would_confirm_appointment": would_confirm_appointment,
        "would_decline_followup": would_decline_followup,
        "proposed_appointment_id": (proposed or {}).get("appointment_id"),
        "style_applied": style_applied,
        "style_clone": bool(persona.get("style_profile")),
        "has_style_profile": bool(persona.get("style_profile")),
        "loop_guard": loop_guard,
        "is_sample_llm_free": not settings.llm_provider(),
    }


def list_escalations(conn: Any, settings: Any, *, status: str = "open", platform: str = "all", limit: int = 50) -> dict[str, Any]:
    rows = db.list_escalations_db(conn, status=None if status == "all" else status, platform=platform, limit=max(1, min(200, int(limit or 50))))
    return {"ok": True, "count": len(rows), "escalations": [_escalation_view(r) for r in rows]}


def resolve_escalation(conn: Any, settings: Any, escalation_id: str, *, resolution_note: str = "", resolved_by: str = "operator") -> dict[str, Any]:
    esc = db.get_escalation(conn, str(escalation_id or ""))
    if esc is None:
        return {"ok": False, "error": "EscalationNotFound", "message": f"에스컬레이션을 찾을 수 없습니다: {escalation_id}"}
    if esc.get("status") == "resolved":
        return {"ok": True, "already_resolved": True, "escalation": _escalation_view(esc)}
    db.update_escalation(
        conn,
        escalation_id,
        status="resolved",
        resolved_at=now_iso(),
        resolved_by=str(resolved_by or "operator"),
        resolution_note=str(resolution_note or ""),
    )
    conv_id = str(esc.get("conversation_id") or "")
    remaining_open = 0
    if conv_id:
        remaining = db.list_escalations_db(conn, status="open", conversation_id=conv_id, limit=100)
        remaining_open = len(remaining)
        db.update_conversation(conn, conv_id, consecutive_auto_replies=0, status=("escalated" if remaining_open else "open"))
    updated = db.get_escalation(conn, escalation_id) or esc
    return {
        "ok": True,
        "already_resolved": False,
        "escalation": _escalation_view(updated),
        "conversation_id": conv_id,
        "conversation_consecutive_reset": True,
        "remaining_open_escalations": remaining_open,
    }


def set_auto_reply_mode(conn: Any, settings: Any, mode: str = "auto", reason: str = "") -> dict[str, Any]:
    m = str(mode or "").strip().lower()
    if m not in config.AUTO_REPLY_MODES:
        return {"ok": False, "error": "InvalidMode", "message": f"mode 는 {config.AUTO_REPLY_MODES} 중 하나여야 합니다 ({mode!r})"}
    prev = auto_reply_mode_info(conn, settings)
    db.set_state(conn, "auto_reply_mode", m)
    db.set_state(conn, "auto_reply_mode_reason", str(reason or ""))
    db.set_state(conn, "auto_reply_mode_updated_at", now_iso())
    return {
        "ok": True,
        "mode": m,
        "previous_mode": prev["mode"],
        "previous_source": prev["source"],
        "source": "runtime_state",
        "reason": str(reason or ""),
        "updated_at": now_iso(),
        "note": "off 이면 수신 메시지는 저장만 되고 자동응답하지 않습니다. auto 는 24시간 자동응답 모드(실발송은 TALKBRIDGE_ENABLE_LIVE=1 필요)입니다.",
    }


def set_kill_switch(conn: Any, settings: Any, enabled: bool = True, reason: str = "") -> dict[str, Any]:
    db.set_state(conn, "kill_switch", "1" if enabled else "0")
    if enabled:
        db.set_state(conn, "kill_switch_since", now_iso())
        db.set_state(conn, "kill_switch_reason", str(reason or ""))
    else:
        db.set_state(conn, "kill_switch_since", "")
        db.set_state(conn, "kill_switch_reason", f"해제: {reason}" if reason else "해제")
    reasons = guard_mod.kill_switch_reasons(conn, settings)
    return {
        "ok": True,
        "kill_switch": {
            "active": bool(reasons),
            "enabled_db": bool(enabled),
            "reasons": reasons,
            "env_kill_switch": bool(settings.kill_switch),
            "stop_file": str(settings.stop_file) if settings.stop_file else None,
            "stop_file_active": settings.stop_file_active(),
            "reason": str(reason or ""),
            "updated_at": now_iso(),
        },
        "note": "킬 스위치가 켜지면 수신 메시지 저장 외의 자동응답·답장 발송·캘린더 등록이 모두 차단됩니다. 드라이런 조회·시뮬레이션은 계속 가능합니다.",
    }


def get_cost_report(conn: Any, settings: Any, *, days: int = 7, platform: str = "all", detailed: bool = False) -> dict[str, Any]:
    days = max(1, min(90, int(days or 7)))
    since_day = (now_kst().date() - timedelta(days=days - 1)).isoformat()
    entries = db.list_cost_entries(conn, since_day=since_day, platform=None if platform in (None, "", "all") else platform, limit=5000)
    by_day: dict[str, dict[str, Any]] = {}
    by_operation: dict[str, dict[str, Any]] = {}
    by_platform: dict[str, float] = {}
    total = 0.0
    today = today_str()
    today_total = 0.0
    for e in entries:
        amt = float(e.get("amount_usd") or 0.0)
        total += amt
        day = str(e.get("day") or "")
        row = by_day.setdefault(day, {"day": day, "total_usd": 0.0, "by_platform": {}, "entries": 0})
        row["total_usd"] = round(row["total_usd"] + amt, 6)
        row["by_platform"][e["platform"]] = round(row["by_platform"].get(e["platform"], 0.0) + amt, 6)
        row["entries"] += 1
        op_key = f"{e['platform']}:{e['operation']}"
        op = by_operation.setdefault(op_key, {"platform": e["platform"], "operation": e["operation"], "units": 0.0, "amount_usd": 0.0, "count": 0, "unit_cost_usd": float(e.get("unit_cost_usd") or 0.0)})
        op["units"] = round(op["units"] + float(e.get("units") or 0.0), 3)
        op["amount_usd"] = round(op["amount_usd"] + amt, 6)
        op["count"] += 1
        by_platform[e["platform"]] = round(by_platform.get(e["platform"], 0.0) + amt, 6)
        if day == today:
            today_total += amt
    budget = float(settings.x_daily_budget_usd)
    spent_today = db.cost_spent_on_day(conn, "x")
    result: dict[str, Any] = {
        "ok": True,
        "days": days,
        "since_day": since_day,
        "platform": platform or "all",
        "is_estimate": True,
        "unit_costs_usd": dict(x_adapter.UNIT_COSTS_USD),
        "cost_note": x_adapter.COST_NOTE,
        "total_usd": round(total, 6),
        "today": {"day": today, "total_usd": round(today_total, 6)},
        "by_platform": by_platform,
        "by_day": [by_day[k] for k in sorted(by_day.keys())],
        "by_operation": list(by_operation.values()),
        "x_budget": {
            "daily_budget_usd": budget,
            "spent_today_usd": round(spent_today, 6),
            "remaining_today_usd": None if budget <= 0 else round(max(0.0, budget - spent_today), 6),
            "utilization_pct": round((spent_today / budget) * 100.0, 1) if budget > 0 else None,
            "cap_hit": spent_today >= budget > 0,
            "unlimited": budget <= 0,
            "day": today,
            "env_x_daily_budget_usd": budget,
        },
        "entries_count": len(entries),
    }
    if detailed:
        result["entries"] = entries[:500]
    return result


def get_status(conn: Any, settings: Any) -> dict[str, Any]:
    kill = guard_mod.kill_switch_reasons(conn, settings)
    mode_info = auto_reply_mode_info(conn, settings)
    speed = reply_speed_report(conn, settings)
    counts = db.get_counts(conn)
    spent = db.cost_spent_on_day(conn, "x")
    budget = float(settings.x_daily_budget_usd)
    line_gate = _send_gate_reasons(conn, settings, "line")
    x_gate = _send_gate_reasons(conn, settings, "x")
    kakao_gate = _send_gate_reasons(conn, settings, "kakao_biz")
    return {
        "ok": True,
        "server": config.APP_NAME,
        "version": __version__,
        "time": now_iso(),
        "platforms": {
            "line": {"configured": settings.line_configured(), "channel_secret_set": bool(settings.line_channel_secret), "missing": settings.platform_missing("line")},
            "x": {
                "configured": settings.x_configured(),
                "bearer_set": bool(settings.x_bearer_token),
                "oauth1_configured": settings.x_oauth1_configured(),
                "bot_user_id_set": bool(settings.x_bot_user_id),
                "auth_mode": settings.x_auth_mode,
                "missing": settings.platform_missing("x"),
            },
            "kakao_biz": {
                "configured": settings.kakao_configured(),
                "skill_configured": settings.kakao_skill_configured(),
                "outbound_configured": settings.kakao_outbound_configured(),
                "provider": (settings.kakao_provider or None),
                "bot_id_set": bool(settings.kakao_bot_id),
                "channel_id_set": bool(settings.kakao_channel_id),
                "webhook_secret_set": bool(settings.kakao_webhook_secret),
                "webhook_path": "/webhook/kakao",
                "missing": settings.platform_missing("kakao_biz"),
            },
        },
        "llm": {
            "provider": settings.llm_provider(),
            "provider_pref": settings.llm_provider_pref,
            "openai_key_set": bool(settings.openai_api_key),
            "gemini_key_set": bool(settings.gemini_api_key),
            "openai_model": settings.openai_model,
            "gemini_model": settings.gemini_model,
        },
        "google_calendar": {"configured": settings.google_calendar_configured(), "calendar_id": settings.google_calendar_calendar_id()},
        "auto_reply": {"mode": mode_info["mode"], "source": mode_info["source"], "env_auto_reply": bool(settings.auto_reply), "reason": mode_info.get("reason") or ""},
        "kill_switch": {"active": bool(kill), "reasons": kill},
        "live_gate": {
            "enable_live": settings.enable_live,
            "offline": settings.offline,
            "stop_file": str(settings.stop_file) if settings.stop_file else None,
            "stop_file_active": settings.stop_file_active(),
            "line_live_ready": len(line_gate) == 0,
            "x_live_ready": len(x_gate) == 0,
            "kakao_biz_live_ready": len(kakao_gate) == 0,
            "line_blocked_reasons": line_gate,
            "x_blocked_reasons": x_gate,
            "kakao_biz_blocked_reasons": kakao_gate,
            "dry_run": not (len(line_gate) == 0 or len(x_gate) == 0 or len(kakao_gate) == 0),
        },
        "x_budget": {
            "daily_budget_usd": budget,
            "spent_today_usd": round(spent, 6),
            "remaining_today_usd": None if budget <= 0 else round(max(0.0, budget - spent), 6),
            "utilization_pct": round((spent / budget) * 100.0, 1) if budget > 0 else None,
            "cap_hit": spent >= budget > 0,
            "unlimited": budget <= 0,
            "unit_costs_usd": dict(x_adapter.UNIT_COSTS_USD),
        },
        "reply_speed": speed,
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
        "tone_presets": [
            {"preset_id": p.get("preset_id"), "emoji": p.get("emoji"), "ko": p.get("ko"), "label": p.get("label")}
            for p in persona_mod.concept_presets()
        ],
        "guard_limits": {
            "max_consecutive_auto_replies": settings.max_consecutive_auto_replies,
            "max_auto_replies_per_user_per_day": settings.max_auto_replies_per_user_per_day,
            "cooldown_sec": settings.cooldown_sec,
            "unanswered_escalate_after": settings.unanswered_escalate_after,
            "escalation_ack_enabled": settings.escalation_ack_enabled,
            "escalate_on_no_faq": settings.escalate_on_no_faq,
        },
        "counts": counts,
        "db_path": str(settings.db_path),
        "reports_dir": str(settings.reports_dir),
        "ics_dir": str(settings.ics_dir),
        "is_sample": bool(counts.get("sample_conversations", 0) > 0),
    }


def get_talkbridge_status(conn: Any, settings: Any, *, include_recent: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": True,
        "server": config.APP_NAME,
        "version": __version__,
        "time": now_iso(),
        "settings": settings.public_view(),
        "counts": db.get_counts(conn),
        "reply_speed": reply_speed_report(conn, settings),
        "auto_reply": auto_reply_mode_info(conn, settings),
        "kill_switch_reasons": guard_mod.kill_switch_reasons(conn, settings),
        "personas": [{"persona_id": p["persona_id"], "name": p.get("name"), "tone_preset": p.get("tone_preset"), "pacing": p.get("pacing") or "", "effective_pacing": persona_mod.pacing_for(p), "enabled": p.get("enabled"), "has_style_profile": bool(p.get("style_profile"))} for p in db.list_personas(conn)],
    }
    if include_recent:
        recent = db.list_conversations(conn, limit=5)
        out["recent_conversations"] = [
            {
                "conversation_id": c["conversation_id"],
                "platform": c["platform"],
                "user_name": c.get("user_name"),
                "status": c["status"],
                "last_message": c.get("last_message"),
                "message_counts": c.get("message_counts"),
            }
            for c in recent
        ]
        out["recent_escalations"] = [_escalation_view(e) for e in db.list_escalations_db(conn, status="all", limit=5)]
        out["recent_appointments"] = [_appointment_view(a) for a in db.list_appointments_db(conn, limit=5)]
        try:
            out["last_worker_run"] = json.loads(db.get_state(conn, "last_worker_run") or "null")
        except ValueError:
            out["last_worker_run"] = None
    return out


def list_contact_memory(
    conn: Any,
    settings: Any,
    *,
    conversation_id: Optional[str] = None,
    category: Optional[str] = None,
    limit: int = 200,
) -> dict[str, Any]:
    """상대 정보 메모(contact_memory) 목록 — 대화 중 자동 추출된 직업·관심사·취향·선호 시간대·지역·니즈."""
    rows = db.list_contact_memory_db(
        conn,
        conversation_id=conversation_id,
        category=None if (not category or category == "all") else category,
        limit=max(1, min(500, int(limit or 200))),
    )
    grouped: dict[str, list[str]] = {}
    for r in rows:
        grouped.setdefault(str(r.get("category") or "note"), []).append(str(r.get("value") or ""))
    summary = ""
    if conversation_id:
        info = memory_mod.contact_memory_summary(conn, str(conversation_id))
        summary = info.get("summary") or ""
    return {
        "ok": True,
        "count": len(rows),
        "conversation_id": conversation_id,
        "category": category or "all",
        "items": rows,
        "grouped": grouped,
        "category_labels": dict(memory_mod.CATEGORY_LABELS),
        "summary": summary,
        "note": "대화 중 상대 메시지에서 자동 추출된 정보 메모입니다(무거운 외부 CRM 없이 규칙 기반으로 동작). LLM 시스템 프롬프트에 주입되어 맞춤 대화에 활용됩니다.",
    }


def delete_contact_memory(conn: Any, settings: Any, memory_id: int) -> dict[str, Any]:
    """상대 정보 메모 1건 삭제."""
    row = db.get_contact_memory(conn, int(memory_id))
    if row is None:
        return {"ok": False, "error": "ContactMemoryNotFound", "message": f"메모를 찾을 수 없습니다: {memory_id}"}
    deleted = db.delete_contact_memory_db(conn, int(memory_id))
    return {"ok": True, "deleted": deleted, "memory_id": int(memory_id), "deleted_item": row}


def get_channel_status(conn: Any, settings: Any) -> dict[str, Any]:
    """채널별 연결 상태 — LINE · X · 카카오톡 비즈니스(오픈빌더 스킬 + 상담톡/알림톡 딜러사) + 컨셉 프리셋 요약.

    비밀 값(토큰·시크릿·API 키)은 노출하지 않고 설정 여부·누락 항목·웹훅 경로·실발송 가능 여부만 돌려준다.
    """
    kill = guard_mod.kill_switch_reasons(conn, settings)
    mode_info = auto_reply_mode_info(conn, settings)

    def _gate(platform: str) -> list[str]:
        return _send_gate_reasons(conn, settings, platform)

    line_gate = _gate("line")
    x_gate = _gate("x")
    kakao_gate = _gate("kakao_biz")
    channels: dict[str, Any] = {
        "line": {
            "platform": "line",
            "label": "LINE 공식계정 (Messaging API)",
            "configured": settings.line_configured(),
            "missing": settings.platform_missing("line"),
            "webhook_path": "/webhooks/line",
            "webhook_signature": "X-Line-Signature",
            "live_ready": len(line_gate) == 0,
            "blocked_reasons": line_gate,
        },
        "x": {
            "platform": "x",
            "label": "X (트위터) API v2",
            "configured": settings.x_configured(),
            "bearer_set": bool(settings.x_bearer_token),
            "oauth1_configured": settings.x_oauth1_configured(),
            "missing": settings.platform_missing("x"),
            "webhook_path": "/webhooks/x",
            "webhook_signature": "x-twitter-webhooks-signature",
            "live_ready": len(x_gate) == 0,
            "blocked_reasons": x_gate,
        },
        "kakao_biz": {
            "platform": "kakao_biz",
            "label": "카카오톡 비즈니스 (오픈빌더 스킬 서버 + 상담톡/알림톡 딜러사)",
            "configured": settings.kakao_configured(),
            "skill_configured": settings.kakao_skill_configured(),
            "outbound_configured": settings.kakao_outbound_configured(),
            "provider": settings.kakao_provider or None,
            "providers_supported": list(config.KAKAO_PROVIDERS),
            "bot_id_set": bool(settings.kakao_bot_id),
            "channel_id_set": bool(settings.kakao_channel_id),
            "sender_key_set": bool(settings.kakao_sender_key),
            "webhook_secret_set": bool(settings.kakao_webhook_secret),
            "missing": settings.platform_missing("kakao_biz"),
            "webhook_path": "/webhook/kakao",
            "webhook_alias": "/webhooks/kakao",
            "skill_format": "kakaotalk.openbuilder.skill.v2.0 (simpleText + quickReplies)",
            "skill_timeout_s": config.DEFAULT_KAKAO_SKILL_TIMEOUT_S,
            "live_ready": len(kakao_gate) == 0,
            "blocked_reasons": kakao_gate,
            "notice": kakao_adapter.PRIVATE_KAKAO_NOTICE,
            "note": "오픈빌더 스킬 요청(inbound)은 스킬 응답 본문이 곧 답장이고, 상담톡·알림톡 아웃바운드는 딜러사 API(Solapi/NHN/Bizmsg/범용 REST)로 발송합니다. 기본은 드라이런입니다.",
        },
    }
    return {
        "ok": True,
        "server": config.APP_NAME,
        "version": __version__,
        "time": now_iso(),
        "channels": channels,
        "configured_platforms": settings.configured_platforms(),
        "live_gate": {
            "enable_live": settings.enable_live,
            "offline": settings.offline,
            "kill_switch_active": bool(kill),
            "kill_switch_reasons": kill,
            "auto_reply_mode": mode_info["mode"],
            "dry_run": not (len(line_gate) == 0 or len(x_gate) == 0 or len(kakao_gate) == 0),
            "note": "실발송·스킬 라이브 응답은 TALKBRIDGE_ENABLE_LIVE=1 + 킬 스위치 해제 + 자격증명이 있어야만 일어납니다.",
        },
        "tone_presets": [
            {
                "preset_id": p.get("preset_id"),
                "emoji": p.get("emoji"),
                "ko": p.get("ko"),
                "label": p.get("label"),
                "push_on_decline": p.get("push_on_decline"),
                "calendar_title_template": p.get("calendar_title_template"),
                "calendar_location_template": p.get("calendar_location_template"),
                "scenario_examples": p.get("scenario_examples"),
            }
            for p in persona_mod.concept_presets()
        ],
        "default_tone_preset": persona_mod.DEFAULT_TONE_PRESET,
    }


def list_concept_presets(conn: Any = None, settings: Any = None) -> dict[str, Any]:
    """실전 컨셉 프리셋 전체 — 시스템 프롬프트·추천 캘린더 일정 제목/장소 템플릿·시뮬레이터 시나리오 예시."""
    presets = persona_mod.concept_presets()
    return {
        "ok": True,
        "default_preset": persona_mod.DEFAULT_TONE_PRESET,
        "count": len(presets),
        "presets": presets,
        "note": "configure_persona(tone_preset=..., pacing=fast|normal|slow) 로 전환합니다. sales 는 charming 과 같은 동작이고, clinic·shop 은 fast(1~2턴 안내), charming·sales·friendly 는 normal(3~4턴), flirt 는 slow(4~5턴 이상 뜸들이기)가 기본 호흡입니다. 대화 중 추출되는 상대 정보는 contact_memory(list_contact_memory)에 쌓여 맞춤 대화와 보고서에 활용됩니다.",
    }


def summarize_conversation_report(conn: Any, settings: Any, conversation_id: str, *, use_llm: Optional[bool] = None) -> dict[str, Any]:
    if db.get_conversation(conn, str(conversation_id or "")) is None:
        return {"ok": False, "error": "ConversationNotFound", "message": f"대화를 찾을 수 없습니다: {conversation_id}"}
    return report_mod.build_conversation_report(conn, settings, str(conversation_id), use_llm=use_llm)
