"""자동응답 엔진 — FAQ/템플릿 응답 · 라이브 모의 발송 · 에스컬레이션 · 루프 가드 · 킬 스위치 · X 예산 · 비용 리포트."""

from __future__ import annotations

import json
from datetime import timedelta

from conftest import set_live_env
from talkbridge_mcp import config, db, engine, guard as guard_mod, persona as persona_mod
from talkbridge_mcp.util import now_kst, today_str


def line_event(event_id, user_id, text, reply_token="rt", user_name=""):
    return {"platform": "line", "event_id": event_id, "event_type": "message", "user_id": user_id, "user_name": user_name, "text": text, "reply_token": reply_token}


def x_mention(event_id, user_id, text, tweet_id="500", thread_id="500"):
    return {"platform": "x", "event_id": event_id, "event_type": "mention", "user_id": user_id, "user_name": "X유저", "text": text, "tweet_id": tweet_id, "thread_id": thread_id}


def x_dm(event_id, user_id, text, thread="dm_thread_1"):
    return {"platform": "x", "event_id": event_id, "event_type": "dm", "user_id": user_id, "user_name": "DM유저", "text": text, "thread_id": thread}


# ---------------------------------------------------------------------------
# 상태 · 샘플 대화
# ---------------------------------------------------------------------------
def test_get_status_defaults(settings, session):
    with session() as conn:
        st = engine.get_status(conn, settings)
    assert st["ok"] is True and st["server"] == "talkbridge-mcp" and st["version"] == "0.2.0"
    assert st["platforms"]["line"]["configured"] is False and st["platforms"]["x"]["configured"] is False
    assert st["llm"]["provider"] is None
    assert st["auto_reply"]["mode"] == "auto" and st["auto_reply"]["source"] == "env"
    assert st["kill_switch"]["active"] is False
    assert st["live_gate"]["dry_run"] is True and st["live_gate"]["enable_live"] is False
    assert st["x_budget"]["daily_budget_usd"] == 50.0 and st["x_budget"]["spent_today_usd"] == 0.0
    assert st["x_budget"]["unit_costs_usd"]["dm_receive"] == 0.010
    assert st["reply_speed"]["line"]["min_s"] == 1.5 and st["reply_speed"]["line"]["max_s"] == 8.0
    assert st["reply_speed"]["x"]["min_s"] == 5.0 and st["reply_speed"]["x"]["max_s"] == 25.0
    assert st["counts"]["conversations"] == 3 and st["counts"]["messages"] == 6
    assert st["counts"]["open_escalations"] == 1 and st["counts"]["sample_messages"] == 6
    assert st["is_sample"] is True
    # 적극 세일즈 기본 — 연속 상한·일일 상한·쿨다운 모두 0(무제한/없음)
    assert st["guard_limits"]["max_consecutive_auto_replies"] == 0
    assert st["guard_limits"]["max_auto_replies_per_user_per_day"] == 0
    assert st["guard_limits"]["cooldown_sec"] == 0


def test_sample_conversations_and_history(settings, session):
    with session() as conn:
        lst = engine.list_conversations(conn, settings)
        assert lst["count"] == 3 and all(c["is_sample"] for c in lst["conversations"])
        ids = {c["conversation_id"] for c in lst["conversations"]}
        assert ids == {"line:Uline_sample_001", "x:mention:1900000000000000101", "line:Uline_sample_002"}

        hist = engine.get_conversation_history(conn, settings, conversation_id="line:Uline_sample_001")
        assert hist["ok"] is True and hist["message_count"] == 2 and hist["is_sample"] is True
        assert hist["messages"][0]["direction"] == "in" and hist["messages"][0]["text"] == "운영시간이 언제인가요?"
        assert hist["messages"][1]["direction"] == "out" and hist["messages"][1]["matched_faq_id"] == "faq-hours"
        assert hist["messages"][1]["delay_s"] == 2.412 and hist["messages"][1]["is_sample"] is True

        # platform+user_id 로 최신 대화 찾기
        hist2 = engine.get_conversation_history(conn, settings, platform="line", user_id="Uline_sample_002")
        assert hist2["conversation"]["conversation_id"] == "line:Uline_sample_002"
        assert hist2["escalations"][0]["escalation_id"] == "esc-sample-001" and hist2["escalations"][0]["status"] == "open"

        # 목록 필터
        assert engine.list_conversations(conn, settings, platform="x")["count"] == 1
        assert engine.list_conversations(conn, settings, status="escalated")["count"] == 1
        assert engine.list_conversations(conn, settings, include_sample=False)["count"] == 0

        missing = engine.get_conversation_history(conn, settings, conversation_id="line:nope")
        assert missing["ok"] is False and missing["error"] == "ConversationNotFound"
        invalid = engine.get_conversation_history(conn, settings)
        assert invalid["ok"] is False and invalid["error"] == "InvalidArgument"


# ---------------------------------------------------------------------------
# 드라이런 자동응답
# ---------------------------------------------------------------------------
def test_process_faq_event_dry_run(settings, session):
    with session() as conn:
        r = engine.process_incoming_event(conn, settings, line_event("evt-1", "Utest_001", "운영시간이 언제인가요?", user_name="테스터"))
        assert r["ok"] is True and r["action"] == "dry_run" and r["reason"].startswith("FAQ")
        assert r["conversation_id"] == "line:Utest_001"
        assert r["is_sample"] is False
        reply = r["reply"]
        assert reply["source"] == "faq" and reply["faq_id"] == "faq-hours" and reply["status"] == "dry_run" and reply["dry_run"] is True
        assert "운영시간은 평일 09:00~18:00" in reply["text"]
        # charming 톤 예시가 자연스럽게 반영(앞/뒤 멘트)
        assert any(reply["text"].startswith(p) for p in persona_mod.TONE_PRESETS["charming"]["faq_prefix_options"])
        assert any(s in reply["text"] for s in persona_mod.TONE_PRESETS["charming"]["faq_suffix_options"])
        # 랜덤 지연: LINE [1.5, 8.0] 범위 안 + 결과에 반영
        assert 1.5 <= r["scheduled_delay_s"] <= 8.0 and r["delay_s"] == r["scheduled_delay_s"]
        assert r["delay"]["min_s"] == 1.5 and r["delay"]["max_s"] == 8.0 and r["delay"]["source"] == "random"
        assert r["delay"]["use_push_fallback"] is False and r["delay"]["channel_hint"] == "reply_token"
        assert r["reply_speed"]["platform"] == "line" and r["reply_speed"]["min_s"] == 1.5
        assert r["send"]["status"] == "dry_run" and r["send"]["gate"]["live"] is False
        assert any("TALKBRIDGE_ENABLE_LIVE=0" in x for x in r["send"]["gate"]["reasons"])

        # 저장 상태 확인
        conv = db.get_conversation(conn, "line:Utest_001")
        assert conv is not None and conv["user_name"] == "테스터" and conv["consecutive_auto_replies"] == 1
        msgs = db.list_messages(conn, "line:Utest_001")
        assert len(msgs) == 2
        assert msgs[0]["direction"] == "in" and msgs[0]["status"] == "received" and msgs[0]["external_id"] == "evt-1"
        assert msgs[1]["direction"] == "out" and msgs[1]["status"] == "dry_run" and msgs[1]["scheduled_delay_s"] == r["scheduled_delay_s"]
        assert msgs[1]["delay_s"] == r["scheduled_delay_s"]

        # 같은 이벤트 중복 → 무시
        dup = engine.process_incoming_event(conn, settings, line_event("evt-1", "Utest_001", "운영시간이 언제인가요?"))
        assert dup["action"] == "ignored" and dup["reason"] == "duplicate_event"
        # 봇 자기 메시지 무시
        selfm = engine.process_incoming_event(conn, settings, {"platform": "x", "event_id": "self-1", "event_type": "mention", "user_id": "x_bot_1", "text": "내 메시지", "is_self": True})
        assert selfm["action"] == "ignored" and selfm["reason"] == "self_message"
        # 비텍스트 무시
        img = engine.process_incoming_event(conn, settings, {"platform": "line", "event_id": "img-1", "event_type": "message", "user_id": "Utest_001", "text": "", "is_text": False})
        assert img["action"] == "ignored" and img["reason"] == "non_text_message"
        # 지원하지 않는 플랫폼
        bad = engine.process_incoming_event(conn, settings, {"platform": "kakao", "event_id": "k1", "text": "hi"})
        assert bad["ok"] is False and bad["error"] == "UnsupportedPlatform"


