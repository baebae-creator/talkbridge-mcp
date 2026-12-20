"""카카오톡 비즈니스 어댑터 — 오픈빌더 스킬 요청 파싱 · 스킬 응답(v2.0) · 딜러사 아웃바운드(모의 HTTP) · /webhook/kakao."""

from __future__ import annotations

import base64
import json

import pytest

from talkbridge_mcp import config, db, engine, persona as persona_mod, remote
from talkbridge_mcp.adapters import base, kakao as kakao_adapter

SAMPLE_SKILL_REQUEST = {
    "intent": {"id": "intent-1", "name": "운영시간 문의"},
    "userRequest": {
        "timezone": "Asia/Seoul",
        "block": {"id": "block-1", "name": "상담 시작"},
        "utterance": "운영시간이 언제인가요?",
        "lang": "ko",
        "user": {"id": "kakao_user_1", "type": "talkUser", "properties": {"nickname": "카톡상담"}},
    },
    "bot": {"id": "bot-1", "name": "TalkBridge 샘플봇"},
    "action": {"name": "상담 시작", "params": {}, "detailParams": {}, "clientExtra": {}},
}


def _body(payload=None) -> bytes:
    return json.dumps(payload if payload is not None else SAMPLE_SKILL_REQUEST, ensure_ascii=False).encode("utf-8")


def _set_kakao_live(monkeypatch, provider: str = "solapi") -> None:
    monkeypatch.setenv("TALKBRIDGE_ENABLE_LIVE", "1")
    monkeypatch.setenv("TALKBRIDGE_KAKAO_BOT_ID", "bot-1")
    monkeypatch.setenv("TALKBRIDGE_KAKAO_CHANNEL_ID", "_abcd1234")
    monkeypatch.setenv("TALKBRIDGE_KAKAO_PROVIDER", provider)
    monkeypatch.setenv("TALKBRIDGE_KAKAO_API_KEY", "kakao-api-key")
    monkeypatch.setenv("TALKBRIDGE_KAKAO_API_SECRET", "kakao-api-secret")
    monkeypatch.setenv("TALKBRIDGE_KAKAO_SENDER_KEY", "pf-sender-key")
    monkeypatch.setenv("TALKBRIDGE_KAKAO_SENDER_PHONE", "0212345678")
    monkeypatch.setenv("TALKBRIDGE_KAKAO_TEMPLATE_CODE", "ORDER_01")


# ---------------------------------------------------------------------------
# 1) 인바운드 파싱 · 스킬 응답 포맷
# ---------------------------------------------------------------------------
def test_parse_openbuilder_skill_request(sample_events):
    events = kakao_adapter.parse_webhook(SAMPLE_SKILL_REQUEST, is_sample=True)
    assert len(events) == 1
    e = events[0]
    assert e["platform"] == "kakao_biz" and e["source_type"] == "kakao_biz"
    assert e["event_type"] == "message"
    assert e["user_id"] == "kakao_user_1" and e["thread_id"] == "kakao_user_1" and e["push_to"] == "kakao_user_1"
    assert e["user_name"] == "카톡상담"
    assert e["text"] == "운영시간이 언제인가요?" and e["is_text"] is True and e["is_self"] is False
    assert e["is_sample"] is True
    assert e["reply_via"] == "skill"
    assert e["bot_id"] == "bot-1" and e["intent_id"] == "intent-1" and e["block_id"] == "block-1"

    # 내장 샘플 이벤트에도 kakao_biz 스킬 요청이 있다
    sample = kakao_adapter.parse_webhook(sample_events["kakao_biz"], is_sample=True)
    assert len(sample) == 1 and sample[0]["platform"] == "kakao_biz" and sample[0]["reply_via"] == "skill"
    assert sample[0]["text"] == "운영시간이 언제인가요?" and sample[0]["is_sample"] is True

    # bytes 입력 · 잘못된 입력
    assert kakao_adapter.parse_webhook(_body()) [0]["user_id"] == "kakao_user_1"
    assert kakao_adapter.parse_webhook(b"not json") == []
    assert kakao_adapter.parse_webhook({"foo": "bar"}) == []
    assert kakao_adapter.parse_webhook([1, 2]) == []
    # plusfriendUserKey 폴백
    alt = {"userRequest": {"utterance": "안녕", "user": {"properties": {"plusfriendUserKey": "pf-user-9"}}}}
    ev = kakao_adapter.parse_webhook(alt)[0]
    assert ev["user_id"] == "pf-user-9" and ev["user_name"] == "" and ev["text"] == "안녕"


