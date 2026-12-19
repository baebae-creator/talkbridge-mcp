"""X (Twitter) API v2 어댑터.

- 멘션 조회:   GET  /2/users/:id/mentions
- DM 조회:     GET  /2/dm_events  (event_types=MessageCreate)
- 멘션 답글:   POST /2/tweets              {"reply": {"in_reply_to_tweet_id": ...}, "text": ...}
- DM 발송:     POST /2/dm_conversations/with/:participant_id/messages  {"text": ...}
- 인증: OAuth 2.0 Bearer (TALKBRIDGE_X_BEARER_TOKEN) 또는 OAuth 1.0a HMAC-SHA1 서명
  (TALKBRIDGE_X_CONSUMER_KEY / CONSUMER_SECRET / ACCESS_TOKEN / ACCESS_TOKEN_SECRET)
- 웹훅(Account Activity) 서명 검증(x-twitter-webhooks-signature) · CRC 응답(sha256=...)
- API 크레딧 단가 추정 기록: DM 수신 $0.010, DM 발신 $0.015, 멘션 답글 $0.010, 멘션 조회 $0.005 등

비용은 2025~2026 공개 요금을 바탕으로 한 *추정치*이며 실제 청구는 X 개발자 콘솔에서 확인해야 합니다.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import urllib.parse
import uuid
from typing import Any

from . import base
from .base import ApiError, NotConfiguredError, http_request, parse_json_body

# X API v2 유료 단가 추정치 (USD / 1 unit)
UNIT_COSTS_USD: dict[str, float] = {
    "mention_read": 0.005,   # 멘션(포스트) 조회 1건
    "mention_reply": 0.010,  # 멘션 답글(포스트 작성) 1건
    "dm_receive": 0.010,     # DM 이벤트 수신 1건
    "dm_send": 0.015,        # DM 발신 1건
    "post_read": 0.005,
    "user_lookup": 0.010,
}
COST_NOTE = "X API v2 유료 단가는 추정치(공개 요금 기반)이며 실제 청구액은 X 개발자 콘솔에서 확인하세요."
INGRESS_OPERATION = {"mention": "mention_read", "dm": "dm_receive"}
EGRESS_OPERATION = {"mention": "mention_reply", "dm": "dm_send"}

MAX_TWEET_CHARS = 280


# ---------------------------------------------------------------------------
# 인증 (OAuth 2.0 Bearer / OAuth 1.0a HMAC-SHA1)
# ---------------------------------------------------------------------------
def _pct(value: Any) -> str:
    """RFC 3986 percent-encoding (RFC 5849 §3.6)."""
    return urllib.parse.quote(str(value), safe="-._~")


def oauth1_header(
    settings: Any,
    method: str,
    url: str,
    *,
    nonce: str | None = None,
    timestamp: str | int | None = None,
) -> str:
    """OAuth 1.0a HMAC-SHA1 Authorization 헤더를 만든다(JSON 본문은 서명 대상 파라미터에 포함하지 않음)."""
    nonce = str(nonce or uuid.uuid4().hex)
    ts = str(timestamp if timestamp is not None else int(time.time()))
    parts = urllib.parse.urlsplit(url)
    base_url = f"{parts.scheme}://{parts.netloc}{parts.path}"
    query_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)

    oauth_params = {
        "oauth_consumer_key": settings.x_consumer_key,
        "oauth_nonce": nonce,
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": ts,
        "oauth_token": settings.x_access_token,
        "oauth_version": "1.0",
    }
    all_pairs = [(k, v) for k, v in query_pairs] + list(oauth_params.items())
    sorted_pairs = sorted(all_pairs, key=lambda kv: (_pct(kv[0]), _pct(kv[1])))
    normalized = "&".join(f"{_pct(k)}={_pct(v)}" for k, v in sorted_pairs)
    base_string = "&".join([method.upper(), _pct(base_url), _pct(normalized)])
    signing_key = f"{_pct(settings.x_consumer_secret)}&{_pct(settings.x_access_token_secret)}"
    digest = hmac.new(signing_key.encode("utf-8"), base_string.encode("utf-8"), hashlib.sha1).digest()
    signature = base64.b64encode(digest).decode("ascii")

    header_params = dict(oauth_params, oauth_signature=signature)
    return "OAuth " + ", ".join(f'{_pct(k)}="{_pct(v)}"' for k, v in sorted(header_params.items()))


def auth_headers(settings: Any, method: str, url: str, *, prefer: str = "bearer") -> dict[str, str]:
    """인증 헤더 선택 — TALKBRIDGE_X_AUTH_MODE(auto|bearer|oauth1).

    prefer: 'bearer'(읽기 기본: 앱 전용 토큰) | 'oauth1'(쓰기 기본: 사용자 컨텍스트).
    """
    mode = str(getattr(settings, "x_auth_mode", "auto") or "auto").lower()
    bearer = getattr(settings, "x_bearer_token", "")
    oauth1_ok = bool(getattr(settings, "x_oauth1_configured", lambda: False)())

    if mode == "bearer":
        if not bearer:
            raise NotConfiguredError("TALKBRIDGE_X_BEARER_TOKEN 이 비어 있습니다.")
        return {"Authorization": f"Bearer {bearer}"}
    if mode == "oauth1":
        if not oauth1_ok:
            raise NotConfiguredError("X OAuth 1.0a 자격증명 4종이 비어 있습니다.")
        return {"Authorization": oauth1_header(settings, method, url)}

    if prefer == "oauth1" and oauth1_ok:
        return {"Authorization": oauth1_header(settings, method, url)}
    if bearer:
        return {"Authorization": f"Bearer {bearer}"}
    if oauth1_ok:
        return {"Authorization": oauth1_header(settings, method, url)}
    raise NotConfiguredError("X API 자격증명이 없습니다(TALKBRIDGE_X_BEARER_TOKEN 또는 OAuth 1.0a 4종).")


def _api_request(
    settings: Any,
    method: str,
    path: str,
    *,
    query: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    prefer: str = "bearer",
    timeout: int = 15,
) -> Any:
    base_url = str(getattr(settings, "x_api_base", "https://api.x.com")).rstrip("/")
    url = f"{base_url}{path}"
    if query:
        qs = base.build_query(query)
        if qs:
            url = f"{url}?{qs}"
    headers: dict[str, str] = {"User-Agent": getattr(settings, "user_agent", "talkbridge-mcp")}
    headers.update(auth_headers(settings, method, url, prefer=prefer))
    data: bytes | None = None
    if body is not None:
        headers["Content-Type"] = "application/json; charset=UTF-8"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    status, raw = http_request(method, url, headers=headers, data=data, timeout=timeout)
    return parse_json_body(status, raw, "X API")


# ---------------------------------------------------------------------------
# 이벤트 정규화
# ---------------------------------------------------------------------------
def _mention_event(
    tweet: dict[str, Any],
    *,
    author: dict[str, Any] | None = None,
    bot_user_id: str = "",
    is_sample: bool = False,
) -> dict[str, Any]:
    author = author or {}
    author_id = str(tweet.get("author_id") or tweet.get("user_id") or author.get("id") or "")
    tweet_id = str(tweet.get("id") or tweet.get("id_str") or "")
    thread_id = str(tweet.get("conversation_id") or tweet.get("thread_id") or tweet.get("in_reply_to_status_id_str") or tweet_id)
    is_self = bool(tweet.get("is_self")) or bool(bot_user_id and author_id and author_id == str(bot_user_id))
    user_name = str(
        tweet.get("author_name")
        or author.get("name")
        or author.get("username")
        or tweet.get("author_username")
        or author_id
    )
    username = str(tweet.get("author_username") or author.get("username") or "")
    return {
        "platform": "x",
        "event_id": str(tweet.get("event_id") or f"x-mention-{tweet_id}"),
        "event_type": "mention",
        "user_id": author_id,
        "user_name": user_name,
        "username": username,
        "thread_id": thread_id,
        "tweet_id": tweet_id,
        "text": str(tweet.get("text") or tweet.get("full_text") or ""),
        "reply_token": "",
        "timestamp": str(tweet.get("created_at") or ""),
        "is_self": is_self,
        "is_text": True,
        "is_sample": bool(is_sample or tweet.get("is_sample")),
        "raw": tweet,
    }


def _dm_event(
    dm: dict[str, Any],
    *,
    sender: dict[str, Any] | None = None,
    bot_user_id: str = "",
    is_sample: bool = False,
) -> dict[str, Any]:
    sender = sender or {}
    sender_id = str(dm.get("sender_id") or dm.get("user_id") or sender.get("id") or "")
    dm_id = str(dm.get("id") or dm.get("id_str") or "")
    is_self = bool(dm.get("is_self")) or bool(bot_user_id and sender_id and sender_id == str(bot_user_id))
    recipient_id = str(dm.get("recipient_id") or "")
    counterpart_id = recipient_id if (is_self and recipient_id) else sender_id
    thread_id = str(dm.get("dm_conversation_id") or dm.get("conversation_id") or f"dm-{counterpart_id}")
    user_name = str(dm.get("sender_name") or sender.get("name") or sender.get("username") or dm.get("sender_username") or counterpart_id)
    username = str(dm.get("sender_username") or sender.get("username") or "")
    return {
        "platform": "x",
        "event_id": str(dm.get("event_id") or f"x-dm-{dm_id}"),
        "event_type": "dm",
        "user_id": counterpart_id,
        "user_name": user_name,
        "username": username,
        "thread_id": thread_id,
        "tweet_id": "",
        "text": str(dm.get("text") or ""),
        "reply_token": "",
        "timestamp": str(dm.get("created_at") or ""),
        "is_self": is_self,
        "is_text": True,
        "is_sample": bool(is_sample or dm.get("is_sample")),
        "raw": dm,
    }


def parse_webhook(payload: Any, *, is_sample: bool = False, bot_user_id: str = "") -> list[dict[str, Any]]:
    """X 웹훅(Account Activity) 또는 간단한 샘플 형식({"mentions": [...], "dms": [...]})을 정규화."""
    if isinstance(payload, (bytes, bytearray)):
        payload = json.loads((payload or b"{}").decode("utf-8"))
    if not isinstance(payload, dict):
        return []
    events: list[dict[str, Any]] = []
    for_user = str(payload.get("for_user_id") or bot_user_id or "")

    # 1) 간단 형식(샘플·테스트·수동 입력)
    for item in payload.get("mentions") or []:
        if isinstance(item, dict):
            events.append(_mention_event(item, bot_user_id=for_user, is_sample=True if is_sample else bool(item.get("is_sample"))))
    for item in payload.get("dms") or []:
        if isinstance(item, dict):
            events.append(_dm_event(item, bot_user_id=for_user, is_sample=True if is_sample else bool(item.get("is_sample"))))

    # 2) Account Activity API 형식
    users: dict[str, dict[str, Any]] = {}
    for u in (payload.get("includes", {}) or {}).get("users", []) or []:
        if isinstance(u, dict) and u.get("id"):
            users[str(u["id"])] = u
    for t in payload.get("tweet_create_events") or []:
        if not isinstance(t, dict):
            continue
        user = t.get("user") or {}
        uid = str(user.get("id_str") or user.get("id") or t.get("author_id") or "")
        tweet = {
            "id": str(t.get("id_str") or t.get("id") or ""),
            "id_str": str(t.get("id_str") or t.get("id") or ""),
            "text": t.get("full_text") or t.get("text") or "",
            "author_id": uid,
            "author_name": user.get("name") or "",
            "author_username": user.get("screen_name") or user.get("username") or "",
            "conversation_id": t.get("conversation_id") or t.get("in_reply_to_status_id_str") or t.get("id_str") or "",
            "created_at": t.get("created_at") or "",
        }
        events.append(_mention_event(tweet, author=users.get(uid) or user, bot_user_id=for_user, is_sample=is_sample))
    for dm in payload.get("direct_message_events") or []:
        if not isinstance(dm, dict):
            continue
        mc = dm.get("message_create") or {}
        md = mc.get("message_data") or {}
        sender_id = str(mc.get("sender_id") or dm.get("sender_id") or "")
        recipient_id = str((mc.get("target") or {}).get("recipient_id") or dm.get("recipient_id") or "")
        ts_ms = dm.get("created_timestamp")
        created = ""
        if ts_ms:
            try:
                from datetime import datetime, timezone

                created = datetime.fromtimestamp(int(ts_ms) / 1000.0, tz=timezone.utc).isoformat(timespec="seconds")
            except (TypeError, ValueError, OSError, OverflowError):
                created = ""
        item = {
            "id": str(dm.get("id") or ""),
            "text": md.get("text") or "",
            "sender_id": sender_id,
            "recipient_id": recipient_id,
            "dm_conversation_id": f"dm:{min(sender_id, recipient_id)}:{max(sender_id, recipient_id)}",
            "created_at": created,
        }
        events.append(_dm_event(item, sender=users.get(sender_id), bot_user_id=for_user, is_sample=is_sample))
    return events


# ---------------------------------------------------------------------------
# 웹훅 보안 — CRC · 서명 검증
# ---------------------------------------------------------------------------
def crc_response(consumer_secret: str, crc_token: str) -> str:
    """X Account Activity CRC 응답 토큰: 'sha256=' + base64(HMAC-SHA256(consumer_secret, crc_token))."""
    digest = hmac.new(str(consumer_secret or "").encode("utf-8"), str(crc_token or "").encode("utf-8"), hashlib.sha256).digest()
    return "sha256=" + base64.b64encode(digest).decode("ascii")


def verify_webhook_signature(consumer_secret: str, body: bytes, signature: str) -> bool:
    """`x-twitter-webhooks-signature` = base64(HMAC-SHA256(consumer_secret, body)) (접두사 sha256= 허용)."""
    secret = str(consumer_secret or "")
    sig = str(signature or "").strip()
    if not secret or not sig:
        return False
    if sig.lower().startswith("sha256="):
        sig = sig[len("sha256="):]
    if isinstance(body, str):
        body = body.encode("utf-8")
    expected = base64.b64encode(hmac.new(secret.encode("utf-8"), body or b"", hashlib.sha256).digest()).decode("ascii")
    return hmac.compare_digest(expected, sig)


# ---------------------------------------------------------------------------
# API 호출
# ---------------------------------------------------------------------------
def fetch_me(settings: Any, timeout: int = 15) -> dict[str, Any]:
    resp = _api_request(settings, "GET", "/2/users/me", prefer="bearer", timeout=timeout)
    data = resp.get("data") or {}
    return {"id": str(data.get("id") or ""), "username": str(data.get("username") or ""), "name": str(data.get("name") or "")}


def fetch_mentions(
    settings: Any,
    *,
    user_id: str | None = None,
    since_id: str | None = None,
    max_results: int = 20,
    timeout: int = 15,
) -> dict[str, Any]:
    """멘션 조회 → 정규화 이벤트 목록. (호출 1회당 반환된 트윗 수만큼 mention_read 비용이 추정됩니다.)"""
    uid = str(user_id or getattr(settings, "x_bot_user_id", "") or "").strip()
    if not uid:
        uid = fetch_me(settings, timeout=timeout)["id"]
    query: dict[str, Any] = {
        "max_results": max(5, min(100, int(max_results))),
        "tweet.fields": "author_id,conversation_id,created_at,text",
        "expansions": "author_id",
        "user.fields": "name,username",
    }
    if since_id:
        query["since_id"] = str(since_id)
    resp = _api_request(settings, "GET", f"/2/users/{uid}/mentions", query=query, prefer="bearer", timeout=timeout)
    users = {str(u.get("id")): u for u in (resp.get("includes", {}) or {}).get("users", []) or [] if isinstance(u, dict)}
    events: list[dict[str, Any]] = []
    for t in resp.get("data") or []:
        if isinstance(t, dict):
            events.append(
                _mention_event(
                    t,
                    author=users.get(str(t.get("author_id") or "")),
                    bot_user_id=uid,
                )
            )
    meta = resp.get("meta") or {}
    return {"events": events, "meta": {"result_count": len(events), "newest_id": meta.get("newest_id") or ""}}


def fetch_dms(
    settings: Any,
    *,
    since_id: str | None = None,
    max_results: int = 20,
    timeout: int = 15,
) -> dict[str, Any]:
    """최근 DM 이벤트(MessageCreate) 조회 → 정규화 이벤트 목록."""
    query: dict[str, Any] = {
        "event_types": "MessageCreate",
        "max_results": max(1, min(100, int(max_results))),
        "dm_event.fields": "id,text,event_type,created_at,dm_conversation_id,sender_id",
        "expansions": "sender_id",
        "user.fields": "name,username",
    }
    if since_id:
        query["since_id"] = str(since_id)
    resp = _api_request(settings, "GET", "/2/dm_events", query=query, prefer="bearer", timeout=timeout)
    users = {str(u.get("id")): u for u in (resp.get("includes", {}) or {}).get("users", []) or [] if isinstance(u, dict)}
    events: list[dict[str, Any]] = []
    for d in resp.get("data") or []:
        if isinstance(d, dict):
            events.append(_dm_event(d, sender=users.get(str(d.get("sender_id") or "")), bot_user_id=getattr(settings, "x_bot_user_id", "")))
    meta = resp.get("meta") or {}
    return {"events": events, "meta": {"result_count": len(events), "newest_id": meta.get("newest_id") or ""}}


def send_tweet_reply(settings: Any, text: str, reply_to_tweet_id: str, timeout: int = 15) -> dict[str, Any]:
    """멘션 답글 — POST /2/tweets (reply.in_reply_to_tweet_id)."""
    if not str(reply_to_tweet_id or "").strip():
        raise ApiError("답글 대상 tweet_id 가 비어 있습니다.")
    body = {"text": str(text or "")[:MAX_TWEET_CHARS], "reply": {"in_reply_to_tweet_id": str(reply_to_tweet_id)}}
    resp = _api_request(settings, "POST", "/2/tweets", body=body, prefer="oauth1", timeout=timeout)
    data = resp.get("data") or {}
    return {"ok": True, "status": 200, "channel": "x_tweet_reply", "id": str(data.get("id") or ""), "text": data.get("text") or body["text"]}


def send_dm(settings: Any, participant_id: str, text: str, timeout: int = 15) -> dict[str, Any]:
    """DM 발송 — POST /2/dm_conversations/with/:participant_id/messages."""
    if not str(participant_id or "").strip():
        raise ApiError("DM 대상(participant_id)이 비어 있습니다.")
    path = f"/2/dm_conversations/with/{urllib.parse.quote(str(participant_id), safe='')}/messages"
    body = {"text": str(text or "")[:10000]}
    resp = _api_request(settings, "POST", path, body=body, prefer="oauth1", timeout=timeout)
    data = resp.get("data") or {}
    return {"ok": True, "status": 200, "channel": "x_dm", "id": str(data.get("dm_event_id") or data.get("id") or ""), "text": body["text"]}