def test_follow_greeting_dry_run(settings, session):
    with session() as conn:
        r = engine.process_incoming_event(conn, settings, {"platform": "line", "event_id": "follow-1", "event_type": "follow", "user_id": "Ufollow_1", "text": "", "reply_token": "rt-f"})
        assert r["action"] == "dry_run" and r["reason"] == "follow_greeting"
        assert r["reply"]["source"] == "greeting"
        assert r["reply"]["text"] == persona_mod.TONE_PRESETS["charming"]["greeting"]
        assert 1.5 <= r["scheduled_delay_s"] <= 8.0


def test_no_faq_fallback_escalates_and_template(settings, session):
    with session() as conn:
        r = engine.process_incoming_event(conn, settings, line_event("evt-nofaq", "Utest_002", "혹시 주차 가능한가요?"))
        assert r["action"] == "escalated"
        assert r["compose"]["source"] == "template"
        # 첫 발화(탐색 단계)에서는 약속을 꺼내지 않고 상대 정보를 더 묻는 단계별 템플릿이 나간다
        assert r["reply"]["source"] == "template"
        assert r["conversation_stage"]["stage"] == "explore" and r["conversation_stage"]["turn"] == 1
        assert r["reply"]["text"] in persona_mod.TONE_PRESETS["charming"]["stage_replies"]["explore"]
        assert r["escalation"]["triggers"] == ["no_faq_match"] and r["escalation"]["status"] == "open"
        conv = db.get_conversation(conn, "line:Utest_002")
        assert conv["status"] == "escalated"


def test_faq_requires_human_escalates(settings, session):
    with session() as conn:
        r = engine.process_incoming_event(conn, settings, line_event("evt-partner", "Utest_003", "제휴 협업 문의드려요"))
        assert r["action"] == "escalated"
        assert r["compose"]["source"] == "faq" and r["compose"]["faq_id"] == "faq-partnership"
        assert r["escalation"]["triggers"] == ["faq_requires_human"]
        assert "제휴·협업" in r["reply"]["text"]


# ---------------------------------------------------------------------------
# 라이브 모의 발穿越 (LINE · X)
# ---------------------------------------------------------------------------
def test_line_live_reply_and_push(monkeypatch, http_mock, session):
    set_live_env(monkeypatch)
    settings = config.get_settings()
    http_mock.add("POST", "/v2/bot/message/reply", 200, {}).add("POST", "/v2/bot/message/push", 200, {})

    with session() as conn:
        r = engine.process_incoming_event(conn, settings, line_event("evt-live-1", "Ulive_001", "배송은 며칠 걸리나요?", reply_token="reply-tok-1"))
        assert r["action"] == "replied" and r["reply"]["status"] == "auto_replied"
        assert r["reply"]["channel"] == "line_reply" and r["send"]["gate"]["live"] is True
        calls = http_mock.calls_to("/v2/bot/message/reply")
        assert len(calls) == 1
        body = http_mock.json_body(calls[0])
        assert body["replyToken"] == "reply-tok-1" and "1~2일" in body["messages"][0]["text"]
        assert calls[0]["headers"]["Authorization"] == "Bearer line-test-access-token"
        # TEST_NO_SLEEP=1 — 계산값은 남기고 실제 sleep 은 생략
        assert 1.5 <= r["scheduled_delay_s"] <= 8.0
        assert r["send"]["delay_applied"] is False
        assert r["send"]["sleep"]["skipped"] is True and r["send"]["sleep"]["reason"] == "TALKBRIDGE_TEST_NO_SLEEP=1"

        # replyToken 이 없으면 push
        r2 = engine.process_incoming_event(conn, settings, line_event("evt-live-2", "Ulive_002", "운영시간이 언제인가요?", reply_token=""))
        assert r2["action"] == "replied" and r2["reply"]["channel"] == "line_push"
        push_calls = http_mock.calls_to("/v2/bot/message/push")
        assert len(push_calls) == 1 and http_mock.json_body(push_calls[0])["to"] == "Ulive_002"

        # 긴 지연 → replyToken 안전 상한 초과 → push 폴백 (delay_override=30, safe=5)
        monkeypatch.setenv("TALKBRIDGE_LINE_REPLY_TOKEN_SAFE_MAX_S", "5")
        settings2 = config.get_settings()
        r3 = engine.process_incoming_event(conn, settings2, line_event("evt-live-3", "Ulive_003", "운영시간이 언제인가요?", reply_token="reply-tok-3"), delay_override=30)
        assert r3["delay"]["use_push_fallback"] is True and r3["delay"]["channel_hint"] == "push"
        assert r3["reply"]["channel"] == "line_push"
        assert r3["scheduled_delay_s"] == 30.0 and r3["delay"]["source"] == "override"
        push_calls = http_mock.calls_to("/v2/bot/message/push")
        assert len(push_calls) == 2 and http_mock.json_body(push_calls[1])["to"] == "Ulive_003"
        assert len(http_mock.calls_to("/v2/bot/message/reply")) == 1  # 새 reply 호출 없음


def test_x_mention_and_dm_live_records_costs(monkeypatch, http_mock, session):
    set_live_env(monkeypatch)
    settings = config.get_settings()
    http_mock.add("POST", "/2/tweets", 201, {"data": {"id": "tweet_reply_777"}})
    http_mock.add("POST", "/2/dm_conversations/with/x_u2/messages", 200, {"data": {"dm_event_id": "dm_out_1"}})

    with session() as conn:
        r = engine.process_incoming_event(conn, settings, x_mention("evt-x-1", "x_u1", "@talkbridge_bot 요금제가 어떻게 되나요?", tweet_id="500"))
        assert r["action"] == "replied" and r["reply"]["channel"] == "x_tweet_reply"
        assert r["conversation_id"] == "x:mention:500"
        assert r["reply"]["external_id"] == "tweet_reply_777"
        assert 5.0 <= r["scheduled_delay_s"] <= 25.0
        tc = http_mock.calls_to("/2/tweets")[0]
        assert tc["headers"]["Authorization"].startswith("OAuth ")  # 쓰기 = OAuth 1.0a 우선
        body = http_mock.json_body(tc)
        assert body["reply"] == {"in_reply_to_tweet_id": "500"}
        assert "4,900원" in body["text"]

        r2 = engine.process_incoming_event(conn, settings, x_dm("evt-x-2", "x_u2", "배송은 언제 되나요?"))
        assert r2["action"] == "replied" and r2["reply"]["channel"] == "x_dm"
        assert r2["conversation_id"] == "x:dm:x_u2"
        assert r2["reply"]["external_id"] == "dm_out_1"
        dc = http_mock.calls_to("/2/dm_conversations/with/x_u2/messages")[0]
        assert "1~2일" in http_mock.json_body(dc)["text"]

        # X 비용 원장: 멘션 답글 $0.010 + DM 발신 $0.015
        entries = db.list_cost_entries(conn, since_day=today_str(), platform="x")
        ops = sorted(e["operation"] for e in entries)
        assert ops == ["dm_send", "mention_reply"]
        rep = engine.get_cost_report(conn, settings, days=1)
        assert rep["today"]["total_usd"] == 0.025
        assert rep["x_budget"]["spent_today_usd"] == 0.025
        assert abs(rep["x_budget"]["remaining_today_usd"] - 49.975) < 1e-9
        assert rep["x_budget"]["utilization_pct"] is not None and 0.0 <= rep["x_budget"]["utilization_pct"] <= 0.1  # 0.025/50.00=0.05%
        by_op = {o["operation"]: o for o in rep["by_operation"]}
        assert by_op["mention_reply"]["unit_cost_usd"] == 0.010 and by_op["dm_send"]["unit_cost_usd"] == 0.015


