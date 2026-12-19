"""LINE 어댑터 — X-Line-Signature 검증 · reply/push 모의 HTTP · 웹훅 이벤트 파싱."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from talkbridge_mcp import config
from talkbridge_mcp.adapters import base, line as line_adapter


def _sign(secret: str, body: bytes) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


def test_verify_signature_valid_invalid_missing():
    secret = "my-channel-secret"
    body = b'{"events":[]}'
    sig = _sign(secret, body)
    assert line_adapter.verify_signature(secret, body, sig) is True
    assert line_adapter.verify_signature(secret, body, sig[:-2] + "xx") is False
    assert line_adapter.verify_signature(secret, body + b" ", sig) is False
    assert line_adapter.verify_signature("other", body, sig) is False
    assert line_adapter.verify_signature("", body, sig) is False
    assert line_adapter.verify_signature(secret, body, "") is False
    # 문자열 본문도 허용
    assert line_adapter.verify_signature(secret, body.decode(), sig) is True
    # make_signature 헬퍼와 일치
    assert line_adapter.make_signature(secret, body) == sig


def test_parse_webhook_message_and_follow(sample_events):
    events = line_adapter.parse_webhook(sample_events["line"], is_sample=True)
    assert len(events) == 6
    e = events[0]
    assert e["platform"] == "line"
    assert e["event_type"] == "message"
    assert e["event_id"] == "line-sample-line-evt-001"
    assert e["user_id"] == "Uline_evt_001"
    assert e["user_name"] == "이서연"
    assert e["thread_id"] == "Uline_evt_001"
    assert e["push_to"] == "Uline_evt_001"
    assert e["text"] == "운영시간이 언제인가요?"
    assert e["reply_token"] == "sample-reply-token-001"
    assert e["message_id"] == "sample-msg-001"
    assert e["is_text"] is True and e["is_self"] is False and e["is_sample"] is True

    follow = line_adapter.parse_webhook(
        {"events": [{"type": "follow", "replyToken": "rt-f", "source": {"type": "user", "userId": "U7"}, "timestamp": 1797660000000, "webhookEventId": "w9"}]}
    )
    assert len(follow) == 1 and follow[0]["event_type"] == "follow" and follow[0]["is_text"] is False
    assert follow[0]["reply_token"] == "rt-f" and follow[0]["is_sample"] is False

    sticker = line_adapter.parse_webhook(
        {"events": [{"type": "message", "source": {"type": "group", "groupId": "C1", "userId": "U8"}, "message": {"id": "m1", "type": "sticker"}, "timestamp": 1}]}
    )
    assert sticker[0]["is_text"] is False and sticker[0]["thread_id"] == "C1" and sticker[0]["push_to"] == "C1"
    assert sticker[0]["user_id"] == "U8"


def test_reply_calls_reply_endpoint_with_bearer_and_truncates(monkeypatch, http_mock):
    monkeypatch.setenv("TALKBRIDGE_LINE_CHANNEL_ACCESS_TOKEN", "line-token-abc")
    settings = config.get_settings()
    http_mock.add("POST", "/v2/bot/message/reply", 200, {})
    long_text = "가" * 6000
    res = line_adapter.reply(settings, "reply-token-1", long_text)
    assert res["ok"] is True and res["channel"] == "reply"
    calls = http_mock.calls_to("/v2/bot/message/reply")
    assert len(calls) == 1
    c = calls[0]
    assert c["url"] == "https://api.line.me/v2/bot/message/reply"
    assert c["headers"]["Authorization"] == "Bearer line-token-abc"
    body = http_mock.json_body(c)
    assert body["replyToken"] == "reply-token-1"
    assert body["messages"][0]["type"] == "text"
    assert len(body["messages"][0]["text"]) == 5000  # LINE 최대 5000자로 절단


def test_push_calls_push_endpoint(monkeypatch, http_mock):
    monkeypatch.setenv("TALKBRIDGE_LINE_CHANNEL_ACCESS_TOKEN", "line-token-abc")
    monkeypatch.setenv("TALKBRIDGE_LINE_BASE_URL", "https://example.line.test")
    settings = config.get_settings()
    http_mock.add("POST", "/v2/bot/message/push", 200, {})
    res = line_adapter.push(settings, "U123", "푸시 메시지")
    assert res["channel"] == "push"
    c = http_mock.calls_to("/v2/bot/message/push")[0]
    assert c["url"] == "https://example.line.test/v2/bot/message/push"
    body = http_mock.json_body(c)
    assert body["to"] == "U123"
    assert body["messages"][0]["text"] == "푸시 메시지"


def test_send_prefers_reply_token_but_falls_back_to_push(monkeypatch, http_mock):
    monkeypatch.setenv("TALKBRIDGE_LINE_CHANNEL_ACCESS_TOKEN", "line-token-abc")
    settings = config.get_settings()
    http_mock.add("POST", "/v2/bot/message/reply", 200, {}).add("POST", "/v2/bot/message/push", 200, {})

    res = line_adapter.send(settings, text="안녕하세요", reply_token="rt-1", to="U1")
    assert res["channel"] == "reply" and res["push_fallback"] is False
    assert len(http_mock.calls_to("/v2/bot/message/reply")) == 1

    # push 폴백(긴 지연으로 replyToken 안전 상한 초과 표시) → push 호출
    res2 = line_adapter.send(settings, text="긴 지연 답장", reply_token="rt-1", to="U1", use_push_fallback=True)
    assert res2["channel"] == "push" and res2["push_fallback"] is True
    push_call = http_mock.calls_to("/v2/bot/message/push")[0]
    assert http_mock.json_body(push_call)["to"] == "U1"

    # replyToken 이 없으면 push
    res3 = line_adapter.send(settings, text="토큰 없음", reply_token="", to="U2")
    assert res3["channel"] == "push"
    assert len(http_mock.calls_to("/v2/bot/message/push")) == 2


def test_not_configured_and_api_error(monkeypatch, http_mock):
    settings = config.get_settings()
    with pytest.raises(base.NotConfiguredError):
        line_adapter.reply(settings, "rt", "안녕")

    monkeypatch.setenv("TALKBRIDGE_LINE_CHANNEL_ACCESS_TOKEN", "line-token-abc")
    settings = config.get_settings()
    http_mock.add("POST", "/v2/bot/message/reply", 401, {"message": "Invalid reply token"})
    with pytest.raises(base.ApiError) as exc:
        line_adapter.reply(settings, "rt-expired", "안녕")
    assert exc.value.status == 401
    with pytest.raises(base.ApiError):
        line_adapter.reply(settings, "", "안녕")
