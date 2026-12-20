"""원격 HTTP MCP 서버 — transport 설정 · /healthz · Bearer 인증 · SSE/Streamable HTTP · /webhooks/line · /webhooks/x."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from talkbridge_mcp import config, db, engine
from talkbridge_mcp.adapters import line as line_adapter, x as x_adapter

REPO_ROOT = Path(__file__).resolve().parents[1]

INIT_BODY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "talkbridge-test", "version": "1.0"}},
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _server():
    from talkbridge_mcp import server

    return server


def _remote():
    from talkbridge_mcp import remote

    return remote


def _client(app):
    from starlette.testclient import TestClient

    return TestClient(app, base_url="http://127.0.0.1:8000")


def _line_sig(secret: str, body: bytes) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


def _x_sig(secret: str, body: bytes) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


def test_resolve_remote_config_defaults_env_and_cli(monkeypatch):
    remote = _remote()
    for k in list(os.environ):
        if k.startswith("TALKBRIDGE_"):
            monkeypatch.delenv(k, raising=False)
    cfg = remote.resolve_remote_config(env={})
    assert cfg["transport"] == "stdio" and cfg["host"] == "127.0.0.1" and cfg["port"] == 8000
    assert cfg["auth_enabled"] is False and cfg["auth_token"] is None
    assert cfg["endpoint"] is None and cfg["healthz_path"] == "/healthz"
    assert cfg["webhook_paths"] == {"line": "/webhooks/line", "x": "/webhooks/x", "kakao_biz": "/webhook/kakao"}

    env = {"TALKBRIDGE_TRANSPORT": "sse", "TALKBRIDGE_HOST": "0.0.0.0", "TALKBRIDGE_PORT": "9100", "TALKBRIDGE_AUTH_TOKEN": "secret-token-xyz"}
    cfg = remote.resolve_remote_config(env=env)
    assert cfg["transport"] == "sse" and cfg["host"] == "0.0.0.0" and cfg["port"] == 9100
    assert cfg["auth_enabled"] is True and cfg["auth_token"] == "secret-token-xyz"
    assert cfg["endpoint"] == "/sse" and cfg["sse_message_path"] == "/messages/"
    pub = remote.public_view(cfg)
    assert "auth_token" not in pub and pub["auth_enabled"] is True

    cfg = remote.resolve_remote_config("streamable-http", "127.0.0.1", 9200, env=env)
    assert cfg["transport"] == "streamable-http" and cfg["port"] == 9200
    assert cfg["endpoint"] == "/mcp" and cfg["sse_message_path"] is None

    with pytest.raises(ValueError):
        remote.resolve_remote_config("websocket", env=env)
    with pytest.raises(ValueError):
        remote.resolve_remote_config(cli_port="not-a-port", env=env)
    with pytest.raises(ValueError):
        remote.resolve_remote_config(cli_port=70000, env=env)


def test_build_http_app_rejects_stdio():
    with pytest.raises(ValueError):
        _remote().build_http_app(_server().mcp, "stdio")


def test_health_payload_contents(settings):
    payload = _remote().health_payload(settings)
    assert payload["ok"] is True and payload["status"] == "ok"
    assert payload["server"] == "talkbridge-mcp" and payload["version"] == "0.2.0"
    assert payload["live_ready"] is False and payload["healthz_path"] == "/healthz"
    assert payload["webhook_paths"]["line"] == "/webhooks/line" and payload["webhook_paths"]["kakao_biz"] == "/webhook/kakao"
    data = payload["data"]
    assert data["platforms"]["line"]["configured"] is False and data["platforms"]["x"]["configured"] is False
    assert data["counts"]["conversations"] == 3 and data["counts"]["messages"] == 6
    assert data["auto_reply_mode"] == "auto" and data["kill_switch_active"] is False
    assert data["x_budget"]["daily_budget_usd"] == 50.0 and data["x_budget"]["spent_today_usd"] == 0.0
    assert data["x_budget"]["unlimited"] is False and data["x_budget"]["remaining_today_usd"] == 50.0
    assert data["reply_speed"]["line"]["min_s"] == 1.5 and data["reply_speed"]["x"]["max_s"] == 25.0
    assert data["sample_seeded"] is True and data["llm_provider"] is None
    assert data["google_calendar_configured"] is False
    # 비밀 값은 절대 나가지 않는다
    blob = json.dumps(payload)
    assert "auth_token" not in blob


def test_healthz_and_bearer_auth_streamable_http(settings):
    srv, remote = _server(), _remote()
    app = remote.build_http_app(srv.mcp, "streamable-http", host="127.0.0.1", auth_token="test-token-123")
    with _client(app) as client:
        res = client.get("/healthz")
        assert res.status_code == 200, res.text[:300]
        data = res.json()
        assert data["ok"] is True and data["transport"] == "streamable-http"
        assert data["auth_enabled"] is True and data["server"] == "talkbridge-mcp"
        assert data["data"]["counts"]["conversations"] == 3

        res = client.post("/mcp", json=INIT_BODY)
        assert res.status_code == 401 and res.headers.get("www-authenticate") == "Bearer"
        assert res.json()["ok"] is False
        assert client.post("/mcp", json=INIT_BODY, headers={"Authorization": "Bearer wrong-token"}).status_code == 401
        assert client.post("/mcp", json=INIT_BODY, headers={"Authorization": "Basic dGVzdC10b2tlbi0xMjM="}).status_code == 401

        res = client.post("/mcp", json=INIT_BODY, headers={"Authorization": "Bearer test-token-123", **MCP_HEADERS})
        assert res.status_code == 200, res.text[:300]
        assert '"result"' in res.text and "talkbridge" in res.text


def test_sse_app_healthz_and_bearer_auth():
    srv, remote = _server(), _remote()
    app = remote.build_http_app(srv.mcp, "sse", host="127.0.0.1", auth_token="test-token-123")
    with _client(app) as client:
        res = client.get("/healthz")
        assert res.status_code == 200 and res.json()["transport"] == "sse"
        assert client.get("/sse").status_code == 401
        assert client.post("/messages/?session_id=abc").status_code == 401


def test_remote_without_token_is_open_and_reports_auth_off():
    srv, remote = _server(), _remote()
    app = remote.build_http_app(srv.mcp, "streamable-http", host="0.0.0.0", auth_token=None)
    with _client(app) as client:
        health = client.get("/healthz").json()
        assert health["ok"] is True and health["auth_enabled"] is False
        res = client.post("/mcp", json=INIT_BODY, headers=MCP_HEADERS)
        assert res.status_code == 200, res.text[:300]
        assert '"result"' in res.text


def test_healthz_returns_503_when_db_unavailable(monkeypatch):
    srv, remote = _server(), _remote()

    def boom(*_a, **_k):
        raise RuntimeError("DB 고장")

    monkeypatch.setattr(db, "get_counts", boom)
    app = remote.build_http_app(srv.mcp, "streamable-http", host="0.0.0.0", auth_token=None)
    with _client(app) as client:
        res = client.get("/healthz")
        assert res.status_code == 503
        data = res.json()
        assert data["ok"] is False and data["status"] == "degraded"
        assert "DB 고장" in data["data"]["error"]


def test_line_webhook_signature_and_background_processing(monkeypatch, http_mock):
    srv, remote = _server(), _remote()
    monkeypatch.setenv("TALKBRIDGE_LINE_CHANNEL_SECRET", "wh-secret")
    monkeypatch.setenv("TALKBRIDGE_LINE_CHANNEL_ACCESS_TOKEN", "line-token")
    monkeypatch.setenv("TALKBRIDGE_ENABLE_LIVE", "1")
    monkeypatch.setenv("TALKBRIDGE_TEST_NO_SLEEP", "1")
    settings = config.get_settings()
    payload = json.loads(config.SAMPLE_EVENTS_PATH.read_text(encoding="utf-8"))["line"]
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    app = remote.build_http_app(srv.mcp, "streamable-http", host="127.0.0.1", auth_token="tok-1")
    http_mock.add("POST", "/v2/bot/message/reply", 200, {}).add("POST", "/v2/bot/message/push", 200, {})
    with _client(app) as client:
        # 서명 없음/잘못된 서명 → 401
        res = client.post("/webhooks/line", content=body, headers={"Content-Type": "application/json"})
        assert res.status_code == 401 and res.json()["error"] == "InvalidSignature"
        res = client.post("/webhooks/line", content=body, headers={"Content-Type": "application/json", "X-Line-Signature": "bad"})
        assert res.status_code == 401

        # 웹훅은 Bearer 인증 예외 — Authorization 없이도 서명만 맞으면 200 (즉시 응답 + 백그라운드 처리)
        sig = _line_sig("wh-secret", body)
        res = client.post("/webhooks/line", content=body, headers={"Content-Type": "application/json", "X-Line-Signature": sig})
        assert res.status_code == 200, res.text[:300]
        data = res.json()
        assert data["ok"] is True and data["processing"] == "background"
        assert data["platform"] == "line" and data["accepted"] == 6
        assert len(data["events"]) == 6 and data["events"][0]["has_reply_token"] is True

        # TestClient 는 BackgroundTask 완료 후 반환 — 6개 이벤트가 파이프라인을 통과했어야 한다
        with db.session(settings.db_path, settings) as conn:
            conv = db.get_conversation(conn, "line:Uline_evt_001")
            assert conv is not None and conv["user_name"] == "이서연"
            msgs = db.list_messages(conn, "line:Uline_evt_001")
            assert [m["status"] for m in msgs] == ["received", "auto_replied"]
            assert msgs[1]["scheduled_delay_s"] is not None and 1.5 <= msgs[1]["scheduled_delay_s"] <= 8.0
            open_escs = db.list_escalations_db(conn, status="open", platform="line", limit=50)
            triggers = sorted(t for e in open_escs if e["conversation_id"] != "line:Uline_sample_002" for t in e["triggers"])
            assert "refund" in triggers and "pii" in triggers and "abuse" in triggers and "no_faq_match" in triggers

        reply_calls = http_mock.calls_to("/v2/bot/message/reply")
        assert len(reply_calls) == 6  # 6개 모두 replyToken 답장
        rts = sorted(http_mock.json_body(c)["replyToken"] for c in reply_calls)
        assert rts[0] == "sample-reply-token-001" and rts[-1] == "sample-reply-token-006"

        # 미인증 /mcp 는 여전히 401 (Bearer 예외는 healthz·webhook 뿐)
        assert client.post("/mcp", json=INIT_BODY).status_code == 401


def test_line_webhook_missing_secret_and_invalid_json(monkeypatch):
    srv, remote = _server(), _remote()
    app = remote.build_http_app(srv.mcp, "streamable-http", host="127.0.0.1", auth_token=None)
    body = b'{"events": []}'
    with _client(app) as client:
        # 시크릿 미설정 → 503 (서명 검증 불가)
        res = client.post("/webhooks/line", content=body, headers={"X-Line-Signature": "x"})
        assert res.status_code == 503 and res.json()["error"] == "LineChannelSecretNotConfigured"

        monkeypatch.setenv("TALKBRIDGE_LINE_CHANNEL_SECRET", "s1")
        bad = b"not-json"
        sig = _line_sig("s1", bad)
        res2 = client.post("/webhooks/line", content=bad, headers={"X-Line-Signature": sig})
        assert res2.status_code == 400 and res2.json()["error"] == "InvalidJson"

        # 알 수 없는 이벤트 타입만 있는 정상 JSON → 200 accepted 0
        empty = b'{"events": []}'
        res3 = client.post("/webhooks/line", content=empty, headers={"X-Line-Signature": _line_sig("s1", empty)})
        assert res3.status_code == 200 and res3.json()["accepted"] == 0


def test_line_webhook_applies_random_delay_in_background_before_reply(monkeypatch, http_mock):
    """TALKBRIDGE_TEST_NO_SLEEP 없이 돌려서, 백그라운드 태스크가 계산된 랜덤 지연만큼 기다린 뒤 reply 를 보내는지 확인."""
    srv, remote = _server(), _remote()
    monkeypatch.setenv("TALKBRIDGE_LINE_CHANNEL_SECRET", "wh-secret")
    monkeypatch.setenv("TALKBRIDGE_LINE_CHANNEL_ACCESS_TOKEN", "line-token")
    monkeypatch.setenv("TALKBRIDGE_ENABLE_LIVE", "1")
    monkeypatch.delenv("TALKBRIDGE_TEST_NO_SLEEP")
    slept: list[float] = []
    monkeypatch.setattr("talkbridge_mcp.delay.time.sleep", lambda s: slept.append(float(s)))
    http_mock.add("POST", "/v2/bot/message/reply", 200, {})

    payload = {"events": [{"type": "message", "source": {"type": "user", "userId": "Udelay_wh"}, "replyToken": "rt-delay", "message": {"id": "m-delay", "type": "text", "text": "운영시간이 언제인가요?"}, "webhookEventId": "delay-wh-1", "timestamp": 1797660000000}]}
    body = json.dumps(payload).encode()
    app = remote.build_http_app(srv.mcp, "streamable-http", host="127.0.0.1", auth_token=None)
    with _client(app) as client:
        res = client.post("/webhooks/line", content=body, headers={"X-Line-Signature": _line_sig("wh-secret", body)})
        assert res.status_code == 200 and res.json()["accepted"] == 1
    # 지연 적용 경로: sleep 이 [1.5, 8.0] 범위 값으로 정확히 1회 호출됐고, 그 뒤 reply 가 나갔다
    assert len(slept) == 1 and 1.5 <= slept[0] <= 8.0
    reply_calls = http_mock.calls_to("/v2/bot/message/reply")
    assert len(reply_calls) == 1 and http_mock.json_body(reply_calls[0])["replyToken"] == "rt-delay"
    settings = config.get_settings()
    with db.session(settings.db_path, settings) as conn:
        msgs = db.list_messages(conn, "line:Udelay_wh")
        assert msgs[-1]["status"] == "auto_replied" and msgs[-1]["scheduled_delay_s"] == round(slept[0], 3)
        assert msgs[-1]["meta"]["delay_applied"] is True


def test_x_webhook_crc_and_signed_events(monkeypatch, http_mock):
    srv, remote = _server(), _remote()
    app = remote.build_http_app(srv.mcp, "streamable-http", host="127.0.0.1", auth_token=None)
    payload = {"mentions": [{"id": "3001", "text": "@talkbridge_bot 요금제가 어떻게 되나요?", "author_id": "x_wh_u1", "author_name": "웹훅유저", "conversation_id": "3001", "created_at": "2026-12-19T03:00:00+09:00"}], "dms": [{"id": "dm_wh_1", "text": "배송은 언제 되나요?", "sender_id": "x_wh_u2", "sender_name": "DM유저", "conversation_id": "dmc_wh_2", "created_at": "2026-12-19T03:01:00+09:00"}]}
    body = json.dumps(payload, ensure_ascii=False).encode()
    with _client(app) as client:
        # consumer secret 없으면 CRC 는 503, POST 는 서명 없이 처리
        res = client.get("/webhooks/x", params={"crc_token": "crc-1"})
        assert res.status_code == 503 and res.json()["error"] == "XConsumerSecretNotConfigured"

        monkeypatch.setenv("TALKBRIDGE_X_CONSUMER_SECRET", "x-consumer-secret")
        monkeypatch.setenv("TALKBRIDGE_X_BOT_USER_ID", "x_bot_1")
        crc = client.get("/webhooks/x", params={"crc_token": "crc-1"})
        assert crc.status_code == 200
        assert crc.json()["response_token"] == x_adapter.crc_response("x-consumer-secret", "crc-1")
        assert client.get("/webhooks/x").status_code == 400  # crc_token 없음

        # 서명 없음/잘못된 서명 → 401
        assert client.post("/webhooks/x", content=body).status_code == 401
        assert client.post("/webhooks/x", content=body, headers={"x-twitter-webhooks-signature": "bad"}).status_code == 401

        sig = _x_sig("x-consumer-secret", body)
        res = client.post("/webhooks/x", content=body, headers={"x-twitter-webhooks-signature": sig})
        assert res.status_code == 200, res.text[:300]
        data = res.json()
        assert data["ok"] is True and data["platform"] == "x" and data["accepted"] == 2 and data["processing"] == "background"
        assert data["signature_verified"] is True

        # 백그라운드 처리 결과(드라이런) + 수신 비용 기록(멘션 조회 $0.005, DM 수신 $0.010)
        settings = config.get_settings()
        with db.session(settings.db_path, settings) as conn:
            assert db.get_conversation(conn, "x:mention:3001") is not None
            assert db.get_conversation(conn, "x:dm:x_wh_u2") is not None
            m = db.list_messages(conn, "x:mention:3001")
            assert [x["status"] for x in m] == ["received", "dry_run"]
            costs = db.list_cost_entries(conn, platform="x")
            ops = sorted(c["operation"] for c in costs)
            assert ops == ["dm_receive", "mention_read"]
            assert round(db.cost_spent_on_day(conn, "x"), 4) == 0.015


def test_cli_http_server_starts_and_serves_healthz(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])

    env = dict(os.environ)
    for k in list(env):
        if k.startswith(("TALKBRIDGE_", "GOOGLE_CALENDAR_")):
            env.pop(k, None)
    env.update(
        {
            "TALKBRIDGE_ENV_FILE": str(tmp_path / ".env.test-isolated"),
            "TALKBRIDGE_DB_PATH": str(tmp_path / "data" / "talkbridge.db"),
            "TALKBRIDGE_ICS_DIR": str(tmp_path / "data" / "calendar"),
            "TALKBRIDGE_REPORTS_DIR": str(tmp_path / "reports"),
            "TALKBRIDGE_AUTH_TOKEN": "live-test-token",
            "PYTHONPATH": str(REPO_ROOT / "src") + os.pathsep + env.get("PYTHONPATH", ""),
        }
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "talkbridge_mcp.server", "--transport", "streamable-http", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(tmp_path),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.time() + 30
        data = None
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2) as res:
                    data = json.loads(res.read().decode("utf-8"))
                break
            except Exception:
                if proc.poll() is not None:
                    break
                time.sleep(0.3)
        assert data is not None, (proc.poll(), proc.stderr.read().decode("utf-8", "replace")[-500:] if proc.poll() is not None else "timeout")
        assert data["ok"] is True and data["transport"] == "streamable-http" and data["auth_enabled"] is True
        assert data["data"]["counts"]["conversations"] == 3 and data["data"]["counts"]["messages"] == 6
        assert data["data"]["reply_speed"]["line"]["min_s"] == 1.5

        # 인증 없이 /mcp → 401
        req = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", data=json.dumps(INIT_BODY).encode(), method="POST", headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
        try:
            urllib.request.urlopen(req, timeout=3)
            raise AssertionError("401 이어야 합니다")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
        # 토큰 있으면 200
        req2 = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp",
            data=json.dumps(INIT_BODY).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "Authorization": "Bearer live-test-token"},
        )
        with urllib.request.urlopen(req2, timeout=5) as res:
            text = res.read().decode("utf-8")
        assert res.status == 200 and '"result"' in text and "talkbridge" in text
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