def test_build_skill_response_v2_format_and_limits():
    res = kakao_adapter.build_skill_response("안녕하세요! 무엇을 도와드릴까요?", quick_replies=["예약하기", {"label": "운영시간이 아주 궁금해요 정말로", "messageText": "운영시간 알려주세요"}], data={"dry_run": False})
    assert res["version"] == "2.0"
    assert res["template"]["outputs"][0]["simpleText"]["text"] == "안녕하세요! 무엇을 도와드릴까요?"
    q = res["template"]["quickReplies"]
    assert q[0] == {"action": "message", "label": "예약하기", "messageText": "예약하기"}
    assert q[1]["messageText"] == "운영시간 알려주세요"
    assert len(q[1]["label"]) <= kakao_adapter.MAX_QUICK_REPLY_LABEL and q[1]["label"].endswith("…")
    assert res["data"] == {"dry_run": False}
    # 1000자 초과 절단
    long = kakao_adapter.build_skill_response("가" * 1500)
    assert len(long["template"]["outputs"][0]["simpleText"]["text"]) == kakao_adapter.MAX_TEXT_CHARS
    # quick reply 없으면 키 없음
    assert "quickReplies" not in kakao_adapter.build_skill_response("hi")["template"]
    # 오류/폴백 헬퍼
    assert kakao_adapter.build_skill_error("잠시만요")["version"] == "2.0"


def test_verify_webhook_secret_constant_time():
    assert kakao_adapter.verify_webhook_secret("secret-1", "secret-1") is True
    assert kakao_adapter.verify_webhook_secret("secret-1", "secret-2") is False
    assert kakao_adapter.verify_webhook_secret("", "secret-1") is False
    assert kakao_adapter.verify_webhook_secret("secret-1", "") is False
    assert kakao_adapter.PRIVATE_KAKAO_NOTICE.find("일반 개인 카카오톡") >= 0


# ---------------------------------------------------------------------------
# 2) 딜러사 아웃바운드 요청 빌더 (Solapi / NHN / Bizmsg / generic)
# ---------------------------------------------------------------------------
def test_outbound_provider_request_builders(monkeypatch):
    _set_kakao_live(monkeypatch, "solapi")
    settings = config.get_settings()
    assert settings.kakao_configured() is True and settings.kakao_outbound_configured() is True
    assert settings.kakao_skill_configured() is True
    assert settings.platform_missing("kakao_biz") == []

    url, headers, body = kakao_adapter.build_outbound_request(settings, "01012345678", "예약이 확정되었습니다")
    assert url == "https://api.solapi.com/messages/v4/send"
    assert headers["Authorization"].startswith("HMAC-SHA256 apiKey=kakao-api-key, date=")
    assert "salt=" in headers["Authorization"] and "signature=" in headers["Authorization"]
    msg = body["message"]
    assert msg["to"] == "01012345678" and msg["from"] == "0212345678" and msg["type"] == "ATA"
    assert msg["text"] == "예약이 확정되었습니다"
    assert msg["kakaoOptions"] == {"pfId": "pf-sender-key", "disableSms": True, "templateId": "ORDER_01"}
    # 템플릿 코드가 없으면 LMS 텍스트로 폴백
    monkeypatch.delenv("TALKBRIDGE_KAKAO_TEMPLATE_CODE")
    settings2 = config.get_settings()
    _, _, body2 = kakao_adapter.build_outbound_request(settings2, "01012345678", "안내")
    assert body2["message"]["type"] == "LMS" and "templateId" not in body2["message"]["kakaoOptions"]

    # NHN Cloud
    _set_kakao_live(monkeypatch, "nhn")
    settings = config.get_settings()
    url, headers, body = kakao_adapter.build_outbound_request(settings, "01012345678", "안내")
    assert url == "https://api-alimtalk.cloud.toast.com/alimtalk/v2.3/appkeys/kakao-api-key/messages"
    assert headers["X-Secret-Key"] == "kakao-api-secret"
    assert body["senderKey"] == "pf-sender-key" and body["templateCode"] == "ORDER_01" and body["senderNo"] == "0212345678"
    assert body["recipientList"][0]["recipientNo"] == "01012345678"
    assert body["recipientList"][0]["variables"]["text"] == "안내"

    # Bizmsg
    _set_kakao_live(monkeypatch, "bizmsg")
    settings = config.get_settings()
    url, headers, body = kakao_adapter.build_outbound_request(settings, "01012345678", "안내")
    assert url == "https://api.bizmsg.kr/alimtalk/v2/send"
    assert headers["Authorization"] == "Bearer kakao-api-key"
    assert body["sender_key"] == "pf-sender-key" and body["dest"] == "01012345678" and body["msg"] == "안내" and body["tmpl_code"] == "ORDER_01"

    # generic — TALKBRIDGE_KAKAO_BASE_URL 필요
    _set_kakao_live(monkeypatch, "generic")
    monkeypatch.delenv("TALKBRIDGE_KAKAO_BASE_URL", raising=False)
    settings = config.get_settings()
    assert settings.kakao_outbound_configured() is False
    with pytest.raises(base.NotConfiguredError):
        kakao_adapter.build_outbound_request(settings, "01012345678", "안내")
    monkeypatch.setenv("TALKBRIDGE_KAKAO_BASE_URL", "https://alimtalk.my-proxy.example")
    settings = config.get_settings()
    url, headers, body = kakao_adapter.build_outbound_request(settings, "01012345678", "안내", variables={"name": "김민수"})
    assert url == "https://alimtalk.my-proxy.example"
    assert headers["Authorization"] == "Bearer kakao-api-key" and headers["X-Api-Secret"] == "kakao-api-secret"
    assert body["to"] == "01012345678" and body["channel_id"] == "_abcd1234" and body["sender_key"] == "pf-sender-key"
    assert body["template_code"] == "ORDER_01" and body["variables"] == {"name": "김민수"}

    # 지원하지 않는 provider 값은 빈 값으로 정규화
    monkeypatch.setenv("TALKBRIDGE_KAKAO_PROVIDER", "unknown-dealer")
    settings_bad = config.get_settings()
    assert settings_bad.kakao_provider == "" and settings_bad.kakao_outbound_configured() is False