def test_x_dry_run_records_no_cost(settings, session):
    with session() as conn:
        r = engine.process_incoming_event(conn, settings, x_mention("evt-x-dry", "x_u9", "@talkbridge_bot 가격 얼마예요?", tweet_id="900"))
        assert r["action"] == "dry_run" and r["reply"]["channel"] is None
        assert db.list_cost_entries(conn, since_day=today_str()) == []
        rep = engine.get_cost_report(conn, settings, days=1)
        assert rep["today"]["total_usd"] == 0.0 and rep["x_budget"]["spent_today_usd"] == 0.0


# ---------------------------------------------------------------------------
# 에스컬레이션 (환불·결제오류·PII·욕설)
# ---------------------------------------------------------------------------
def test_refund_escalation_ack_and_resolve(settings, session):
    with session() as conn:
        r = engine.process_incoming_event(conn, settings, line_event("evt-refund", "Uesc_001", "결제가 두 번 된 것 같아요 환불해주세요"))
        assert r["action"] == "escalated"
        assert r["escalation"]["triggers"] == ["refund", "payment_error"]
        assert r["escalation"]["status"] == "open" and r["escalation"]["priority"] == 5
        assert r["reply"]["source"] == "escalation_ack" and r["reply"]["status"] == "dry_run"
        assert r["reply"]["text"] == persona_mod.TONE_PRESETS["charming"]["escalation_ack"]
        assert r["reply"]["escalation_id"] == r["escalation"]["escalation_id"]
        assert 1.5 <= r["scheduled_delay_s"] <= 8.0
        conv = db.get_conversation(conn, "line:Uesc_001")
        assert conv["status"] == "escalated"
        in_msg = db.list_messages(conn, "line:Uesc_001")[0]
        assert in_msg["escalation_id"] == r["escalation"]["escalation_id"]

        lst = engine.list_escalations(conn, settings, status="open", platform="line")
        ids = [e["escalation_id"] for e in lst["escalations"]]
        assert r["escalation"]["escalation_id"] in ids and "esc-sample-001" in ids
        mine = next(e for e in lst["escalations"] if e["escalation_id"] == r["escalation"]["escalation_id"])
        assert "환불 요청" in mine["trigger_labels"] and mine["ack_message_id"]

        # 같은 대화에서 같은 트리거가 또 오면 열린 에스컬레이션 재사용
        r2 = engine.process_incoming_event(conn, settings, line_event("evt-refund-2", "Uesc_001", "빨리 환불해 주세요"))
        assert r2["action"] == "escalated"
        assert r2["escalation"]["escalation_id"] == r["escalation"]["escalation_id"]

        res = engine.resolve_escalation(conn, settings, r["escalation"]["escalation_id"], resolution_note="환불 처리 완료", resolved_by="김담당")
        assert res["ok"] is True and res["already_resolved"] is False
        assert res["escalation"]["status"] == "resolved" and res["escalation"]["resolution_note"] == "환불 처리 완료"
        assert res["escalation"]["resolved_by"] == "김담당"
        conv2 = db.get_conversation(conn, "line:Uesc_001")
        assert conv2["status"] == "open" and conv2["consecutive_auto_replies"] == 0

        again = engine.resolve_escalation(conn, settings, r["escalation"]["escalation_id"])
        assert again["already_resolved"] is True
        assert engine.resolve_escalation(conn, settings, "esc-nope")["ok"] is False


def test_pii_dispute_abuse_escalations_and_masking(settings, session):
    with session() as conn:
        r = engine.process_incoming_event(conn, settings, line_event("evt-pii", "Upii_001", "제 번호는 010-1234-5678, 이메일은 min@example.com 이에요."))
        assert r["action"] == "escalated" and r["escalation"]["triggers"] == ["pii"]
        assert r["guard"]["pii_masked"] is True and r["guard"]["pii_findings"]
        msgs = db.list_messages(conn, "Upii_001" if False else "line:Upii_001")
        stored = msgs[0]["text"]
        assert "010-1234-5678" not in stored and "min@example.com" not in stored
        assert "[전화번호 마스킹]" in stored and "[이메일 마스킹]" in stored
        assert msgs[0]["meta"]["pii_masked"] is True
        assert r["escalation"]["original_text"] == stored  # 에스컬레이션에도 마스킹본만

        d = engine.process_incoming_event(conn, settings, line_event("evt-dispute", "Udisp_001", "소비자원에 신고하고 변호사 상담하겠습니다"))
        assert d["action"] == "escalated" and "dispute" in d["escalation"]["triggers"]

        a = engine.process_incoming_event(conn, settings, line_event("evt-abuse", "Uabuse_001", "ㅅㅂ 뭐 이딴 앱이 다 있어"))
        assert a["action"] == "escalated" and "abuse" in a["escalation"]["triggers"]
        stored_abuse = db.list_messages(conn, "line:Uabuse_001")[0]["text"]
        assert "ㅅㅂ" not in stored_abuse and "***" in stored_abuse

        # 커스텀 금칙어(페르소나) → banned_word 트리거
        engine.configure_persona(conn, settings, banned_words=["경쟁사", "불법"])
        b = engine.process_incoming_event(conn, settings, line_event("evt-banned", "Ubanned_001", "경쟁사보다 나은가요?"))
        assert b["action"] == "escalated" and "banned_word" in b["escalation"]["triggers"]
        assert "경쟁사" not in db.list_messages(conn, "line:Ubanned_001")[0]["text"]


def test_unanswered_streak_escalation(monkeypatch, session):
    monkeypatch.setenv("TALKBRIDGE_ESCALATION_ACK_ENABLED", "0")
    settings = config.get_settings()
    with session() as conn:
        r1 = engine.process_incoming_event(conn, settings, line_event("evt-u1", "Uunans_001", "환불해주세요"))
        assert r1["action"] == "escalated" and r1.get("reply") is None
        r2 = engine.process_incoming_event(conn, settings, line_event("evt-u2", "Uunans_001", "환불 언제 되나요"))
        assert r2["action"] == "escalated" and r2["reason"] == "escalation_triggers"
        r3 = engine.process_incoming_event(conn, settings, line_event("evt-u3", "Uunans_001", "계속 기다리는 중입니다"))
        assert r3["action"] == "escalated" and r3["reason"] == "unanswered_streak"
        assert r3["escalation"]["triggers"] == ["unanswered_streak"]
        assert r3["unanswered_count"] == 3


