"""X API v2 어댑터 — OAuth 2.0 Bearer / OAuth 1.0a 서명 · 멘션/DM 조회·발송 모의 HTTP · 웹훅 파싱 · CRC/서명."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from talkbridge_mcp import config
from talkbridge_mcp.adapters import base, x as x_adapter


def test_unit_cost_table_matches_estimates():
    costs = x_adapter.UNIT_COSTS_USD
    assert costs["dm_receive"] == 0.010
    assert costs["dm_send"] == 0.015
    assert costs["mention_reply"] == 0.010
    assert costs["mention_read"] == 0.005
    assert x_adapter.INGRESS_OPERATION == {"mention": "mention_read", "dm": "dm_receive"}
    assert x_adapter.EGRESS_OPERATION == {"mention": "mention_reply", "dm": "dm_send"}
    assert "추정" in x_adapter.COST_NOTE


def test_oauth1_header_structure_determinism_and_encoding(monkeypatch):
    monkeypatch.setenv("TALKBRIDGE_X_CONSUMER_KEY", "xvz1evFS4wEEPTGEFPHBog")
    monkeypatch.setenv("TALKBRIDGE_X_CONSUMER_SECRET", "kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw")
    monkeypatch.setenv("TALKBRIDGE_X_ACCESS_TOKEN", "370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb")
    monkeypatch.setenv("TALKBRIDGE_X_ACCESS_TOKEN_SECRET", "LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE")
    settings = config.get_settings()

    url = "https://api.x.com/2/users/x_bot_1/mentions?max_results=20&tweet.fields=author_id,text"
    h1 = x_adapter.oauth1_header(settings, "GET", url, nonce="kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg", timestamp="1318622958")
    h2 = x_adapter.oauth1_header(settings, "GET", url, nonce="kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg", timestamp="1318622958")
    assert h1 == h2  # nonce/timestamp 고정 시 결정적
    assert h1.startswith("OAuth ")
    for part in ("oauth_consumer_key=", "oauth_nonce=", "oauth_signature_method=", "oauth_timestamp=", "oauth_token=", "oauth_version=", "oauth_signature="):
        assert part in h1
    assert 'oauth_signature_method="HMAC-SHA1"' in h1
    assert 'oauth_version="1.0"' in h1

    # nonce 가 다르면 서명이 달라진다
    h3 = x_adapter.oauth1_header(settings, "GET", url, nonce="other-nonce", timestamp="1318622958")
    assert h1 != h3
    # 쿼리 파라미터가 서명에 포함된다(같은 경로·다른 쿼리 → 다른 서명)
    h4 = x_adapter.oauth1_header(settings, "GET", url + "&since_id=123", nonce="kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg", timestamp="1318622958")
    assert h4 != h1

    # 헤더의 서명은 percent-encoding 되어 있고, 독립 계산한 HMAC-SHA1 과 일치해야 한다
    import urllib.parse

    sig_encoded = h1.split('oauth_signature="', 1)[1].split('"', 1)[0]
    sig = urllib.parse.unquote(sig_encoded)
    assert len(base64.b64decode(sig)) == 20  # HMAC-SHA1 = 20 bytes

    # RFC 5849 독립 재계산
    def pct(v):
        return urllib.parse.quote(str(v), safe="-._~")

    base_url = "https://api.x.com/2/users/x_bot_1/mentions"
    pairs = [("max_results", "20"), ("tweet.fields", "author_id,text")] + [
        ("oauth_consumer_key", "xvz1evFS4wEEPTGEFPHBog"),
        ("oauth_nonce", "kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg"),
        ("oauth_signature_method", "HMAC-SHA1"),
        ("oauth_timestamp", "1318622958"),
        ("oauth_token", "370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb"),
        ("oauth_version", "1.0"),
    ]
    norm = "&".join(f"{pct(k)}={pct(v)}" for k, v in sorted(pairs, key=lambda kv: (pct(kv[0]), pct(kv[1]))))
    base_string = "&".join(["GET", pct(base_url), pct(norm)])
    key = f"{pct('kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw')}&{pct('LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE')}"
    expected = base64.b64encode(hmac.new(key.encode(), base_string.encode(), hashlib.sha1).digest()).decode()
    assert sig == expected


def test_auth_headers_selection(monkeypatch):
    # OAuth1 만 있을 때
    monkeypatch.setenv("TALKBRIDGE_X_CONSUMER_KEY", "ck")
    monkeypatch.setenv("TALKBRIDGE_X_CONSUMER_SECRET", "cs")
    monkeypatch.setenv("TALKBRIDGE_X_ACCESS_TOKEN", "at")
    monkeypatch.setenv("TALKBRIDGE_X_ACCESS_TOKEN_SECRET", "ats")
    s = config.get_settings()
    assert s.x_configured() is True and s.x_oauth1_configured() is True
    h = x_adapter.auth_headers(s, "GET", "https://api.x.com/2/dm_events")
    assert h["Authorization"].startswith("OAuth ")

    # bearer 도 있으면 read 는 Bearer, write(prefer=oauth1) 는 OAuth1
    monkeypatch.setenv("TALKBRIDGE_X_BEARER_TOKEN", "bearer-tok")
    s = config.get_settings()
    assert x_adapter.auth_headers(s, "GET", "https://api.x.com/2/dm_events")["Authorization"] == "Bearer bearer-tok"
    assert x_adapter.auth_headers(s, "POST", "https://api.x.com/2/tweets", prefer="oauth1")["Authorization"].startswith("OAuth ")

    # bearer 전용
    monkeypatch.delenv("TALKBRIDGE_X_ACCESS_TOKEN")
    s = config.get_settings()
    assert x_adapter.auth_headers(s, "POST", "https://api.x.com/2/tweets", prefer="oauth1")["Authorization"] == "Bearer bearer-tok"

    # 인증 모드 강제
    monkeypatch.setenv("TALKBRIDGE_X_AUTH_MODE", "oauth1")
    s = config.get_settings()
    with pytest.raises(base.NotConfiguredError):
        x_adapter.auth_headers(s, "GET", "https://api.x.com/2/dm_events")

    # 아무 것도 없으면 NotConfiguredError
    for k in ("TALKBRIDGE_X_BEARER_TOKEN", "TALKBRIDGE_X_CONSUMER_KEY", "TALKBRIDGE_X_CONSUMER_SECRET", "TALKBRIDGE_X_ACCESS_TOKEN", "TALKBRIDGE_X_ACCESS_TOKEN_SECRET", "TALKBRIDGE_X_AUTH_MODE"):
        monkeypatch.delenv(k, raising=False)
    s = config.get_settings()
    with pytest.raises(base.NotConfiguredError):
        x_adapter.auth_headers(s, "GET", "https://api.x.com/2/dm_events")


def test_parse_webhook_sample_format(sample_events):
    events = x_adapter.parse_webhook(sample_events["x"], is_sample=True, bot_user_id="x_bot_sample")
    assert len(events) == 4
    mentions = [e for e in events if e["event_type"] == "mention"]
    dms = [e for e in events if e["event_type"] == "dm"]
    assert len(mentions) == 2 and len(dms) == 2
    m = mentions[0]
    assert m["platform"] == "x" and m["event_id"] == "x-mention-1900000000000000201"
    assert m["user_id"] == "x_evt_101" and m["user_name"] == "정우"
    assert m["tweet_id"] == "1900000000000000201" and m["thread_id"] == "1900000000000000201"
    assert m["is_sample"] is True and m["is_self"] is False
    d = dms[0]
    assert d["event_id"] == "x-dm-dm_sample_101" and d["user_id"] == "x_evt_201"
    assert d["thread_id"] == "dm_thread_201" and d["text"] == "환불 받고 싶습니다"


def test_parse_webhook_account_activity_format():
    payload = {
        "for_user_id": "x_bot_1",
        "tweet_create_events": [
            {
                "id_str": "111",
                "full_text": "@talkbridge_bot 운영시간 알려줘",
                "in_reply_to_status_id_str": "110",
                "user": {"id_str": "u_55", "screen_name": "cust55", "name": "고객55"},
                "created_at": "2026-12-19T01:00:00Z",
            },
            {
                "id_str": "112",
                "full_text": "내가 쓴 글",
                "user": {"id_str": "x_bot_1", "screen_name": "talkbridge_bot", "name": "TalkBridge"},
            },
        ],
        "direct_message_events": [
            {
                "type": "message_create",
                "id": "d1",
                "created_timestamp": 1797660000000,
                "message_create": {
                    "target": {"recipient_id": "x_bot_1"},
                    "sender_id": "u_77",
                    "message_data": {"text": "가격이 얼마예요?"},
                },
            },
            {
                "type": "message_create",
                "id": "d2",
                "created_timestamp": 1797660001000,
                "message_create": {
                    "target": {"recipient_id": "u_77"},
                    "sender_id": "x_bot_1",
                    "message_data": {"text": "보내는 중인 봇 메시지"},
                },
            },
        ],
    }
    events = x_adapter.parse_webhook(payload)
    assert len(events) == 4
    m1, m2 = events[0], events[1]
    assert m1["event_type"] == "mention" and m1["user_id"] == "u_55" and m1["user_name"] == "고객55"
    assert m1["tweet_id"] == "111" and m1["is_self"] is False
    assert m2["is_self"] is True  # 봇 자신의 글 → engine 이 무시
    d1, d2 = events[2], events[3]
    assert d1["event_type"] == "dm" and d1["user_id"] == "u_77" and d1["text"] == "가격이 얼마예요?"
    assert d1["is_self"] is False
    assert d2["is_self"] is True and d2["user_id"] == "u_77"


def test_fetch_mentions_uses_bearer_and_parses(monkeypatch, http_mock):
    monkeypatch.setenv("TALKBRIDGE_X_BEARER_TOKEN", "bearer-tok")
    monkeypatch.setenv("TALKBRIDGE_X_BOT_USER_ID", "x_bot_1")
    settings = config.get_settings()
    http_mock.add(
        "GET",
        "/2/users/x_bot_1/mentions",
        200,
        {
            "data": [
                {"id": "201", "text": "@talkbridge_bot 안녕하세요", "author_id": "u_9", "conversation_id": "200", "created_at": "2026-12-19T02:00:00Z"},
            ],
            "includes": {"users": [{"id": "u_9", "name": "민지", "username": "minji"}]},
            "meta": {"result_count": 1, "newest_id": "201"},
        },
    )
    res = x_adapter.fetch_mentions(settings, since_id="199", max_results=20)
    assert len(res["events"]) == 1
    ev = res["events"][0]
    assert ev["event_type"] == "mention" and ev["event_id"] == "x-mention-201"
    assert ev["user_id"] == "u_9" and ev["user_name"] == "민지" and ev["username"] == "minji"
    assert ev["tweet_id"] == "201" and ev["thread_id"] == "200" and ev["is_self"] is False
    assert res["meta"]["newest_id"] == "201"
    c = http_mock.calls_to("/2/users/x_bot_1/mentions")[0]
    assert c["method"] == "GET"
    assert c["headers"]["Authorization"] == "Bearer bearer-tok"
    assert "max_results=20" in c["url"] and "since_id=199" in c["url"]


def test_fetch_dms_and_self_detection(monkeypatch, http_mock):
    monkeypatch.setenv("TALKBRIDGE_X_BEARER_TOKEN", "bearer-tok")
    monkeypatch.setenv("TALKBRIDGE_X_BOT_USER_ID", "x_bot_1")
    settings = config.get_settings()
    http_mock.add(
        "GET",
        "/2/dm_events",
        200,
        {
            "data": [
                {"id": "dm_1", "text": "질문 있어요", "sender_id": "u_10", "dm_conversation_id": "dmc_10"},
                {"id": "dm_2", "text": "봇이 보낸 것", "sender_id": "x_bot_1", "dm_conversation_id": "dmc_10"},
            ],
            "meta": {"newest_id": "dm_2"},
        },
    )
    res = x_adapter.fetch_dms(settings, max_results=10)
    assert len(res["events"]) == 2
    assert res["events"][0]["event_type"] == "dm" and res["events"][0]["is_self"] is False
    assert res["events"][0]["event_id"] == "x-dm-dm_1" and res["events"][0]["user_id"] == "u_10"
    assert res["events"][1]["is_self"] is True
    c = http_mock.calls_to("/2/dm_events")[0]
    assert "event_types=MessageCreate" in c["url"]
    assert c["headers"]["Authorization"] == "Bearer bearer-tok"


def test_send_tweet_reply_uses_oauth1_body_and_truncation(monkeypatch, http_mock):
    monkeypatch.setenv("TALKBRIDGE_X_BEARER_TOKEN", "bearer-tok")
    monkeypatch.setenv("TALKBRIDGE_X_CONSUMER_KEY", "ck")
    monkeypatch.setenv("TALKBRIDGE_X_CONSUMER_SECRET", "cs")
    monkeypatch.setenv("TALKBRIDGE_X_ACCESS_TOKEN", "at")
    monkeypatch.setenv("TALKBRIDGE_X_ACCESS_TOKEN_SECRET", "ats")
    settings = config.get_settings()
    http_mock.add("POST", "/2/tweets", 201, {"data": {"id": "999", "text": "트윗 답글"}})
    long_text = "가" * 400
    res = x_adapter.send_tweet_reply(settings, long_text, "201")
    assert res["ok"] is True and res["id"] == "999" and res["channel"] == "x_tweet_reply"
    c = http_mock.calls_to("/2/tweets")[0]
    assert c["url"] == "https://api.x.com/2/tweets"
    assert c["headers"]["Authorization"].startswith("OAuth ")  # 쓰기는 OAuth1 우선
    body = http_mock.json_body(c)
    assert body["reply"] == {"in_reply_to_tweet_id": "201"}
    assert len(body["text"]) == 280
    with pytest.raises(base.ApiError):
        x_adapter.send_tweet_reply(settings, "hi", "")


def test_send_dm_endpoint_and_body(monkeypatch, http_mock):
    monkeypatch.setenv("TALKBRIDGE_X_BEARER_TOKEN", "bearer-tok")
    settings = config.get_settings()
    http_mock.add("POST", "/2/dm_conversations/with/u_77/messages", 200, {"data": {"dm_event_id": "dm_out_1"}})
    res = x_adapter.send_dm(settings, "u_77", "안녕하세요! 답장입니다")
    assert res["ok"] is True and res["id"] == "dm_out_1" and res["channel"] == "x_dm"
    c = http_mock.calls_to("/2/dm_conversations/with/u_77/messages")[0]
    assert c["url"] == "https://api.x.com/2/dm_conversations/with/u_77/messages"
    assert c["method"] == "POST"
    assert http_mock.json_body(c) == {"text": "안녕하세요! 답장입니다"}
    assert c["headers"]["Authorization"] == "Bearer bearer-tok"


def test_crc_response_and_webhook_signature():
    secret = "consumer-secret"
    token = x_adapter.crc_response(secret, "crc-abc")
    expected = "sha256=" + base64.b64encode(hmac.new(secret.encode(), b"crc-abc", hashlib.sha256).digest()).decode()
    assert token == expected and token.startswith("sha256=")

    body = b'{"tweet_create_events":[]}'
    sig = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    assert x_adapter.verify_webhook_signature(secret, body, sig) is True
    assert x_adapter.verify_webhook_signature(secret, body, "sha256=" + sig) is True
    assert x_adapter.verify_webhook_signature(secret, body, sig[:-1] + "A") is False
    assert x_adapter.verify_webhook_signature("", body, sig) is False
