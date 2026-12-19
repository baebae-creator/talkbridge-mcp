"""LINE Messaging API 어댑터.

- `X-Line-Signature` 검증: HMAC-SHA256(channel secret, raw body) → base64, 상수시간 비교
- 답장: POST /v2/bot/message/reply (replyToken — 무료, 1회용)
- 푸시: POST /v2/bot/message/push (replyToken 만료/없음 또는 긴 지연 push 폴백 시)
- 웹훅 이벤트 파싱 → 공통 이벤트 dict 로 정규화

LINE 은 답장·푸시 자체에 API 비용이 없습니다(채널 무료 메시지 한도 내).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

from . import base
from .base import ApiError, NotConfiguredError, http_request  # noqa: F401 - 테스트에서 line.http_request 도 monkeypatch 가능

REPLY_PATH = "/v2/bot/message/reply"
PUSH_PATH = "/v2/bot/message/push"
MAX_TEXT_CHARS = 5000


def _b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def verify_signature(channel_secret: str, body: bytes, signature: str) -> bool:
    """`X-Line-Signature` = base64(HMAC-SHA256(channel_secret, body)) 상수시간 비교."""
    secret = str(channel_secret or "")
    sig = str(signature or "").strip()
    if not secret or not sig:
        return False
    if isinstance(body, str):
        body = body.encode("utf-8")
    expected = _b64e(hmac.new(secret.encode("utf-8"), body or b"", hashlib.sha256).digest())
    return hmac.compare_digest(expected, sig)


def make_signature(channel_secret: str, body: bytes) -> str:
    """테스트·데모용 서명 생성 헬퍼(서버 내부에서는 검증만 사용)."""
    if isinstance(body, str):
        body = body.encode("utf-8")
    return _b64e(hmac.new(str(channel_secret).encode("utf-8"), body or b"", hashlib.sha256).digest())


def _ts_to_iso(ms: Any) -> str:
    try:
        from datetime import datetime, timezone

        return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def parse_webhook(payload: Any, *, is_sample: bool = False) -> list[dict[str, Any]]:
    """LINE 웹훅 페이로드를 공통 이벤트 dict 목록으로 정규화한다.

    반환 이벤트 필드: platform, event_id, event_type, user_id, user_name, thread_id,
    push_to, source_type, text, message_id, reply_token, timestamp, is_self, is_text,
    is_sample, raw.
    """
    if isinstance(payload, (bytes, bytearray)):
        payload = json.loads((payload or b"{}").decode("utf-8"))
    if not isinstance(payload, dict):
        return []
    out: list[dict[str, Any]] = []
    for event in payload.get("events") or []:
        if not isinstance(event, dict):
            continue
        source = event.get("source") or {}
        etype = str(event.get("type") or "unsupported")
        message = event.get("message") or {}
        msg_type = str(message.get("type") or "")
        source_user = str(source.get("userId") or "")
        source_group = str(source.get("groupId") or source.get("roomId") or "")
        user_id = source_user or source_group
        thread_id = source_group or source_user
        push_to = source_group or source_user
        webhook_event_id = str(event.get("webhookEventId") or "")
        message_id = str(message.get("id") or "")
        ts_ms = event.get("timestamp")
        if webhook_event_id:
            event_id = webhook_event_id if webhook_event_id.startswith("line-") else f"line-{webhook_event_id}"
        elif message_id:
            event_id = f"line-msg-{message_id}"
        else:
            event_id = f"line-{etype}-{user_id}-{ts_ms or ''}"

        if etype in ("message",):
            is_text = msg_type == "text"
            text = str(message.get("text") or "") if is_text else ""
            event_type = "message"
        elif etype in ("follow", "unfollow", "join", "leave", "postback"):
            is_text = False
            text = str(event.get("postback", {}).get("data") or "") if etype == "postback" else ""
            event_type = etype
        else:
            is_text = False
            text = ""
            event_type = "unsupported"

        out.append(
            {
                "platform": "line",
                "event_id": event_id,
                "event_type": event_type,
                "user_id": user_id,
                "user_name": str(event.get("user_name") or ""),
                "thread_id": thread_id,
                "push_to": push_to,
                "source_type": str(source.get("type") or ""),
                "text": text,
                "message_id": message_id,
                "reply_token": str(event.get("replyToken") or ""),
                "timestamp": _ts_to_iso(ts_ms),
                "is_self": False,
                "is_text": is_text,
                "is_sample": bool(is_sample or event.get("is_sample")),
                "raw": event,
            }
        )
    return out


def _post_message(
    settings: Any,
    path: str,
    body: dict[str, Any],
    timeout: int = 15,
) -> dict[str, Any]:
    token = getattr(settings, "line_channel_access_token", "")
    if not token:
        raise NotConfiguredError("TALKBRIDGE_LINE_CHANNEL_ACCESS_TOKEN 이 비어 있습니다.")
    url = f"{getattr(settings, 'line_base_url', 'https://api.line.me').rstrip('/')}{path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=UTF-8",
        "User-Agent": getattr(settings, "user_agent", base.__name__),
    }
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    status, raw = http_request("POST", url, headers=headers, data=payload, timeout=timeout)
    if status >= 400:
        text = raw.decode("utf-8", "replace") if raw else ""
        raise ApiError(f"LINE {path} 오류 {status}: {text[:300]}", status=status, body=text)
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    except (ValueError, UnicodeDecodeError):
        parsed = {}
    return parsed if isinstance(parsed, dict) else {}


def _truncate(text: str) -> str:
    text = str(text or "")
    return text if len(text) <= MAX_TEXT_CHARS else text[: MAX_TEXT_CHARS - 1] + "…"


def reply(settings: Any, reply_token: str, text: str, timeout: int = 15) -> dict[str, Any]:
    """replyToken 으로 무료 답장 — POST /v2/bot/message/reply."""
    if not str(reply_token or "").strip():
        raise ApiError("replyToken 이 비어 있습니다.")
    body = {"replyToken": str(reply_token), "messages": [{"type": "text", "text": _truncate(text)}]}
    res = _post_message(settings, REPLY_PATH, body, timeout=timeout)
    return {"ok": True, "status": 200, "channel": "reply", "response": res}


def push(settings: Any, to: str, text: str, timeout: int = 15) -> dict[str, Any]:
    """푸시 메시지 — POST /v2/bot/message/push (replyToken 없음/만료·긴 지연 폴백)."""
    if not str(to or "").strip():
        raise ApiError("push 대상(to)이 비어 있습니다.")
    body = {"to": str(to), "messages": [{"type": "text", "text": _truncate(text)}]}
    res = _post_message(settings, PUSH_PATH, body, timeout=timeout)
    return {"ok": True, "status": 200, "channel": "push", "response": res}


def send(
    settings: Any,
    *,
    text: str,
    reply_token: str = "",
    to: str = "",
    prefer_reply: bool = True,
    use_push_fallback: bool = False,
    timeout: int = 15,
) -> dict[str, Any]:
    """replyToken 이 있고 push 폴백이 필요 없으면 reply(무료) → 아니면 push."""
    token = str(reply_token or "").strip()
    use_reply = bool(prefer_reply and token and not use_push_fallback)
    if use_reply:
        res = reply(settings, token, text, timeout=timeout)
        res["push_fallback"] = False
        return res
    if not str(to or "").strip():
        raise ApiError("replyToken 이 없고 push 대상(to)도 비어 있습니다.")
    res = push(settings, to, text, timeout=timeout)
    res["push_fallback"] = bool(token) or use_push_fallback
    return res