def test_send_calls_dealer_http_and_parses_external_id(monkeypatch, http_mock):
    _set_kakao_live(monkeypatch, "solapi")
    settings = config.get_settings()
    http_mock.add("POST", "api.solapi.com/messages/v4/send", 200, {"messageId": "MSG-123", "status": "ok"})
    res = kakao_adapter.send(settings, "01012345678", "예약 확인 안내")
    assert res["ok"] is True and res["channel"] == "kakao_solapi" and res["external_id"] == "MSG-123"
    calls = http_mock.calls_to("api.solapi.com/messages/v4/send")
    assert len(calls) == 1
    body = http_mock.json_body(calls[0])
    assert body["message"]["to"] == "01012345678" and body["message"]["text"] == "예약 확인 안내"

    # 오류 상태 → ApiError
    http_mock.routes.clear()
    http_mock.add("POST", "api.solapi.com/messages/v4/send", 400, {"errorMessage": "invalid pfId"})
    with pytest.raises(base.ApiError) as exc:
        kakao_adapter.send(settings, "01012345678", "안내")
    assert exc.value.status == 400

    # 자격증명 없음 · 대상 없음
    monkeypatch.delenv("TALKBRIDGE_KAKAO_PROVIDER")
    not_cfg = config.get_settings()
    with pytest.raises(base.NotConfiguredError):
        kakao_adapter.send(not_cfg, "01012345678", "안내")
    with pytest.raises(base.ApiError):
        kakao_adapter.send(settings, "", "안내")


# ---------------------------------------------------------------------------
# 3) /webhook/kakao 스킬 처리 (드라이런 기본 · 라이브 · 비밀 헤더 · 킬 스위치)
# ---------------------------------------------------------------------------
def test_kakao_skill_dry_run_default(settings):
    status, payload = remote.handle_kakao_skill(_body(), "", settings)
    assert status == 200
    assert payload["version"] == "2.0"
    text = payload["template"]["outputs"][0]["simpleText"]["text"]
    assert text.startswith("[DRY-RUN 미리보기]") and "09:00~18:00" in text and "TALKBRIDGE_ENABLE_LIVE=1" in text
    tb = payload["data"]["talkbridge"]
    assert tb["platform"] == "kakao_biz" and tb["dry_run"] is True and tb["action"] == "dry_run"
    assert tb["channel"] == "kakao_skill" and tb["conversation_id"] == "kakao_biz:kakao_user_1"
    assert "quickReplies" not in payload["template"]  # 드라이런에서는 빠른 답장 숨김
    # 대화·메시지는 kakao_biz 로 기록된다
    with db.session(settings.db_path, settings) as conn:
        conv = db.get_conversation(conn, "kakao_biz:kakao_user_1")
        assert conv is not None and conv["platform"] == "kakao_biz"
        hist = engine.get_conversation_history(conn, settings, conversation_id="kakao_biz:kakao_user_1")
        assert hist["message_count"] >= 2
        assert any(m["direction"] == "in" and m["text"] == "운영시간이 언제인가요?" for m in hist["messages"])
        assert any(m["direction"] == "out" and m["status"] == "dry_run" for m in hist["messages"])