# ---------------------------------------------------------------------------
# 루프 가드 · 킬 스위치 · 모드 · X 예산
# ---------------------------------------------------------------------------
def test_loop_guard_consecutive_cap(monkeypatch, session):
    # 기본은 무제한(0) — 원할 때만 환경변수로 조인다
    monkeypatch.setenv("TALKBRIDGE_MAX_CONSECUTIVE_AUTO_REPLIES", "3")
    settings = config.get_settings()
    with session() as conn:
        for i in range(3):
            r = engine.process_incoming_event(conn, settings, line_event(f"evt-cap-{i}", "Ucap_001", "운영시간이 언제인가요?"))
            assert r["action"] == "dry_run", i
        conv = db.get_conversation(conn, "line:Ucap_001")
        assert conv["consecutive_auto_replies"] == 3
        r4 = engine.process_incoming_event(conn, settings, line_event("evt-cap-3", "Ucap_001", "운영시간이 언제인가요?"))
        assert r4["action"] == "escalated" and r4["reason"] == "consecutive_auto_reply_limit"
        assert r4["escalation"]["triggers"] == ["consecutive_limit"]
        assert "reply" not in r4  # 자동응답 없이 에스컬레이션만
        # 운영자가 답장하면 카운터 초기화 → 다시 자동응답 가능
        sent = engine.send_reply(conn, settings, "line:Ucap_001", "제가 이어서 도와드릴게요!")
        assert sent["ok"] is True and sent["action"] == "dry_run"
        conv2 = db.get_conversation(conn, "line:Ucap_001")
        assert conv2["consecutive_auto_replies"] == 0
        r5 = engine.process_incoming_event(conn, settings, line_event("evt-cap-4", "Ucap_001", "운영시간이 언제인가요?"))
        assert r5["action"] == "dry_run"


def test_loop_guard_cooldown(monkeypatch, session):
    monkeypatch.setenv("TALKBRIDGE_COOLDOWN_SEC", "20")
    settings = config.get_settings()
    with session() as conn:
        r1 = engine.process_incoming_event(conn, settings, line_event("evt-cd-1", "Ucd_001", "운영시간이 언제인가요?"))
        assert r1["action"] == "dry_run"
        r2 = engine.process_incoming_event(conn, settings, line_event("evt-cd-2", "Ucd_001", "가격이 얼마인가요?"))
        assert r2["action"] == "skipped" and r2["reason"] == "cooldown"
        assert r2["cooldown"]["blocked"] is True and r2["cooldown"]["cooldown_sec"] == 20
        msgs = db.list_messages(conn, "line:Ucd_001")
        assert [m["status"] for m in msgs] == ["received", "dry_run", "skipped_cooldown"]
        # 다른 사용자는 영향 없음
        r3 = engine.process_incoming_event(conn, settings, line_event("evt-cd-3", "Ucd_002", "운영시간이 언제인가요?"))
        assert r3["action"] == "dry_run"


def test_loop_guard_daily_user_cap(monkeypatch, session):
    monkeypatch.setenv("TALKBRIDGE_MAX_AUTO_REPLIES_PER_USER_PER_DAY", "2")
    monkeypatch.setenv("TALKBRIDGE_MAX_CONSECUTIVE_AUTO_REPLIES", "10")
    settings = config.get_settings()
    with session() as conn:
        # LINE 은 스레드=사용자라 카운터를 초기화시키려 중간에 운영자 답장을 넣어가며 일일 한도만 본다
        for i in range(2):
            r = engine.process_incoming_event(conn, settings, line_event(f"evt-daily-{i}", "Udaily_001", "운영시간이 언제인가요?"))
            assert r["action"] == "dry_run", i
            engine.send_reply(conn, settings, "line:Udaily_001", "이어서 안내드릴게요")
        r3 = engine.process_incoming_event(conn, settings, line_event("evt-daily-2", "Udaily_001", "운영시간이 언제인가요?"))
        assert r3["action"] == "escalated" and r3["reason"] == "daily_auto_reply_limit"
        assert r3["escalation"]["triggers"] == ["daily_limit"]
        # 다른 사용자는 계속 가능
        other = engine.process_incoming_event(conn, settings, line_event("evt-daily-3", "Udaily_002", "운영시간이 언제인가요?"))
        assert other["action"] == "dry_run"


def test_kill_switch_env_stopfile_and_tool(monkeypatch, settings, session):
    with session() as conn:
        res = engine.set_kill_switch(conn, settings, enabled=True, reason="점검")
        assert res["ok"] is True and res["kill_switch"]["active"] is True and res["kill_switch"]["enabled_db"] is True
        r = engine.process_incoming_event(conn, settings, line_event("evt-kill-1", "Ukill_001", "운영시간이 언제인가요?"))
        assert r["action"] == "blocked" and r["reason"] == "kill_switch"
        assert r["kill_switch_reasons"]
        msgs = db.list_messages(conn, "line:Ukill_001")
        assert len(msgs) == 1 and msgs[0]["status"] == "blocked_kill_switch"

        off = engine.set_kill_switch(conn, settings, enabled=False)
        assert off["kill_switch"]["active"] is False
        r2 = engine.process_incoming_event(conn, settings, line_event("evt-kill-2", "Ukill_001", "운영시간이 언제인가요?"))
        assert r2["action"] == "dry_run"

    # 환경변수 킬 스위치
    monkeypatch.setenv("TALKBRIDGE_KILL_SWITCH", "1")
    s_env = config.get_settings()
    with session() as conn:
        r3 = engine.process_incoming_event(conn, s_env, line_event("evt-kill-3", "Ukill_002", "운영시간이 언제인가요?"))
        assert r3["action"] == "blocked" and any("TALKBRIDGE_KILL_SWITCH=1" in x for x in r3["kill_switch_reasons"])
    monkeypatch.delenv("TALKBRIDGE_KILL_SWITCH")

    # STOP 파일
    stop = settings.stop_file
    stop.parent.mkdir(parents=True, exist_ok=True)
    stop.write_text("STOP", encoding="utf-8")
    s_stop = config.get_settings()
    with session() as conn:
        r4 = engine.process_incoming_event(conn, s_stop, line_event("evt-kill-4", "Ukill_003", "운영시간이 언제인가요?"))
        assert r4["action"] == "blocked" and any("STOP 파일" in x for x in r4["kill_switch_reasons"])
    stop.unlink()


def test_auto_reply_mode_off_and_on(settings, session):
    with session() as conn:
        off = engine.set_auto_reply_mode(conn, settings, mode="off", reason="야간 점검")
        assert off["ok"] is True and off["mode"] == "off" and off["previous_mode"] == "auto"
        r = engine.process_incoming_event(conn, settings, line_event("evt-off-1", "Umode_001", "운영시간이 언제인가요?"))
        assert r["action"] == "skipped" and r["reason"] == "auto_reply_mode_off"
        assert db.list_messages(conn, "line:Umode_001")[0]["status"] == "skipped_auto_off"
        assert db.list_messages(conn, "line:Umode_001")[0]["text"] == "운영시간이 언제인가요?"  # 수신 저장은 함
        on = engine.set_auto_reply_mode(conn, settings, mode="auto", reason="재개")
        assert on["mode"] == "auto"
        r2 = engine.process_incoming_event(conn, settings, line_event("evt-off-2", "Umode_001", "운영시간이 언제인가요?"))
        assert r2["action"] == "dry_run"
        bad = engine.set_auto_reply_mode(conn, settings, mode="half")
        assert bad["ok"] is False and bad["error"] == "InvalidMode"


