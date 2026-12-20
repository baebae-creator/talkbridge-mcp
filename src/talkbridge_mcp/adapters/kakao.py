"""카카오톡 비즈니스 어댑터 — 카카오 i 오픈빌더 스킬 서버 + 상담톡/알림톡 딜러사 아웃바운드.

두 갈래를 다룹니다.

1) 인바운드 — 카카오 i 오픈빌더 스킬 서버 (`POST /webhook/kakao`)
   카카오톡 채널(카카오 비즈니스) 사용자가 메시지를 보내면 오픈빌더가 스킬 URL 로
   JSON(userRequest.utterance 등)을 보냅니다. 우리는 5초 안에 오픈빌더 스킬 응답
   (v2.0: {"version":"2.0","template":{"outputs":[{"simpleText":{"text":"..."}}]}})
   을 돌려주면, 그 응답 본문이 곧 사용자에게 보이는 답장이 됩니다(별도 발신 API 불필요).
   → parse_webhook() 이 스킬 요청을 공통 이벤트(reply_via="skill")로 정규화하고,
     build_skill_response() 가 답장 문구를 오픈빌더 응답 JSON 으로 감쌉니다.

2) 아웃바운드 — 공식 상담톡/알림톡 딜러사(발송대행사) API
   Solapi · NHN Cloud · Bizmsg · 범용 REST(generic) 중 선택해 알림톡/상담톡을 발송합니다.
   딜러사 계약·카카오 비즈니스 채널·발신 프로필 키(senderKey/pfId)·템플릿 코드가 필요하며,
   실발송은 TALKBRIDGE_ENABLE_LIVE=1 + 자격증명이 있어야만 일어납니다(기본 드라이런).

※ 일반 개인 카카오톡(카카오톡 개인 계정)은 공개 API 가 없고 카카오 약관상 봇·자동화가
   금지되어 있어 연결할 수 없습니다 — 사업자(카카오 비즈니스) 채널 전용입니다.
※ TalkBridge 는 카카오의 공식 제품이 아닙니다.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import datetime, timezone
from typing import Any

from . import base
from .base import ApiError, NotConfiguredError, http_request  # noqa: F401 - 테스트에서 kakao.http_request 도 monkeypatch 가능

KAKAO_PROVIDERS = ("solapi", "nhn", "bizmsg", "generic")
SKILL_VERSION = "2.0"
MAX_TEXT_CHARS = 1000
MAX_QUICK_REPLY_LABEL = 14

DEFAULT_SOLAPI_BASE_URL = "https://api.solapi.com"
DEFAULT_NHN_BASE_URL = "https://api-alimtalk.cloud.toast.com"
DEFAULT_BIZMSG_BASE_URL = "https://api.bizmsg.kr"
SOLAPI_SEND_PATH = "/messages/v4/send"
NHN_SEND_PATH = "/alimtalk/v2.3/appkeys/{appkey}/messages"
BIZMSG_SEND_PATH = "/alimtalk/v2/send"

# 알림톡/상담톡은 카카오 비즈니스 채널 사업자만 사용할 수 있습니다.
PRIVATE_KAKAO_NOTICE = (
    "일반 개인 카카오톡 계정은 연결할 수 없습니다 — 카카오 공개 API 가 없고 약관상 봇·자동화가 금지되어 있어요. "
    "카카오 비즈니스 채널(사업자) + 카카오 i 오픈빌더 스킬 서버 또는 상담톡·알림톡 딜러사 계약이 필요합니다."
)


# ---------------------------------------------------------------------------
# 1) 인바운드 — 오픈빌더 스킬 요청 파싱
# ---------------------------------------------------------------------------
def _skill_user(payload: dict[str, Any]) -> dict[str, Any]:
    req = payload.get("userRequest") if isinstance(payload.get("userRequest"), dict) else {}
    user = req.get("user") if isinstance(req.get("user"), dict) else {}
    return user


def parse_webhook(payload: Any, *, is_sample: bool = False) -> list[dict[str, Any]]:
    """카카오 i 오픈빌더 스킬 요청(JSON)을 공통 이벤트 dict 목록으로 정규화한다.

    돌려주는 이벤트 필드(다른 어댑터와 동일 + reply_via):
      platform("kakao_biz"), event_id, event_type("message"), user_id, user_name,
      thread_id, push_to, source_type("kakao_biz"), text(발화 utterance), message_id,
      reply_token(""), timestamp, is_self(False), is_text, is_sample, reply_via("skill"), raw.
    """
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = json.loads((payload or b"{}").decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return []
    if isinstance(payload, str):
        try:
            payload = json.loads(payload or "{}")
        except ValueError:
            return []
    if not isinstance(payload, dict):
        return []

    # 오픈빌더 스킬 요청 1건 또는 events 목록 형태 모두 허용
    raw_items: list[Any]
    if isinstance(payload.get("events"), list) and "userRequest" not in payload:
        raw_items = payload.get("events") or []
    else:
        raw_items = [payload]

    out: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        req = item.get("userRequest") if isinstance(item.get("userRequest"), dict) else {}
        user = _skill_user(item)
        props = user.get("properties") if isinstance(user.get("properties"), dict) else {}
        user_id = str(
            user.get("id")
            or props.get("plusfriendUserKey")
            or props.get("appUserId")
            or props.get("botUserKey")
            or item.get("user_id")
            or ""
        ).strip()
        if not user_id and not req and "utterance" not in item:
            continue
        text = str(
            req.get("utterance")
            if req.get("utterance") is not None
            else (item.get("text") or "")
        ).strip()
        event_id = str(item.get("event_id") or item.get("webhookEventId") or "").strip()
        if event_id and not event_id.startswith("kakao-"):
            event_id = f"kakao-{event_id}"
        block = req.get("block") if isinstance(req.get("block"), dict) else {}
        intent = item.get("intent") if isinstance(item.get("intent"), dict) else {}
        bot = item.get("bot") if isinstance(item.get("bot"), dict) else {}
        ts = str(item.get("timestamp") or req.get("timezone") or "")
        out.append(
            {
                "platform": "kakao_biz",
                "event_id": event_id,
                "event_type": str(item.get("event_type") or item.get("type") or "message"),
                "user_id": user_id or "kakao_unknown",
                "user_name": str(user.get("name") or props.get("nickname") or item.get("user_name") or "").strip(),
                "thread_id": user_id or "kakao_unknown",
                "push_to": user_id or "kakao_unknown",
                "source_type": "kakao_biz",
                "text": text,
                "message_id": "",
                "reply_token": "",
                "tweet_id": "",
                "timestamp": ts,
                "is_self": False,
                "is_text": bool(text),
                "is_sample": bool(is_sample or item.get("is_sample")),
                "reply_via": "skill",
                "raw": item,
                "block_id": str(block.get("id") or ""),
                "block_name": str(block.get("name") or ""),
                "intent_id": str(intent.get("id") or ""),
                "intent_name": str(intent.get("name") or ""),
                "bot_id": str(bot.get("id") or ""),
                "bot_name": str(bot.get("name") or ""),
            }
        )
    return out


# ---------------------------------------------------------------------------
# 오픈빌더 스킬 응답 (v2.0)
# ---------------------------------------------------------------------------
def _truncate(text: str, limit: int = MAX_TEXT_CHARS) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_skill_response(
    text: str,
    *,
    quick_replies: list[Any] | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """오픈빌더 스킬 응답(v2.0) — {"version":"2.0","template":{"outputs":[{"simpleText":{"text":...}}]}}.

    quick_replies: 문자열 목록 또는 [{"label":..., "messageText":...}] 목록(최대 10개, 라벨 14자 절단).
    data: 오픈빌더가 무시하는 부가 정보(드라이런·상태 등 메타).
    """
    response: dict[str, Any] = {
        "version": SKILL_VERSION,
        "template": {"outputs": [{"simpleText": {"text": _truncate(text)}}]},
    }
    replies: list[dict[str, Any]] = []
    for item in quick_replies or []:
        if isinstance(item, str):
            label = item.strip()
            message_text = label
        elif isinstance(item, dict):
            label = str(item.get("label") or item.get("messageText") or "").strip()
            message_text = str(item.get("messageText") or item.get("message") or label).strip()
        else:
            continue
        if not label or not message_text:
            continue
        replies.append(
            {
                "action": "message",
                "label": _truncate(label, MAX_QUICK_REPLY_LABEL),
                "messageText": _truncate(message_text),
            }
        )
        if len(replies) >= 10:
            break
    if replies:
        response["template"]["quickReplies"] = replies
    if data:
        response["data"] = data
    return response


def build_skill_error(message: str = "") -> dict[str, Any]:
    """오픈빌더가 오류로 보지 않는 최소 폴백 응답(드라이런·중복·대기 안내용)."""
    return build_skill_response(message or "확인하고 있어요. 잠시만 기다려 주세요!")


def verify_webhook_secret(secret: str, provided: str) -> bool:
    """선택적 공유 비밀 헤더(X-TalkBridge-Secret) 검증 — 상수시간 비교."""
    secret = str(secret or "")
    provided = str(provided or "")
    if not secret or not provided:
        return False
    return hmac.compare_digest(secret.encode("utf-8"), provided.encode("utf-8"))


# ---------------------------------------------------------------------------
# 2) 아웃바운드 — 상담톡/알림톡 딜러사 API
# ---------------------------------------------------------------------------
def outbound_configured(settings: Any) -> bool:
    """딜러사 아웃바운드 발송 자격증명이 갖춰졌는지."""
    provider = str(getattr(settings, "kakao_provider", "") or "").lower()
    if provider not in KAKAO_PROVIDERS:
        return False
    api_key = str(getattr(settings, "kakao_api_key", "") or "")
    if provider == "generic":
        return bool(api_key and str(getattr(settings, "kakao_base_url", "") or ""))
    if provider == "solapi":
        return bool(api_key and getattr(settings, "kakao_api_secret", "") and getattr(settings, "kakao_sender_key", ""))
    # nhn · bizmsg — 발신 프로필 키와 발신번호가 필요
    return bool(
        api_key
        and getattr(settings, "kakao_sender_key", "")
        and getattr(settings, "kakao_sender_phone", "")
    )


def _provider_base_url(settings: Any, provider: str) -> str:
    custom = str(getattr(settings, "kakao_base_url", "") or "").strip().rstrip("/")
    if custom:
        return custom
    if provider == "solapi":
        return DEFAULT_SOLAPI_BASE_URL
    if provider == "nhn":
        return DEFAULT_NHN_BASE_URL
    if provider == "bizmsg":
        return DEFAULT_BIZMSG_BASE_URL
    return ""


def _solapi_headers(settings: Any) -> dict[str, str]:
    api_key = str(getattr(settings, "kakao_api_key", "") or "")
    api_secret = str(getattr(settings, "kakao_api_secret", "") or "")
    date = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    salt = os.urandom(16).hex()
    signature = hmac.new(api_secret.encode("utf-8"), (date + salt).encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "Authorization": f"HMAC-SHA256 apiKey={api_key}, date={date}, salt={salt}, signature={signature}",
        "Content-Type": "application/json; charset=UTF-8",
        "User-Agent": str(getattr(settings, "user_agent", "talkbridge-mcp")),
    }


def build_outbound_request(
    settings: Any,
    to: str,
    text: str,
    *,
    template_code: str = "",
    variables: dict[str, Any] | None = None,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """딜러사별 (URL, 헤더, 본문 JSON) 요청을 만든다 — 테스트·검증용으로 분리."""
    provider = str(getattr(settings, "kakao_provider", "") or "").lower()
    if provider not in KAKAO_PROVIDERS:
        raise NotConfiguredError("TALKBRIDGE_KAKAO_PROVIDER 가 비어 있거나 지원하지 않는 값입니다 (solapi | nhn | bizmsg | generic).")
    api_key = str(getattr(settings, "kakao_api_key", "") or "")
    if provider == "generic" and not str(getattr(settings, "kakao_base_url", "") or ""):
        raise NotConfiguredError("범용 REST(generic) 딜러사는 TALKBRIDGE_KAKAO_BASE_URL 이 필요합니다.")
    if not api_key:
        raise NotConfiguredError("TALKBRIDGE_KAKAO_API_KEY 가 비어 있습니다.")

    base_url = _provider_base_url(settings, provider)
    timeout_text = _truncate(text)
    template_code = str(template_code or getattr(settings, "kakao_template_code", "") or "")
    sender_key = str(getattr(settings, "kakao_sender_key", "") or "")
    sender_phone = str(getattr(settings, "kakao_sender_phone", "") or "")
    channel_id = str(getattr(settings, "kakao_channel_id", "") or "")
    variables = dict(variables or {})

    if provider == "solapi":
        url = f"{base_url}{SOLAPI_SEND_PATH}"
        headers = _solapi_headers(settings)
        kakao_options: dict[str, Any] = {"pfId": sender_key, "disableSms": True}
        if template_code:
            kakao_options["templateId"] = template_code
        body: dict[str, Any] = {
            "message": {
                "to": to,
                "from": sender_phone,
                "type": "ATA" if template_code else "LMS",
                "text": timeout_text,
                "kakaoOptions": kakao_options,
            }
        }
        if variables:
            body["message"]["kakaoOptions"]["variables"] = variables
        return url, headers, body

    if provider == "nhn":
        url = f"{base_url}{NHN_SEND_PATH.format(appkey=api_key)}"
        headers = {
            "X-Secret-Key": str(getattr(settings, "kakao_api_secret", "") or ""),
            "Content-Type": "application/json; charset=UTF-8",
            "User-Agent": str(getattr(settings, "user_agent", "talkbridge-mcp")),
        }
        body = {
            "senderKey": sender_key,
            "templateCode": template_code,
            "senderNo": sender_phone,
            "recipientList": [
                {
                    "recipientNo": to,
                    "variables": {**variables, "text": timeout_text, "내용": timeout_text},
                }
            ],
        }
        return url, headers, body

    if provider == "bizmsg":
        url = f"{base_url}{BIZMSG_SEND_PATH}"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json; charset=UTF-8",
            "User-Agent": str(getattr(settings, "user_agent", "talkbridge-mcp")),
        }
        body = {
            "sender_key": sender_key,
            "tmpl_code": template_code,
            "sender": sender_phone,
            "dest": to,
            "msg": timeout_text,
            "msg_type": "AT" if template_code else "TEXT",
        }
        if variables:
            body["variables"] = variables
        return url, headers, body

    # generic — 범용 REST 엔드포인트 (자체 프록시·딜러사 API 규격에 맞춘 범용 JSON)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json; charset=UTF-8",
        "User-Agent": str(getattr(settings, "user_agent", "talkbridge-mcp")),
    }
    api_secret = str(getattr(settings, "kakao_api_secret", "") or "")
    if api_secret:
        headers["X-Api-Secret"] = api_secret
    body = {
        "provider": "generic",
        "to": to,
        "from": sender_phone,
        "channel_id": channel_id,
        "sender_key": sender_key,
        "template_code": template_code,
        "text": timeout_text,
        "variables": variables,
    }
    return base_url, headers, body


def send(
    settings: Any,
    to: str,
    text: str,
    *,
    template_code: str = "",
    variables: dict[str, Any] | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """딜러사 API 로 상담톡/알림톡 발송 — 실발송은 엔진의 TALKBRIDGE_ENABLE_LIVE 게이트를 먼저 통과해야 한다."""
    to = str(to or "").strip()
    if not to:
        raise ApiError("카카오 비즈니스 발송 대상(to — 휴대폰 번호 등) 이 비어 있습니다.")
    if not outbound_configured(settings):
        raise NotConfiguredError(
            "카카오 비즈니스 딜러사 자격증명이 완비되지 않았습니다 — "
            "TALKBRIDGE_KAKAO_PROVIDER · API_KEY · SENDER_KEY · (SOLAPI/NHN: API_SECRET) · (NHN/BIZMSG: SENDER_PHONE) 을 확인하세요."
        )
    provider = str(getattr(settings, "kakao_provider", "") or "").lower()
    url, headers, body = build_outbound_request(settings, to, text, template_code=template_code, variables=variables)
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    status, raw = http_request("POST", url, headers=headers, data=payload, timeout=timeout)
    parsed = base.parse_json_body(status, raw, f"Kakao({provider})")
    if isinstance(parsed, list):
        parsed = parsed[0] if parsed else {}
    if not isinstance(parsed, dict):
        parsed = {"raw": parsed}
    external_id = str(
        parsed.get("messageId")
        or parsed.get("id")
        or parsed.get("requestId")
        or (parsed.get("data") or {}).get("id", "")
        or ""
    )
    return {
        "ok": True,
        "provider": provider,
        "status": 200,
        "channel": f"kakao_{provider}",
        "to": to,
        "template_code": str(template_code or getattr(settings, "kakao_template_code", "") or ""),
        "external_id": external_id,
        "response": parsed,
    }