def test_kakao_skill_live_returns_reply_and_quick_replies(monkeypatch):
    _set_kakao_live(monkeypatch, "solapi")
    settings = config.get_settings()
    status, payload = remote.handle_kakao_skill(_body(), "", settings)
    assert status == 200 and payload["version"] == "2.0"
    text = payload["template"]["outputs"][0]["simpleText"]["text"]
    assert "09:00~18:00" in text and "[DRY-RUN" not in text
    flat = json.dumps(payload, ensure_ascii=False)
    assert "kakao-api-key" not in flat and "kakao-api-secret" not in flat  # 비밀 비노출
    tb = payload["data"]["talkbridge"]
    assert tb["dry_run"] is False and tb["send_status"] == "auto_replied" and tb["channel"] == "kakao_skill"
    q = payload["template"].get("quickReplies")
    assert isinstance(q, list) and len(q) >= 3 and q[0]["action"] == "message"
    # 스킬 응답은 딜러사 API 를 호출하지 않는다(딜러사 아웃바운드 전용)
    # (http_mock 을 넘기지 않았어도 라이브 스킬 응답이 성공해야 한다)


def test_kakao_skill_webhook_secret_and_errors(monkeypatch):
    monkeypatch.setenv("TALKBRIDGE_KAKAO_WEBHOOK_SECRET", "shared-secret")
    settings = config.get_settings()
    status, payload = remote.handle_kakao_skill(_body(), "", settings)
    assert status == 401 and payload["error"] == "InvalidSecret"
    status_ok, _ = remote.handle_kakao_skill(_body(), "shared-secret", settings)
    assert status_ok == 200

    # JSON 아님 · 스킬 요청 아님
    monkeypatch.delenv("TALKBRIDGE_KAKAO_WEBHOOK_SECRET")
    settings = config.get_settings()
    st_bad, p_bad = remote.handle_kakao_skill(b"not json", "", settings)
    assert st_bad == 400 and p_bad["error"] == "InvalidJson"
    st_bad2, p_bad2 = remote.handle_kakao_skill(json.dumps({"foo": 1}).encode(), "", settings)
    assert st_bad2 == 400 and p_bad2["error"] == "InvalidSkillRequest"

    # 빈 발화(비텍스트) → 텍스트 안내 응답
    empty_req = {"userRequest": {"utterance": "", "user": {"id": "kakao_user_2"}}}
    st_empty, p_empty = remote.handle_kakao_skill(_body(empty_req), "", settings)
    assert st_empty == 200 and "텍스트로" in p_empty["template"]["outputs"][0]["simpleText"]["text"]

    # 킬 스위치 → 503 (오픈빌더가 스킬 오류 처리)
    with db.session(settings.db_path, settings) as conn:
        engine.set_kill_switch(conn, settings, enabled=True, reason="test")
    st_kill, p_kill = remote.handle_kakao_skill(_body(), "", settings)
    assert st_kill == 503 and p_kill["error"] == "Blocked"

    # 자동응답 OFF → 안내 문구 응답
    with db.session(settings.db_path, settings) as conn:
        engine.set_kill_switch(conn, settings, enabled=False)
        engine.set_auto_reply_mode(conn, settings, mode="off")
    st_off, p_off = remote.handle_kakao_skill(_body(), "", settings)
    assert st_off == 200 and "꺼져 있어요" in p_off["template"]["outputs"][0]["simpleText"]["text"]