def test_x_daily_budget_cap_blocks_send(monkeypatch, http_mock, session):
    monkeypatch.setenv("TALKBRIDGE_X_DAILY_BUDGET_USD", "0.02")
    set_live_env(monkeypatch)
    settings = config.get_settings()
    assert settings.x_daily_budget_usd == 0.02
    with session() as conn:
        # 오늘 이미 $0.015 사용 → DM 발신 $0.015 더하면 $0.03 > $0.02 → 차단 + 에스컬레이션
        db.insert_cost(conn, "x", "dm_receive", units=1, unit_cost_usd=0.015, amount_usd=0.015)
        spent = db.cost_spent_on_day(conn, "x")
        assert spent == 0.015
        r = engine.process_incoming_event(conn, settings, x_dm("evt-bud-1", "x_bud_1", "운영시간이 언제인가요?"))
        assert r["action"] == "escalated" and r["reason"] == "x_daily_budget_exceeded"
        assert r["escalation"]["triggers"] == ["x_budget_cap"]
        assert r["budget"]["allowed"] is False and r["budget"]["would_spend_usd"] == 0.015
        assert r["budget"]["spent_today_usd"] == 0.015 and r["budget"]["daily_budget_usd"] == 0.02
        assert db.list_messages(conn, "x:dm:x_bud_1")[0]["status"] == "blocked_budget"
        assert http_mock.calls_to("/2/dm_conversations") == []  # 실 발신 없음

        # 멘션 답글 $0.010 도 초과 (0.015+0.010=0.025 > 0.02)
        r2 = engine.process_incoming_event(conn, settings, x_mention("evt-bud-2", "x_bud_2", "요금제가 어떻게 되나요?", tweet_id="700"))
        assert r2["action"] == "escalated" and r2["reason"] == "x_daily_budget_exceeded"
        assert http_mock.calls_to("/2/tweets") == []

        # 예산을 늘리면 통과
        monkeypatch.setenv("TALKBRIDGE_X_DAILY_BUDGET_USD", "0.10")
        http_mock.add("POST", "/2/tweets", 201, {"data": {"id": "ok_tweet"}})
        s2 = config.get_settings()
        r3 = engine.process_incoming_event(conn, s2, x_mention("evt-bud-3", "x_bud_3", "요금제가 어떻게 되나요?", tweet_id="701"))
        assert r3["action"] == "replied" and r3["reply"]["channel"] == "x_tweet_reply"


def test_simulate_reply_is_pure_and_reflects_tone_and_delay(monkeypatch, settings, session):
    with session() as conn:
        sim = engine.simulate_reply(conn, settings, platform="line", text="운영시간이 언제인가요?")
        assert sim["ok"] is True and sim["simulated"] is True and sim["decision"] == "auto_reply"
        assert sim["reply_source"] == "faq" and sim["faq_id"] == "faq-hours"
        assert any(sim["reply_text"].startswith(p) for p in persona_mod.TONE_PRESETS["charming"]["faq_prefix_options"])
        assert 1.5 <= sim["delay_s"] <= 8.0 and sim["scheduled_delay_s"] == sim["delay_s"]
        assert sim["delay_profile"]["min_s"] == 1.5 and sim["delay_profile"]["max_s"] == 8.0
        assert sim["reply_speed"] == sim["delay_profile"]
        assert sim["would_escalate"] is False and sim["tone_preset"] == "charming"

        sim_x = engine.simulate_reply(conn, settings, platform="x", text="가격이 얼마인가요?")
        assert 5.0 <= sim_x["delay_s"] <= 25.0 and sim_x["faq_id"] == "faq-price"

        sim_refund = engine.simulate_reply(conn, settings, platform="line", text="환불해 주세요")
        assert sim_refund["decision"] == "escalate" and sim_refund["would_escalate"] is True
        assert "refund" in sim_refund["escalation_triggers"]
        assert sim_refund["reply_source"] == "escalation_ack"
        assert sim_refund["reply_text"] == persona_mod.TONE_PRESETS["charming"]["escalation_ack"]

        sim_pii = engine.simulate_reply(conn, settings, platform="line", text="전화 010-1111-2222 로 연락주세요")
        assert sim_pii["input"]["pii_masked"] is True and "010-1111-2222" not in sim_pii["input"]["masked_text"]
        assert "pii" in sim_pii["escalation_triggers"]

        sim_nofaq = engine.simulate_reply(conn, settings, platform="line", text="주차 되나요?")
        assert sim_nofaq["decision"] == "escalate" and sim_nofaq["reply_source"] == "template"
        assert sim_nofaq["conversation_stage"]["stage"] == "explore"
        assert sim_nofaq["reply_text"] in persona_mod.TONE_PRESETS["charming"]["stage_replies"]["explore"]

        # override 지연 0
        sim0 = engine.simulate_reply(conn, settings, platform="line", text="운영시간이 언제인가요?", delay_override=0)
        assert sim0["delay_s"] == 0.0 and sim0["delay"]["source"] == "override"

        # friendly 톤으로 바꾸면 장식 없는 상담 말투
        engine.configure_persona(conn, settings, persona_id="line", tone_preset="friendly")
        before = db.get_counts(conn)
        sim_f = engine.simulate_reply(conn, settings, platform="line", text="운영시간이 언제인가요?")
        assert sim_f["tone_preset"] == "friendly"
        assert sim_f["reply_text"] == sim_f["reply_text"].strip() and not any(sim_f["reply_text"].startswith(p) for p in persona_mod.TONE_PRESETS["charming"]["faq_prefix_options"])
        assert "운영시간은 평일 09:00~18:00" in sim_f["reply_text"]
        sim_f_fallback = engine.simulate_reply(conn, settings, platform="line", text="주차 되나요?")
        assert sim_f_fallback["conversation_stage"]["stage"] == "explore"
        assert sim_f_fallback["reply_text"] in persona_mod.TONE_PRESETS["friendly"]["stage_replies"]["explore"]
        # x 는 여전히 charming
        sim_xc = engine.simulate_reply(conn, settings, platform="x", text="운영시간이 언제인가요?")
        assert sim_xc["tone_preset"] == "charming"

        after = db.get_counts(conn)
        assert after == before  # DB 무변경(순수 시뮬레이션)

        missing = engine.simulate_reply(conn, settings, platform="line", text="hi", conversation_id="line:nope")
        assert missing["ok"] is False and missing["error"] == "ConversationNotFound"
        bad = engine.simulate_reply(conn, settings, platform="kakao", text="hi")
        assert bad["ok"] is False and bad["error"] == "InvalidPlatform"


def test_simulate_reply_loop_guard_preview(monkeypatch, session):
    monkeypatch.setenv("TALKBRIDGE_COOLDOWN_SEC", "20")
    settings = config.get_settings()
    with session() as conn:
        r = engine.process_incoming_event(conn, settings, line_event("evt-sim-cd", "Usim_001", "운영시간이 언제인가요?"))
        assert r["action"] == "dry_run"
        sim = engine.simulate_reply(conn, settings, platform="line", text="가격이 얼마예요?", conversation_id="line:Usim_001")
        assert sim["decision"] == "skip_cooldown"
        assert sim["loop_guard"]["cooldown_blocked"] is True
        assert sim["loop_guard"]["consecutive_auto_replies"] == 1

    # 연속 상한 미리보기
    monkeypatch.setenv("TALKBRIDGE_MAX_CONSECUTIVE_AUTO_REPLIES", "1")
    monkeypatch.setenv("TALKBRIDGE_COOLDOWN_SEC", "0")
    s2 = config.get_settings()
    with session() as conn:
        r = engine.process_incoming_event(conn, s2, {"platform": "line", "event_id": "sim-cap-1", "event_type": "message", "user_id": "Usim_002", "text": "운영시간이 언제인가요?"})
        assert r["action"] == "dry_run"
        sim = engine.simulate_reply(conn, s2, platform="line", text="가격이 얼마예요?", conversation_id="line:Usim_002")
        assert sim["decision"] == "escalate" and sim["loop_guard"]["consecutive_exceeded"] is True
        assert "consecutive_limit" in sim["escalation_triggers"]