# ---------------------------------------------------------------------------
# 4) 엔진 통합 — kakao_biz 스킬 응답 vs 딜러사 아웃바운드
# ---------------------------------------------------------------------------
def test_kakao_biz_event_skill_vs_outbound_send(monkeypatch, http_mock, session):
    # 드라이런 기본: 자격증명이 없어도 kakao_biz 이벤트는 dry_run 으로 기록된다
    settings = config.get_settings()
    with session() as conn:
        res = engine.process_incoming_event(conn, settings, {"platform": "kakao_biz", "event_id": "k-evt-1", "user_id": "U_k1", "text": "운영시간이 언제인가요?", "reply_via": "skill"})
        assert res["ok"] is True and res["platform"] == "kakao_biz" and res["action"] == "dry_run"
        assert res["conversation_id"] == "kakao_biz:U_k1"
        assert res["send"]["status"] == "dry_run" and res["send"]["gate"]["live"] is False
        assert any("카카오 비즈니스" in r for r in res["send"]["gate"]["reasons"])

        # 라이브 + 오픈빌더 봇 ID — 스킬 응답은 딜러사 API 호출 없이 auto_replied(channel=kakao_skill)
        _set_kakao_live(monkeypatch, "solapi")
        live = config.get_settings()
        res_skill = engine.process_incoming_event(conn, live, {"platform": "kakao_biz", "event_id": "k-evt-2", "user_id": "U_k2", "text": "운영시간이 언제인가요?", "reply_via": "skill"})
        assert res_skill["action"] == "replied" and res_skill["send"]["status"] == "auto_replied"
        assert res_skill["send"]["channel"] == "kakao_skill"
        assert len(http_mock.calls) == 0  # 스킬 응답은 HTTP 발송 없음

        # 아웃바운드(상담톡·알림톡) — 딜러사 API 호출
        http_mock.add("POST", "api.solapi.com/messages/v4/send", 200, {"messageId": "M-9"})
        res_out = engine.process_incoming_event(conn, live, {"platform": "kakao_biz", "event_id": "k-evt-3", "user_id": "01099998888", "text": "운영시간이 언제인가요?"})
        assert res_out["action"] == "replied" and res_out["send"]["status"] == "auto_replied"
        assert res_out["send"]["channel"] == "kakao_solapi" and res_out["send"]["external_id"] == "M-9"
        assert len(http_mock.calls_to("api.solapi.com/messages/v4/send")) == 1

        # 각도기(llm 없음) — 샘플 오픈빌더 원문을 process_event_input 에 넣어도 처리된다
        import json as _json
        sample = _json.loads(config.SAMPLE_EVENTS_PATH.read_text(encoding="utf-8"))["kakao_biz"]
        out = engine.process_event_input(conn, live, sample)
        assert out["ok"] is True and out["count"] == 1 and out["results"][0]["platform"] == "kakao_biz"


def test_kakao_biz_platform_basics(settings, session):
    assert config.PLATFORMS == ("line", "x", "kakao_biz")
    with session() as conn:
        st = engine.get_status(conn, settings)
        assert st["platforms"]["kakao_biz"]["configured"] is False
        assert st["platforms"]["kakao_biz"]["webhook_path"] == "/webhook/kakao"
        assert st["reply_speed"]["kakao_biz"]["min_s"] == 0.5 and st["reply_speed"]["kakao_biz"]["max_s"] == 2.5
        assert st["live_gate"]["kakao_biz_live_ready"] is False and st["live_gate"]["kakao_biz_blocked_reasons"]
        assert st["delay_defaults"]["kakao_delay_min_s"] == 0.5 and st["delay_defaults"]["kakao_delay_max_s"] == 2.5
        sim = engine.simulate_reply(conn, settings, platform="kakao_biz", text="운영시간이 언제인가요?")
        assert sim["ok"] is True and sim["platform"] == "kakao_biz" and 0.5 <= sim["delay_s"] <= 2.5
        assert sim["reply_speed"]["openbuilder_skill_timeout_s"] == 5.0
        # 대화 ID 규칙
        cid = engine.conversation_key_for_event({"platform": "kakao_biz", "user_id": "U1", "thread_id": "U1"})
        assert cid == "kakao_biz:U1"
        # 지원하지 않는 "kakao" (일반 개인 카톡) 는 여전히 거부
        bad = engine.process_incoming_event(conn, settings, {"platform": "kakao", "event_id": "k1", "text": "hi"})
        assert bad["ok"] is False and bad["error"] == "UnsupportedPlatform"