# ---------------------------------------------------------------------------
# 운영자 답장 · 비용 리포트 · 진단 · 이벤트 입력 형태
# ---------------------------------------------------------------------------
def test_send_reply_operator_dry_and_live(monkeypatch, http_mock, session):
    with session() as conn:
        engine.process_incoming_event(conn, settings := config.get_settings(), line_event("evt-op-1", "Uop_001", "운영시간이 언제인가요?"))
        res = engine.send_reply(conn, settings, "line:Uop_001", "안녕하세요! 담당자입니다. 운영시간은 평일 9~18시예요 😊")
        assert res["ok"] is True and res["role"] == "operator" and res["action"] == "dry_run"
        assert 1.5 <= res["delay_s"] <= 8.0 and res["delay"]["min_s"] == 1.5
        assert res["reply_speed"]["platform"] == "line"
        msgs = db.list_messages(conn, "line:Uop_001")
        assert msgs[-1]["role"] == "operator" and msgs[-1]["status"] == "dry_run"
        assert db.get_conversation(conn, "line:Uop_001")["consecutive_auto_replies"] == 0
        assert engine.send_reply(conn, settings, "line:Uop_001", "x" * 10, delay_override=2.5)["delay_s"] == 2.5
        assert engine.send_reply(conn, settings, "line:nope", "hi")["ok"] is False
        assert engine.send_reply(conn, settings, "line:Uop_001", "   ")["ok"] is False

    # 라이브: LINE 은 push 로 발송
    set_live_env(monkeypatch)
    s_live = config.get_settings()
    http_mock.add("POST", "/v2/bot/message/push", 200, {})
    with session() as conn:
        res_live = engine.send_reply(conn, s_live, "line:Uop_001", "라이브 operator 답장입니다")
        assert res_live["action"] == "replied" and res_live["reply"]["channel"] == "line_push"
        push = http_mock.calls_to("/v2/bot/message/push")[-1]
        assert http_mock.json_body(push)["to"] == "Uop_001"
        assert res_live["send"]["delay_applied"] is False  # apply_delay=False 기본 — 결과에 지연만 기록

        # X 멘션 대화에 operator 답장 → 마지막 tweet_id 로 답글
        http_mock.add("POST", "/2/tweets", 201, {"data": {"id": "op_reply_1"}})
        engine.process_incoming_event(conn, s_live, x_mention("evt-op-x1", "x_op_1", "@talkbridge_bot 요금제가 어떻게 되나요?", tweet_id="811", thread_id="810"))
        res_x = engine.send_reply(conn, s_live, "x:mention:810", "담당자가 직접 답변드릴게요!")
        assert res_x["action"] == "replied" and res_x["reply"]["channel"] == "x_tweet_reply"
        tc = http_mock.calls_to("/2/tweets")[-1]
        assert http_mock.json_body(tc)["reply"] == {"in_reply_to_tweet_id": "811"}
        assert 5.0 <= res_x["delay_s"] <= 25.0


def test_get_cost_report_aggregates(settings, session):
    with session() as conn:
        db.insert_cost(conn, "x", "mention_reply", units=2, unit_cost_usd=0.010, amount_usd=0.020)
        db.insert_cost(conn, "x", "dm_send", units=1, unit_cost_usd=0.015, amount_usd=0.015)
        db.insert_cost(conn, "x", "dm_receive", units=3, unit_cost_usd=0.010, amount_usd=0.030)
        rep = engine.get_cost_report(conn, settings, days=7, detailed=True)
        assert rep["ok"] is True and rep["is_estimate"] is True
        assert rep["total_usd"] == 0.065 and rep["today"]["total_usd"] == 0.065
        assert rep["x_budget"]["spent_today_usd"] == 0.065
        assert abs(rep["x_budget"]["remaining_today_usd"] - 49.935) < 1e-9
        assert rep["x_budget"]["utilization_pct"] is not None and 0.0 <= rep["x_budget"]["utilization_pct"] <= 0.2  # 0.065/50.00=0.13%
        assert rep["x_budget"]["cap_hit"] is False
        by_op = {o["operation"]: o for o in rep["by_operation"]}
        assert by_op["mention_reply"]["units"] == 2 and by_op["mention_reply"]["amount_usd"] == 0.02 and by_op["mention_reply"]["count"] == 1
        assert by_op["dm_receive"]["units"] == 3 and by_op["dm_receive"]["amount_usd"] == 0.03
        assert len(rep["entries"]) == 3
        assert rep["by_day"][0]["day"] == today_str() and rep["by_day"][0]["total_usd"] == 0.065
        assert rep["unit_costs_usd"]["dm_send"] == 0.015
        # detailed=False 면 entries 생략
        assert "entries" not in engine.get_cost_report(conn, settings, days=7)


def test_get_talkbridge_status(settings, session):
    with session() as conn:
        st = engine.get_talkbridge_status(conn, settings)
        assert st["ok"] is True and st["server"] == "talkbridge-mcp"
        assert st["settings"]["guard"]["enable_live"] is False
        assert "auth_token" not in json.dumps(st)
        assert st["counts"]["conversations"] == 3
        assert len(st["recent_conversations"]) >= 1
        assert st["personas"][0]["persona_id"] == "default"
        assert st["personas"][0]["tone_preset"] == "charming"
        assert st["auto_reply"]["mode"] == "auto"
        assert st["reply_speed"]["line"]["min_s"] == 1.5
        no_recent = engine.get_talkbridge_status(conn, settings, include_recent=False)
        assert "recent_conversations" not in no_recent


def test_process_event_input_accepts_line_and_x_shapes(sample_events, settings, session):
    with session() as conn:
        res = engine.process_event_input(conn, settings, sample_events["line"])
        assert res["ok"] is True and res["count"] == 6
        acts = res["summary"]["actions"]
        assert acts.get("dry_run") == 2 and acts.get("escalated") == 4
        assert res["summary"]["replies"] == 6  # 2 자동응답 + 4 에스컬레이션 안내(ack)
        for r in res["results"]:
            assert r["is_sample"] is True
            assert 1.5 <= r["scheduled_delay_s"] <= 8.0
        # 같은 웹훅 재전송 → 전부 중복 무시
        again = engine.process_event_input(conn, settings, sample_events["line"])
        assert again["count"] == 6 and all(r["action"] == "ignored" and r["reason"] == "duplicate_event" for r in again["results"])

        xres = engine.process_event_input(conn, settings, sample_events["x"])
        assert xres["count"] == 4
        xacts = xres["summary"]["actions"]
        assert xacts.get("dry_run") == 2 and xacts.get("escalated") == 2
        for r in xres["results"]:
            assert r["is_sample"] is True and r["platform"] == "x"
            assert 5.0 <= r["scheduled_delay_s"] <= 25.0

        # 단일 정규화 이벤트 (JSON 문자열)
        single = engine.process_event_input(conn, settings, json.dumps(line_event("evt-json-1", "Ujson_001", "운영시간이 언제인가요?")))
        assert single["count"] == 1 and single["results"][0]["action"] == "dry_run"

        # 목록
        multi = engine.process_event_input(conn, settings, [line_event("evt-list-1", "Ulist_001", "운영시간이 언제인가요?"), line_event("evt-list-2", "Ulist_002", "요금이 얼마인가요?")])
        assert multi["count"] == 2 and multi["summary"]["actions"] == {"dry_run": 2}

        # LINE 원본 이벤트 1건(events 없이 source 포함)
        raw = engine.process_event_input(conn, settings, {"type": "message", "source": {"type": "user", "userId": "Uraw_001"}, "replyToken": "rt-raw", "message": {"id": "m-raw-1", "type": "text", "text": "운영시간이 언제인가요?"}, "timestamp": 1797667900000, "webhookEventId": "raw-1"})
        assert raw["count"] == 1 and raw["results"][0]["action"] == "dry_run"

        # 알 수 없는 형식 → ValueError → _run 에서 오류 응답
        import pytest

        with pytest.raises(ValueError):
            engine.process_event_input(conn, settings, {"foo": "bar"})


# ---------------------------------------------------------------------------
# 적극 세일즈 모드 기본값 · 말투 복제(Style Clone)
# ---------------------------------------------------------------------------
STYLE_SAMPLES = """안녕하세요! 오늘 날씨 진짜 좋네요ㅋㅋ
저는 커피 좋아해요 ㅋㅋ
이번 주말에 시간 돼요?
ㅎㅎ 그럼 이따 연락 주세요~~
아 맞다 내일 약속 몇 시였죠?
진짜 궁금한 거 있으면 편하게 물어보세요 ㅋㅋ
그니까요 저도 그렇게 생각해요
오늘도 좋은 하루 보내세요 ㅋㅋ"""


def test_aggressive_defaults_unlimited_loop_guard(monkeypatch, http_mock, session):
    """기본값 — 연속 상한·일일 상한·쿨다운 없음(0=무제한), 같은 사용자에게 5번 연속 자동응답."""
    settings = config.get_settings()
    assert settings.max_consecutive_auto_replies == 0
    assert settings.max_auto_replies_per_user_per_day == 0
    assert settings.cooldown_sec == 0
    assert settings.x_daily_budget_usd == 50.0
    with session() as conn:
        for i in range(5):
            r = engine.process_incoming_event(conn, settings, line_event(f"evt-unlim-{i}", "Uunlim_001", "운영시간이 언제인가요?"))
            assert r["action"] == "dry_run", i
        conv = db.get_conversation(conn, "line:Uunlim_001")
        assert conv["consecutive_auto_replies"] == 5
        assert engine.list_escalations(conn, settings, status="all", platform="line")["count"] == 1  # 시드 샘플만


def test_guard_env_aliases_bot_replies_and_cooldown_s(monkeypatch):
    monkeypatch.delenv("TALKBRIDGE_COOLDOWN_SEC", raising=False)  # conftest 기본값 제거
    monkeypatch.setenv("TALKBRIDGE_MAX_CONSECUTIVE_BOT_REPLIES", "2")
    monkeypatch.setenv("TALKBRIDGE_COOLDOWN_S", "15")
    s = config.get_settings()
    assert s.max_consecutive_auto_replies == 2 and s.cooldown_sec == 15
    # 기존 이름이 있으면 기존 이름이 우선
    monkeypatch.setenv("TALKBRIDGE_MAX_CONSECUTIVE_AUTO_REPLIES", "7")
    monkeypatch.setenv("TALKBRIDGE_COOLDOWN_SEC", "3")
    s2 = config.get_settings()
    assert s2.max_consecutive_auto_replies == 7 and s2.cooldown_sec == 3


def test_x_budget_zero_is_unlimited(monkeypatch, http_mock, session):
    monkeypatch.setenv("TALKBRIDGE_X_DAILY_BUDGET_USD", "0")
    set_live_env(monkeypatch)
    settings = config.get_settings()
    assert settings.x_daily_budget_usd == 0.0
    http_mock.add("POST", "/2/dm_conversations/with/x_unlim/messages", 200, {"data": {"dm_event_id": "dm_u1"}})
    with session() as conn:
        db.insert_cost(conn, "x", "dm_receive", units=1, unit_cost_usd=999.0, amount_usd=999.0)
        bud = engine._x_budget_check(conn, settings, "dm_send")
        assert bud["allowed"] is True and bud["unlimited"] is True and bud["remaining_today_usd"] is None
        r = engine.process_incoming_event(conn, settings, x_dm("evt-bud-zero", "x_unlim", "운영시간이 언제인가요?"))
        assert r["action"] == "replied" and r["reply"]["channel"] == "x_dm"
        st = engine.get_status(conn, settings)
        assert st["x_budget"]["unlimited"] is True and st["x_budget"]["remaining_today_usd"] is None and st["x_budget"]["cap_hit"] is False
        rep = engine.get_cost_report(conn, settings, days=1)
        assert rep["x_budget"]["unlimited"] is True and rep["x_budget"]["remaining_today_usd"] is None


def test_charming_decline_followup_then_second_decline_backs_off(settings, session):
    """적극 세일즈 — 첫 망설임·거절에는 대안 날짜·장소를 제시하며 밀당, 두 번째 거절에는 매너 있게 물러난다."""
    with session() as conn:
        goal = engine.set_appointment_goal(conn, settings, platform="line", user_id="Ufollow_001", title="카페 미팅", date="2026-12-24", time_start="15:00", duration_minutes=60, location="스타벅스")
        appt_id = goal["appointment"]["appointment_id"]
        cid = "line:Ufollow_001"

        r1 = engine.process_incoming_event(conn, settings, line_event("evt-fl-1", "Ufollow_001", "그날은 어려워요. 다른 시간으로 해주세요"))
        assert r1["action"] == "appointment_declined_followup" and r1["reason"] == "appointment_goal_declined_alternative_offered"
        text = r1["reply"]["text"]
        assert "12월 25일 (금)" in text and "12월 27일 (일)" in text  # 12/24 기준 +1일, +3일 대안
        assert "스타벅스 말고 다른 곳도 괜찮아요" in text and "어떤 날이 좋으세요" in text
        assert r1["reply"]["source"] == "appointment_declined_followup" and r1["reply"]["status"] == "dry_run"
        assert r1["acceptance"]["soft_decline"] is True and r1["acceptance"]["opt_out"] is False
        appt = db.get_appointment(conn, appt_id)
        assert appt["status"] == "proposed" and appt["meta"]["decline_followups"] == 1

        # sim 미리보기 — 대안을 아직 안 쓴 새 약속에서는 첫 거절에 followup 예고
        engine.set_appointment_goal(conn, settings, platform="line", user_id="Usim_goal", title="미팅", date="2026-12-24", time_start="15:00", location="스타벅스")
        sim = engine.simulate_reply(conn, settings, platform="line", text="그날은 어려워요", conversation_id="line:Usim_goal")
        assert sim["decision"] == "appointment_decline_followup" and sim["would_decline_followup"] is True
        assert "12월 25일 (금)" in sim["reply_text"]
        # 이미 대안 1회 제시된 대화 → followup 아님
        sim_done = engine.simulate_reply(conn, settings, platform="line", text="그래도 어려워요", conversation_id=cid)
        assert sim_done["would_decline_followup"] is False

        # 두 번째 거절 → 물러서기
        r2 = engine.process_incoming_event(conn, settings, line_event("evt-fl-2", "Ufollow_001", "그래도 그날은 안 돼요"))
        assert r2["action"] == "appointment_declined" and r2["reason"] == "appointment_goal_declined"
        assert r2["reply"]["text"] == persona_mod.decline_reply_text(persona_mod.DEFAULT_PERSONA)
        assert "조르지 않을게요" in r2["reply"]["text"]
        appt2 = db.get_appointment(conn, appt_id)
        assert appt2["status"] == "proposed" and appt2["meta"]["last_decline"] == "soft_after_followup"