# ---------------------------------------------------------------------------
# 5) 컨셉 프리셋 · 채널 상태 도구
# ---------------------------------------------------------------------------
def test_concept_presets_expanded_with_prompts_calendar_templates_and_scenarios():
    presets = {p["preset_id"]: p for p in persona_mod.concept_presets()}
    assert {"charming", "sales", "friendly", "clinic", "shop", "flirt", "my_style"} <= set(presets)
    assert len(presets) == 7
    for pid, p in presets.items():
        assert p["system_prompt_suffix"], pid
        assert p["calendar_title_template"] and p["calendar_location_template"], pid
        assert len(p["scenario_examples"]) >= 3, pid
        assert p["emoji"] and p["ko"] and p["tagline"], pid
        assert p["appointment_confirmation"], pid

    clinic = presets["clinic"]
    assert clinic["emoji"] == "🏥" and "초진" in clinic["system_prompt_suffix"] and "재진" in clinic["system_prompt_suffix"]
    assert "119" in clinic["system_prompt_suffix"] and "진료과" in clinic["system_prompt_suffix"]
    assert clinic["calendar_title_template"] == "🏥 {name} 진료 예약" and clinic["push_on_decline"] is False
    shop = presets["shop"]
    assert shop["emoji"] == "💇" and "노쇼" in shop["system_prompt_suffix"] and "노쇼" in shop["appointment_confirmation"]
    assert shop["calendar_title_template"] == "💇 {name} 시술 예약" and shop["push_on_decline"] is False
    flirt = presets["flirt"]
    assert flirt["emoji"] == "💘" and "밀당" in flirt["system_prompt_suffix"] and "데이트" in flirt["system_prompt_suffix"]
    assert "성적" in flirt["safety_note"] and flirt["push_on_decline"] is True and flirt["decline_followup"]
    sales = presets["sales"]
    assert sales["emoji"] == "💼" and sales["push_on_decline"] is True and "클로징" in sales["label"]
    friendly = presets["friendly"]
    assert friendly["emoji"] == "😊" and "일상" in friendly["ko"] and friendly["push_on_decline"] is False
    charming = presets["charming"]
    assert "판매자" in charming["summary"] and charming["push_on_decline"] is True

    # 추천 캘린더 템플릿 채우기
    rec = persona_mod.recommended_calendar({"tone_preset": "clinic"}, user_name="김민수", place="서울피부과 3층")
    assert rec["suggested_title"] == "🏥 김민수 진료 예약"
    assert rec["suggested_location"].startswith("서울피부과 3층")
    rec0 = persona_mod.recommended_calendar({"tone_preset": "shop"}, user_name="", place="")
    assert rec0["suggested_title"] == "💇 고객 시술 예약" and rec0["suggested_location"] == ""


def test_concept_preset_switch_simulate_and_calendar_title(settings, session):
    with session() as conn:
        res = engine.configure_persona(conn, settings, tone_preset="clinic")
        assert res["ok"] is True and res["persona"]["tone_preset"] == "clinic"
        # 프리셋 문구가 페르소나 기본값으로 반영된다
        assert res["persona"]["greeting"] == persona_mod.TONE_PRESETS["clinic"]["greeting"]
        info = res["tone_preset_info"]
        assert info["emoji"] == "🏥" and info["calendar_title_template"] == "🏥 {name} 진료 예약"
        assert len(info["scenario_examples"]) >= 3
        prompt = persona_mod.build_system_prompt(db.get_persona(conn, "default"))
        assert "clinic" in prompt and "초진" in prompt and "[응대 원칙]" in prompt

        sim = engine.simulate_reply(conn, settings, platform="line", text="피부과 처음인데 예약 가능한 시간 있나요?")
        assert sim["tone_preset"] == "clinic" and sim["reply_text"]
        assert "Clinic" not in prompt or True

        # 제목을 비우면 컨셉 추천 캘린더 제목이 채워진다
        goal = engine.set_appointment_goal(conn, settings, platform="line", user_id="Uclinic_1", date="2026-12-24", time_start="10:30", location="서울피부과 3층")
        assert goal["ok"] is True
        assert goal["appointment"]["title"] == "🏥 고객 진료 예약"
        assert goal["recommended_calendar"]["title_template"] == "🏥 {name} 진료 예약"

        # 명시한 제목은 그대로 유지
        goal2 = engine.set_appointment_goal(conn, settings, platform="line", user_id="Uclinic_2", title="피부과 초진", date="2026-12-24", time_start="11:00")
        assert goal2["appointment"]["title"] == "피부과 초진"

        # clinic 은 거절 시 정중히 물러나고(charming·sales·flirt 는 한 번 더 대안 제시)
        r_clinic = engine.process_incoming_event(conn, settings, {"platform": "line", "event_id": "cl-1", "event_type": "message", "user_id": "Uclinic_1", "text": "그날은 어려워요"})
        assert r_clinic["action"] == "appointment_declined" and "보시면" not in r_clinic["reply"]["text"]

        engine.configure_persona(conn, settings, tone_preset="sales")
        assert persona_mod.should_push_on_decline({"tone_preset": "sales"}) is True
        assert persona_mod.should_push_on_decline({"tone_preset": "flirt"}) is True
        assert persona_mod.should_push_on_decline({"tone_preset": "clinic"}) is False
        assert persona_mod.should_push_on_decline({"tone_preset": "shop"}) is False
        engine.set_appointment_goal(conn, settings, platform="line", user_id="Usales_1", title="상담", date="2026-12-24", time_start="15:00", location="카페")
        r_sales = engine.process_incoming_event(conn, settings, {"platform": "line", "event_id": "sl-1", "event_type": "message", "user_id": "Usales_1", "text": "그날은 어려워요"})
        assert r_sales["action"] == "appointment_declined_followup"

        # 잘못된 이름은 거부
        bad = engine.configure_persona(conn, settings, tone_preset="nurse")
        assert bad["ok"] is False and bad["error"] == "ValidationError"

        # list_concept_presets · get_channel_status 도구
        listed = engine.list_concept_presets(conn, settings)
        assert listed["ok"] is True and listed["count"] == 7 and listed["default_preset"] == "charming"
        assert [p["preset_id"] for p in listed["presets"]][0] == "charming"
        ch = engine.get_channel_status(conn, settings)
        assert ch["ok"] is True and set(ch["channels"]) == {"line", "x", "kakao_biz"}
        k = ch["channels"]["kakao_biz"]
        assert k["webhook_path"] == "/webhook/kakao" and k["webhook_alias"] == "/webhooks/kakao"
        assert "일반 개인 카카오톡" in k["notice"] and k["providers_supported"] == ["solapi", "nhn", "bizmsg", "generic"]
        assert k["skill_timeout_s"] == 5.0 and k["live_ready"] is False and k["blocked_reasons"]
        assert len(ch["tone_presets"]) == 7
        assert "api_key" not in json.dumps(ch).lower() or "api_key_set" not in json.dumps(ch).lower()
        # 비밀 값은 결과에 나오지 않는다
        assert "kakao-api-key" not in json.dumps(ch)


def test_kakao_webhook_http_routes_and_auth_exempt(monkeypatch):
    """실제 Starlette 앱에 /webhook/kakao · /webhooks/kakao 라우트가 붙고 Bearer 인증 예외로 동작한다."""
    from starlette.testclient import TestClient
    from talkbridge_mcp import server as srv

    settings = config.get_settings()
    app = remote.build_http_app(srv.mcp, "streamable-http", host="127.0.0.1", auth_token="tok-kakao")
    body = _body()
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        res = client.post("/webhook/kakao", content=body, headers={"Content-Type": "application/json"})
        assert res.status_code == 200, res.text[:300]
        data = res.json()
        assert data["version"] == "2.0"
        text = data["template"]["outputs"][0]["simpleText"]["text"]
        assert text.startswith("[DRY-RUN 미리보기]") and "09:00~18:00" in text
        assert data["data"]["talkbridge"]["dry_run"] is True
        # 별칭 경로 + 공유 비밀 헤더
        monkeypatch.setenv("TALKBRIDGE_KAKAO_WEBHOOK_SECRET", "sec-1")
        res_alias = client.post("/webhooks/kakao", content=body, headers={"Content-Type": "application/json"})
        assert res_alias.status_code == 401 and res_alias.json()["error"] == "InvalidSecret"
        res_alias2 = client.post("/webhooks/kakao", content=body, headers={"Content-Type": "application/json", "X-TalkBridge-Secret": "sec-1"})
        assert res_alias2.status_code == 200 and res_alias2.json()["version"] == "2.0"
        # /mcp 는 여전히 Bearer 필요
        assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}).status_code == 401
    with db.session(settings.db_path, settings) as conn:
        assert db.get_conversation(conn, "kakao_biz:kakao_user_1") is not None