def test_charming_decline_opt_out_and_abuse_do_not_persist(settings, session):
    """명시적 수신거부·강한 욕설에는 대안 제시 없이 물러난다(욕설은 에스컬레이션)."""
    with session() as conn:
        goal = engine.set_appointment_goal(conn, settings, platform="line", user_id="Uopt_001", title="카페 미팅", date="2026-12-24", time_start="15:00", location="스타벅스")
        appt_id = goal["appointment"]["appointment_id"]
        out = engine.process_incoming_event(conn, settings, line_event("evt-opt-1", "Uopt_001", "관심 없어요. 연락하지 마세요"))
        assert out["action"] == "appointment_declined" and out["reason"] == "appointment_goal_opted_out"
        assert out["acceptance"]["opt_out"] is True and out["acceptance"]["soft_decline"] is False
        assert "어떤 날이" not in out["reply"]["text"] and "조르지 않을게요" in out["reply"]["text"]
        appt = db.get_appointment(conn, appt_id)
        assert appt["meta"]["last_decline"] == "opt_out" and appt["meta"].get("decline_followups") is None
        assert db.get_conversation(conn, "line:Uopt_001")["meta"].get("opted_out_at")

        engine.set_appointment_goal(conn, settings, platform="line", user_id="Uabuse_002", title="미팅", date="2026-12-24", time_start="15:00", location="카페")
        ab = engine.process_incoming_event(conn, settings, line_event("evt-abuse-2", "Uabuse_002", "ㅅㅂ 꺼져"))
        assert ab["action"] == "escalated" and "abuse" in ab["escalation"]["triggers"]
        assert ab["reply"]["source"] == "escalation_ack"
        assert "어떤 날이" not in ab["reply"]["text"]
        # 욕설 + 거절 표현이 섞여도 밀당하지 않고 에스컬레이션
        ab2 = engine.process_incoming_event(conn, settings, line_event("evt-abuse-3", "Uabuse_002", "ㅅㅂ 그날은 안 돼요"))
        assert ab2["action"] == "escalated" and "abuse" in ab2["escalation"]["triggers"]


def test_friendly_tone_backs_off_on_first_decline(settings, session):
    with session() as conn:
        engine.configure_persona(conn, settings, tone_preset="friendly")
        engine.set_appointment_goal(conn, settings, platform="line", user_id="Ufr_001", title="미팅", date="2026-12-24", time_start="15:00", location="카페")
        r = engine.process_incoming_event(conn, settings, line_event("evt-fr-1", "Ufr_001", "그날은 어려워요"))
        assert r["action"] == "appointment_declined" and r["reason"] == "appointment_goal_declined"
        assert r["reply"]["text"] == persona_mod.decline_reply_text({"tone_preset": "friendly"})


def test_learn_style_profile_and_simulate_reply_reflects_style(settings, session):
    with session() as conn:
        res = engine.learn_style_profile(conn, settings, STYLE_SAMPLES)
        assert res["ok"] is True and res["tone_preset"] == "my_style" and res["overlay"] is False
        prof = res["style_profile"]
        assert prof["sample_count"] == 8 and prof["formality"] == "존댓말" and prof["speech_level"] == "해요체"
        assert prof["endings"][0]["ending"] == "~요"
        assert prof["laugh"]["dominant"] == "ㅋㅋ" and prof["laugh"]["sentence_rate"] >= 0.5
        assert any(f["word"] == "진짜" for f in prof["fillers"])
        assert 5 <= len(res["few_shot_examples"]) <= 10
        assert prof["punctuation"]["period_rate"] == 0.0
        assert "ㅋㅋ" in prof["summary"] and "~요" in prof["summary"]

        # DB personas 테이블에 저장됨
        saved = db.get_persona(conn, "default")
        assert saved["tone_preset"] == "my_style" and saved["style_profile"]["laugh"]["dominant"] == "ㅋㅋ"
        assert saved["few_shot_examples"] == res["few_shot_examples"]

        # simulate_reply — LLM 없이도 템플릿 폴백에 말투 반영(ㅋㅋ 등)
        sim = engine.simulate_reply(conn, settings, platform="line", text="운영시간이 언제인가요?")
        assert sim["ok"] is True and sim["tone_preset"] == "my_style"
        assert sim["has_style_profile"] is True and sim["style_clone"] is True
        assert "운영시간은 평일 09:00~18:00" in sim["reply_text"]
        assert "ㅋㅋ" in sim["reply_text"]
        assert "웃음 표현 ㅋㅋ" in sim["style_applied"]

        # 실제 수신 이벤트(dry_run) 답장에도 반영
        r = engine.process_incoming_event(conn, settings, line_event("evt-style-1", "Ustyle_001", "운영시간이 언제인가요?"))
        assert r["action"] == "dry_run" and "ㅋㅋ" in r["reply"]["text"]

        # clone_my_style 별칭 = 톤 위에 지문 오버레이(charming)
        ov = engine.clone_my_style(conn, settings, STYLE_SAMPLES, tone_preset="charming")
        assert ov["ok"] is True and ov["tone_preset"] == "charming" and ov["overlay"] is True
        sim2 = engine.simulate_reply(conn, settings, platform="line", text="운영시간이 언제인가요?")
        assert sim2["tone_preset"] == "charming" and "ㅋㅋ" in sim2["reply_text"]

        # 샘플 부족 → ValidationError
        bad = engine.learn_style_profile(conn, settings, "안녕 하나뿐")
        assert bad["ok"] is False and bad["error"] == "ValidationError"

        # configure_persona(clear_style_profile=True) → 지문 제거
        cleared = engine.configure_persona(conn, settings, clear_style_profile=True)
        assert cleared["ok"] is True and cleared["persona"]["has_style_profile"] is False
        assert db.get_persona(conn, "default")["style_profile"] == {}


def test_style_clone_llm_prompt_injects_profile_and_few_shot(monkeypatch, http_mock, session):
    monkeypatch.setenv("TALKBRIDGE_OPENAI_API_KEY", "sk-style-test")
    settings = config.get_settings()
    http_mock.add("POST", "/chat/completions", 200, {"choices": [{"message": {"content": "주차는 2시간 무료예요 ㅋㅋ"}}]})
    with session() as conn:
        engine.learn_style_profile(conn, settings, STYLE_SAMPLES)
        sim = engine.simulate_reply(conn, settings, platform="line", text="주차 되나요?")
        assert sim["reply_source"] == "llm" and sim["reply_text"] == "주차는 2시간 무료예요 ㅋㅋ"
        assert "llm_prompt_style_clone" in sim["style_applied"]
        body = http_mock.json_body(http_mock.calls_to("/chat/completions")[0])
        system = body["messages"][0]["content"]
        assert "[말투 지문 — 내 말투 복제(Style Clone)]" in system
        assert "[실제 대화 예시 — Few-shot]" in system
        assert "안녕하세요! 오늘 날씨 진짜 좋네요ㅋㅋ" in system  # few-shot 원문 포함
        assert "~요" in system and "ㅋㅋ" in system and "진짜" in system
        assert "[톤 지침 — my_style]" in system and "[응대 원칙]" in system  # 톤 지침·응대 원칙도 유지
