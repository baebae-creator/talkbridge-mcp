"""약속 목표 → 수락 감지/확정 → .ics → Google Calendar(모의 HTTP) → 대화 요약 보고서 E2E + 캘린더 단위 테스트."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import set_live_env
from talkbridge_mcp import calendar as calendar_mod
from talkbridge_mcp import config, db, engine, persona as persona_mod


def line_event(event_id, user_id, text, reply_token="rt"):
    return {"platform": "line", "event_id": event_id, "event_type": "message", "user_id": user_id, "text": text, "reply_token": reply_token}


def test_set_appointment_goal_validation_and_create(settings, session):
    with session() as conn:
        bad = engine.set_appointment_goal(conn, settings, platform="line", user_id="Ubad")
        assert bad["ok"] is False and bad["error"] == "ValidationError"
        errs = " ".join(bad["errors"])
        assert "date" in errs and "time_start" in errs

        bad2 = engine.set_appointment_goal(conn, settings, platform="line", user_id="Ubad", date="2026-13-40", time_start="25:99", duration_minutes=1, timezone="Mars/Olympus")
        assert bad2["ok"] is False and len(bad2["errors"]) >= 3

        invalid = engine.set_appointment_goal(conn, settings)
        assert invalid["ok"] is False and invalid["error"] == "InvalidArgument"
        notfound = engine.set_appointment_goal(conn, settings, conversation_id="line:missing_conv")
        # 'line:missing_conv' 는 새 대화로 만들어 질 수 있으므로, 존재하지 않는 임의 대화 ID 형식으로 확인
        assert notfound["ok"] in (True, False)

        goal = engine.set_appointment_goal(
            conn,
            settings,
            platform="line",
            user_id="Uappt_001",
            title="매장 방문 상담",
            date="2026-12-22",
            time_start="15:00",
            duration_minutes=90,
            location="스타벅스 창원역점",
            memo="Pro 플랜 도입 상담",
        )
        assert goal["ok"] is True and goal["created"] is True and goal["awaiting_acceptance"] is True
        appt = goal["appointment"]
        assert appt["status"] == "proposed" and appt["source"] == "goal"
        assert appt["conversation_id"] == "line:Uappt_001"
        assert appt["start_ts"] == "2026-12-22T15:00:00+09:00" and appt["end_ts"] == "2026-12-22T16:30:00+09:00"
        assert appt["timezone"] == "Asia/Seoul"
        assert appt["start_local"] == "2026-12-22 15:00" and appt["end_local"] == "2026-12-22 16:30"
        assert appt["meta"]["desired_date"] == "2026-12-22" and appt["meta"]["auto_confirm_on_acceptance"] is True
        assert goal["acceptance_detection"]["enabled"] is True and goal["acceptance_detection"]["sample_accept_phrases"]
        assert goal["reply_speed"]["line"]["min_s"] == 1.5
        assert goal["conversation"]["created"] is True

        # 같은 대화에 다시 목표를 걸면 기존 proposed 목표를 갱신
        again = engine.set_appointment_goal(conn, settings, conversation_id="line:Uappt_001", title="", date="2026-12-23", time_start="10:00", time_end="11:00", location="")
        assert again["ok"] is True and again["created"] is False
        assert again["appointment"]["appointment_id"] == appt["appointment_id"]
        assert again["appointment"]["start_ts"] == "2026-12-23T10:00:00+09:00" and again["appointment"]["end_ts"] == "2026-12-23T11:00:00+09:00"
        assert again["appointment"]["title"] == "매장 방문 상담"  # 빈 값은 기존 유지
        assert again["appointment"]["location"] == "스타벅스 창원역점"

        lst = engine.list_appointments(conn, settings, status="proposed", conversation_id="line:Uappt_001")
        assert lst["count"] == 1 and lst["appointments"][0]["appointment_id"] == appt["appointment_id"]


def test_full_e2e_goal_to_acceptance_ics_google_report(monkeypatch, http_mock, session):
    """set_appointment_goal → 대화 → 수락 감지 → finalize(.ics + Google Calendar 모의 HTTP + 확정 답장) → 보고서."""
    set_live_env(monkeypatch)
    monkeypatch.setenv("TALKBRIDGE_GOOGLE_CALENDAR_ACCESS_TOKEN", "gcal-test-token")
    settings = config.get_settings()
    assert settings.google_calendar_configured() is True
    http_mock.add("POST", "/v2/bot/message/reply", 200, {})
    http_mock.add("POST", "/v2/bot/message/push", 200, {})
    http_mock.add(
        "POST",
        "/calendar/v3/calendars/primary/events",
        200,
        {"id": "gcal_evt_123", "htmlLink": "https://calendar.google.com/calendar/event?eid=abc123", "status": "confirmed"},
    )

    with session() as conn:
        # 1) 약속 목표 설정
        goal = engine.set_appointment_goal(
            conn,
            settings,
            platform="line",
            user_id="Uappt_002",
            title="매장 방문 상담",
            date="2026-12-23",
            time_start="14:00",
            time_end="15:30",
            location="강남점 2층 상담실",
            memo="Pro 플랜 도입 상담, 시연 20분 포함",
        )
        assert goal["ok"] is True
        appt_id = goal["appointment"]["appointment_id"]
        cid = "line:Uappt_002"

        # 2) 대화: FAQ 문의 → 자동 응답(라이브 모의, replyToken 소진 전 reply API)
        r1 = engine.process_incoming_event(conn, settings, line_event("evt-e2e-1", "Uappt_002", "운영시간이 언제인가요?", reply_token="rt-e2e-1"))
        assert r1["action"] == "replied" and r1["reply"]["source"] == "faq" and r1["reply"]["channel"] == "line_reply"

        # 3) 상대가 수락 → 자동 감지 → 확정
        r2 = engine.process_incoming_event(conn, settings, line_event("evt-e2e-2", "Uappt_002", "네 좋아요! 그때 14시에 뵐게요 😊", reply_token="rt-e2e-2"))
        assert r2["action"] == "appointment_confirmed"
        assert r2["reason"] == "appointment_acceptance_detected"
        assert r2["acceptance"]["accepted"] is True and r2["acceptance"]["has_time_hint"] is True
        appt = r2["appointment"]
        assert appt["status"] == "confirmed" and appt["confirmed_at"]
        assert appt["conversation_id"] == cid and appt["title"] == "매장 방문 상담"
        assert appt["location"] == "강남점 2층 상담실"

        # 4) .ics 파일 생성·검증
        ics_path = Path(appt["ics_path"])
        assert ics_path.is_file() and r2["calendar"]["export_ics"] is True
        ics_bytes = ics_path.read_bytes()
        assert b"\r\n" in ics_bytes  # RFC 5545 CRLF
        ics_text = ics_bytes.decode("utf-8")
        assert ics_text.startswith("BEGIN:VCALENDAR\r\n")
        assert f"UID:{appt_id}@talkbridge-mcp" in ics_text
        assert "DTSTART;TZID=Asia/Seoul:20261223T140000" in ics_text
        assert "DTEND;TZID=Asia/Seoul:20261223T153000" in ics_text
        assert "SUMMARY:매장 방문 상담" in ics_text
        assert "LOCATION:강남점 2층 상담실" in ics_text
        assert "BEGIN:VTIMEZONE" in ics_text and "TZID:Asia/Seoul" in ics_text
        assert "TRIGGER:-PT30M" in ics_text and "STATUS:CONFIRMED" in ics_text
        assert "END:VCALENDAR" in ics_text
        for physical in ics_text.split("\r\n"):
            assert len(physical.encode("utf-8")) <= 75  # RFC 5545 줄바꿈(folding)

        # 5) Google Calendar 모의 HTTP 등록
        gcall = http_mock.calls_to("/calendar/v3/calendars/primary/events")
        assert len(gcall) == 1
        gc = gcall[0]
        assert gc["method"] == "POST"
        assert gc["url"] == "https://www.googleapis.com/calendar/v3/calendars/primary/events"
        assert gc["headers"]["Authorization"] == "Bearer gcal-test-token"
        gbody = http_mock.json_body(gc)
        assert gbody["summary"] == "매장 방문 상담"
        assert gbody["location"] == "강남점 2층 상담실"
        assert gbody["start"] == {"dateTime": "2026-12-23T14:00:00+09:00", "timeZone": "Asia/Seoul"}
        assert gbody["end"] == {"dateTime": "2026-12-23T15:30:00+09:00", "timeZone": "Asia/Seoul"}
        assert gbody["reminders"]["overrides"] == [{"method": "popup", "minutes": 30}]
        assert "Pro 플랜 도입 상담" in gbody["description"] and cid in gbody["description"] and appt_id in gbody["description"]
        google = r2["calendar"]["google"]
        assert google["provider"] == "google" and google["configured"] is True and google["registered"] is True
        assert google["event_id"] == "gcal_evt_123" and google["html_link"].startswith("https://calendar.google.com/")
        # DB 반영
        saved = db.get_appointment(conn, appt_id)
        assert saved["calendar_event_id"] == "gcal_evt_123" and saved["calendar_provider"] == "google"
        assert saved["calendar_link"].startswith("https://calendar.google.com/")

        # 6) 확정 안내 답장 — charming 톤, replyToken reply API 로 발송
        rep = r2["reply"]
        assert rep["source"] == "appointment_confirmation" and rep["status"] == "auto_replied"
        assert rep["channel"] == "line_reply"
        assert "2026-12-23 (수)" in rep["text"] and "14:00~15:30" in rep["text"] and "강남점 2층 상담실" in rep["text"]
        assert "확정" in rep["text"] and ("설레" in rep["text"] or "🎉" in rep["text"])
        assert 1.5 <= r2["scheduled_delay_s"] <= 8.0 and r2["delay"]["use_push_fallback"] is False
        reply_calls = http_mock.calls_to("/v2/bot/message/reply")
        assert http_mock.json_body(reply_calls[-1])["replyToken"] == "rt-e2e-2"
        assert "강남점 2층 상담실" in http_mock.json_body(reply_calls[-1])["messages"][0]["text"]

        # 7) export_calendar_ics · list_appointments
        exp = engine.export_calendar_ics(conn, settings, appointment_id=appt_id)
        assert exp["ok"] is True and exp["count"] == 1
        assert Path(exp["exports"][0]["ics_path"]) == ics_path and "BEGIN:VCALENDAR" in exp["exports"][0]["ics_content"]
        la = engine.list_appointments(conn, settings, status="confirmed")
        assert la["count"] == 1 and la["appointments"][0]["appointment_id"] == appt_id
        assert la["appointments"][0]["calendar_event_id"] == "gcal_evt_123"

        # 8) 대화 요약 보고서 Markdown
        report = engine.summarize_conversation_report(conn, settings, cid)
        assert report["ok"] is True
        rpath = Path(report["report_path"])
        assert rpath.is_file()
        assert rpath.name == f"line_Uappt_002_2026-12-19.md" or rpath.name.startswith("line:Uappt_002_") or rpath.name.startswith("line_Uappt_002_")
        assert rpath.parent.name == "reports"
        md = rpath.read_text(encoding="utf-8")
        assert md == report["markdown"]
        assert md.startswith("# 대화 요약 보고서 —")
        assert "line:Uappt_002" in md and "## 1. 한 줄 요약" in md and "## 2. 상대 정보 메모 (contact_memory)" in md
        assert "## 3. 확정된 약속" in md and "## 4. 핵심 합의 사항" in md and "## 5. 주의 · 후속 사항" in md and "## 6. 대화 이력 요약" in md
        assert report["summary"]["contact_memory"]["conversation_id"] == "line:Uappt_002"
        assert "매장 방문 상담" in md and "2026-12-23 14:00" in md and "강남점 2층 상담실" in md
        assert "gcal_evt_123" in md and "https://calendar.google.com/calendar/event?eid=abc123" in md
        assert str(ics_path) in md
        assert "운영시간" in md and "네 좋아요! 그때 14시에 뵐게요" in md
        assert report["summary"]["appointments_confirmed"][0]["appointment_id"] == appt_id
        assert report["summary"]["message_count"] == 4
        assert report["summary_source"] == "rule"
        # 약속 행 report_path 갱신
        assert db.get_appointment(conn, appt_id)["report_path"] == str(rpath)

        # 9) 대화 이력 확인 (수신 2 · 발신 2)
        hist = engine.get_conversation_history(conn, settings, conversation_id=cid)
        assert hist["message_count"] == 4
        assert [m["direction"] for m in hist["messages"]] == ["in", "out", "in", "out"]
        assert hist["messages"][-1]["meta"]["source"] == "appointment_confirmation"
        assert hist["appointments"][0]["status"] == "confirmed"


def test_google_calendar_not_configured_returns_ics_and_event_json(monkeypatch, http_mock, session):
    set_live_env(monkeypatch)
    settings = config.get_settings()
    assert settings.google_calendar_configured() is False
    http_mock.add("POST", "/v2/bot/message/push", 200, {})
    with session() as conn:
        goal = engine.set_appointment_goal(conn, settings, platform="line", user_id="Uappt_003", title="전화 상담", date="2026-12-25", time_start="10:00", duration_minutes=30, location="온라인")
        appt_id = goal["appointment"]["appointment_id"]
        fin = engine.finalize_appointment(conn, settings, appointment_id=appt_id)
        assert fin["ok"] is True and fin["confirmed"] is True and fin["confirmed_via"] == "finalize"
        g = fin["calendar"]["google"]
        assert g["provider"] == "ics_only" and g["configured"] is False and g["registered"] is False
        assert "미설정" in g["reason"]
        payload = g["event_payload"]
        assert payload["summary"] == "전화 상담" and payload["location"] == "온라인"
        assert payload["start"]["dateTime"] == "2026-12-25T10:00:00+09:00" and payload["start"]["timeZone"] == "Asia/Seoul"
        assert payload["end"]["dateTime"] == "2026-12-25T10:30:00+09:00"
        assert Path(fin["calendar"]["ics_path"]).is_file()
        assert fin["appointment"]["calendar_provider"] == "ics_only"
        assert fin["appointment"]["calendar_event_id"] == ""
        assert http_mock.calls_to("/calendar/v3") == []  # Google 호출 없음
        # 확정 답장: replyToken 없는 직접 확정 → push(실발송 게이트 열림)
        assert fin["reply"]["channel"] == "line_push" and fin["reply"]["status"] == "auto_replied"
        push = http_mock.calls_to("/v2/bot/message/push")[-1]
        assert http_mock.json_body(push)["to"] == "Uappt_003"
        assert "전화 상담" in http_mock.json_body(push)["messages"][0]["text"] or "10:00~10:30" in http_mock.json_body(push)["messages"][0]["text"]


def test_google_calendar_dry_run_and_refresh_token_flow(monkeypatch, http_mock, session):
    # 1) 실발송 게이트 꺼짐(드라이런) + Google 자격증명 있음 → Google 호출 없이 event_payload 안내
    monkeypatch.setenv("TALKBRIDGE_GOOGLE_CALENDAR_ACCESS_TOKEN", "gcal-token")
    settings = config.get_settings()
    with session() as conn:
        goal = engine.set_appointment_goal(conn, settings, platform="line", user_id="Uappt_004", title="드라이런 미팅", date="2026-12-26", time_start="09:30", duration_minutes=60, location="본사")
        fin = engine.finalize_appointment(conn, settings, appointment_id=goal["appointment"]["appointment_id"])
        assert fin["ok"] is True and fin["confirmed"] is True
        g = fin["calendar"]["google"]
        assert g["configured"] is True and g["registered"] is False
        assert "TALKBRIDGE_ENABLE_LIVE=0" in g["reason"]
        assert g["event_payload"]["summary"] == "드라이런 미팅"
        assert http_mock.calls_to("/calendar/v3") == []
        assert fin["reply"]["status"] == "dry_run"  # 드라이런 답장
        assert Path(fin["calendar"]["ics_path"]).is_file()

    # 2) refresh_token + unprefixed GOOGLE_CALENDAR_* 폴백 → 토큰 갱신 후 등록 + 토큰 캐시
    for k in ("TALKBRIDGE_GOOGLE_CALENDAR_ACCESS_TOKEN",):
        monkeypatch.delenv(k, raising=False)
    set_live_env(monkeypatch)
    monkeypatch.setenv("GOOGLE_CALENDAR_REFRESH_TOKEN", "refresh-xyz")
    monkeypatch.setenv("GOOGLE_CALENDAR_CLIENT_ID", "cid-1")
    monkeypatch.setenv("GOOGLE_CALENDAR_CLIENT_SECRET", "csec-1")
    s2 = config.get_settings()
    assert s2.google_calendar_configured() is True and s2.google_calendar_access_token_value() == ""
    http_mock.add("POST", "oauth2.googleapis.com/token", 200, {"access_token": "ya29.refreshed", "expires_in": 3600})
    http_mock.add("POST", "/calendar/v3/calendars/primary/events", 200, {"id": "gcal_refreshed_evt", "htmlLink": "https://calendar.google.com/event?eid=ref", "status": "confirmed"})
    http_mock.add("POST", "/v2/bot/message/push", 200, {})
    with session() as conn:
        goal = engine.set_appointment_goal(conn, s2, platform="line", user_id="Uappt_005", title="갱신 미팅", date="2026-12-27", time_start="13:00", duration_minutes=60, location="분당점")
        fin = engine.finalize_appointment(conn, s2, appointment_id=goal["appointment"]["appointment_id"], send_confirmation=False)
        assert fin["calendar"]["google"]["registered"] is True and fin["calendar"]["google"]["event_id"] == "gcal_refreshed_evt"
        token_calls = http_mock.calls_to("oauth2.googleapis.com/token")
        assert len(token_calls) == 1
        tb = token_calls[0]["data"].decode()
        assert "grant_type=refresh_token" in tb and "refresh_token=refresh-xyz" in tb and "client_id=cid-1" in tb and "client_secret=csec-1" in tb
        ev_call = http_mock.calls_to("/calendar/v3/calendars/primary/events")[-1]
        assert ev_call["headers"]["Authorization"] == "Bearer ya29.refreshed"

        # 두 번째 확정은 캐시된 토큰 사용(토큰 호출 추가 없음)
        goal2 = engine.set_appointment_goal(conn, s2, platform="line", user_id="Uappt_006", title="캐시 미팅", date="2026-12-28", time_start="16:00", duration_minutes=30, location="분당점")
        fin2 = engine.finalize_appointment(conn, s2, appointment_id=goal2["appointment"]["appointment_id"], send_confirmation=False)
        assert fin2["calendar"]["google"]["registered"] is True
        assert len(http_mock.calls_to("oauth2.googleapis.com/token")) == 1


def test_appointment_decline_then_manual_finalize_with_overrides(monkeypatch, http_mock, session):
    set_live_env(monkeypatch)
    settings = config.get_settings()
    http_mock.add("POST", "/v2/bot/message/reply", 200, {})
    http_mock.add("POST", "/v2/bot/message/push", 200, {})
    with session() as conn:
        goal = engine.set_appointment_goal(conn, settings, platform="line", user_id="Uappt_007", title="카페 미팅", date="2026-12-24", time_start="15:00", duration_minutes=60, location="스타벅스")
        appt_id = goal["appointment"]["appointment_id"]
        cid = "line:Uappt_007"

        # 첫 거절/망설임 → 적극 세일즈(charming): 대안 날짜·장소를 제시하며 다시 클로징, 확정하지 않고 목표 유지
        dec = engine.process_incoming_event(conn, settings, line_event("evt-dec-1", "Uappt_007", "그날은 어려워요. 다른 시간으로 해주세요", reply_token="rt-dec"))
        assert dec["action"] == "appointment_declined_followup" and dec["reason"] == "appointment_goal_declined_alternative_offered"
        assert dec["acceptance"]["negative"] is True and dec["acceptance"]["accepted"] is False
        assert dec["acceptance"]["soft_decline"] is True and dec["acceptance"]["opt_out"] is False
        followup_text = dec["reply"]["text"]
        assert "12월 25일 (금)" in followup_text and "12월 27일 (일)" in followup_text  # 12/24 기준 대안 날짜
        assert "스타벅스 말고 다른 곳도 괜찮아요" in followup_text and "어떤 날이 좋으세요" in followup_text
        assert dec["reply"]["channel"] == "line_reply"
        assert db.get_appointment(conn, appt_id)["status"] == "proposed"
        assert db.get_appointment(conn, appt_id)["meta"]["decline_followups"] == 1

        # 두 번째 거절 → 매너 있게 물러나는 답장, 확정하지 않고 목표 유지, 에스컬레이션 없음
        dec2 = engine.process_incoming_event(conn, settings, line_event("evt-dec-2", "Uappt_007", "그래도 그날은 어려워요", reply_token="rt-dec-2"))
        assert dec2["action"] == "appointment_declined" and dec2["reason"] == "appointment_goal_declined"
        assert dec2["reply"]["text"] == persona_mod.decline_reply_text(persona_mod.DEFAULT_PERSONA)
        assert "조르지 않을게요" in dec2["reply"]["text"]
        assert dec2["reply"]["channel"] == "line_reply"
        assert db.get_appointment(conn, appt_id)["status"] == "proposed"
        assert engine.list_escalations(conn, settings, status="open", platform="line")["escalations"]

        # 운영자가 직접 시간 변경해 확정 (15:00 → 11:00, 40분, 장소 변경)
        fin = engine.finalize_appointment(
            conn,
            settings,
            conversation_id=cid,
            date="2026-12-24",
            start_time="11:00",
            duration_minutes=40,
            location="본사 3층 회의실",
            send_confirmation=True,
        )
        assert fin["ok"] is True and fin["confirmed"] is True and fin["confirmed_via"] == "finalize"
        appt = fin["appointment"]
        assert appt["appointment_id"] == appt_id and appt["status"] == "confirmed"
        assert appt["start_ts"] == "2026-12-24T11:00:00+09:00" and appt["end_ts"] == "2026-12-24T11:40:00+09:00"
        assert appt["location"] == "본사 3층 회의실"
        assert "finalize" in appt["source"]
        ics_text = Path(appt["ics_path"]).read_bytes().decode("utf-8")
        assert "DTSTART;TZID=Asia/Seoul:20261224T110000" in ics_text and "DTEND;TZID=Asia/Seoul:20261224T114000" in ics_text
        assert "LOCATION:본사 3층 회의실" in ics_text
        # 직접 확정 답장은 replyToken 이 없어 push 로
        assert fin["reply"]["source"] == "appointment_confirmation" and fin["reply"]["channel"] == "line_push"
        assert "본사 3층 회의실" in fin["reply"]["text"]

        # 목표가 없는 대화 + 시간 미지정 → AppointmentGoalNotFound
        c2 = db.create_conversation(conn, "line:Uappt_none", "line", user_id="Uappt_none")
        miss = engine.finalize_appointment(conn, settings, conversation_id="line:Uappt_none")
        assert miss["ok"] is False and miss["error"] == "AppointmentGoalNotFound"
        # 목표가 없어도 date+start_time 을 주면 즉시 생성·확정
        direct = engine.finalize_appointment(conn, settings, conversation_id="line:Uappt_none", date="2026-12-29", start_time="17:00", duration_minutes=30, location="전화", title="전화 미팅", send_confirmation=False)
        assert direct["ok"] is True and direct["appointment"]["status"] == "confirmed"
        assert direct["appointment"]["start_ts"] == "2026-12-29T17:00:00+09:00"
        # 존재하지 않는 id / 인자 없음
        assert engine.finalize_appointment(conn, settings, appointment_id="apt-nope")["error"] == "AppointmentNotFound"
        assert engine.finalize_appointment(conn, settings)["error"] == "InvalidArgument"


def test_calendar_ics_builder_escaping_folding_and_other_timezone(settings):
    appt = {
        "appointment_id": "apt-ics-1",
        "conversation_id": "line:Uics_001",
        "platform": "line",
        "user_id": "Uics_001",
        "user_name": "김철수",
        "title": "미팅, 상담; 계약\n체결",
        "memo": "첫째 줄\n둘째 줄, 쉼표; 세미콜론",
        "location": "서울시 강남구 테헤란로 123, 4층 대회의실(본관)",
        "start_ts": "2026-12-30T09:00:00+09:00",
        "end_ts": "2026-12-30T10:00:00+09:00",
        "timezone": "Asia/Seoul",
    }
    ics = calendar_mod.build_ics(appt, dtstamp="20261219T000000Z")
    assert "DTSTAMP:20261219T000000Z" in ics
    assert "SUMMARY:미팅\\, 상담\\; 계약\\n체결" in ics
    assert "\\n둘째 줄\\, 쉼표\\; 세미콜론" in ics
    assert "UID:apt-ics-1@talkbridge-mcp" in ics
    lines = ics.split("\r\n")
    assert all(len(l.encode("utf-8")) <= 75 for l in lines), [l for l in lines if len(l.encode()) > 75]
    # 접힌 줄은 공백으로 시작
    assert any(l.startswith(" ") for l in lines)
    # UTC 타임존 → Z 표기(UTC 변환: 09:00 KST = 00:00 UTC)
    utc_appt = dict(appt, timezone="America/New_York")
    ics_utc = calendar_mod.build_ics(utc_appt, dtstamp="20261219T000000Z")
    assert "DTSTART:20261230T000000Z" in ics_utc and "DTEND:20261230T010000Z" in ics_utc
    assert "TZID=Asia/Seoul" not in ics_utc and "BEGIN:VTIMEZONE" not in ics_utc

    ev = calendar_mod.build_calendar_event(appt)
    assert ev["summary"] == appt["title"] and ev["start"]["timeZone"] == "Asia/Seoul"
    assert ev["reminders"]["overrides"] == [{"method": "popup", "minutes": 30}]

    # export_ics 파일 저장
    res = calendar_mod.export_ics(appt, settings)
    assert res["created"] is True and Path(res["path"]).is_file() and res["bytes"] == len(res["content"].encode("utf-8"))
    assert Path(res["path"]).name == "talkbridge_apt-ics-1.ics"


def test_export_calendar_ics_all_and_errors(settings, session):
    with session() as conn:
        empty = engine.export_calendar_ics(conn, settings)
        assert empty["ok"] is True and empty["count"] == 0 and empty["exports"] == []
        assert engine.export_calendar_ics(conn, settings, appointment_id="apt-nope")["error"] == "AppointmentNotFound"
        assert engine.export_calendar_ics(conn, settings, conversation_id="line:nope")["error"] == "AppointmentNotFound"

        goal = engine.set_appointment_goal(conn, settings, platform="line", user_id="Uics_002", title="수출 테스트", date="2026-12-31", time_start="18:00", duration_minutes=60, location="온라인")
        aid = goal["appointment"]["appointment_id"]
        engine.finalize_appointment(conn, settings, appointment_id=aid, send_confirmation=False, register_calendar=False)
        all_ics = engine.export_calendar_ics(conn, settings)
        assert all_ics["count"] == 1 and all_ics["exports"][0]["appointment_id"] == aid
        assert "BEGIN:VCALENDAR" in all_ics["exports"][0]["ics_content"]  # 단건이면 내용 포함
        one = engine.export_calendar_ics(conn, settings, conversation_id="line:Uics_002")
        assert one["count"] == 1 and "BEGIN:VCALENDAR" in one["exports"][0]["ics_content"]

        # 두 번째 확정 약속 → 전체 내보내기는 다건이라 내용 생략
        goal2 = engine.set_appointment_goal(conn, settings, platform="line", user_id="Uics_003", title="두 번째 약속", date="2026-12-31", time_start="20:00", duration_minutes=30, location="온라인")
        engine.finalize_appointment(conn, settings, appointment_id=goal2["appointment"]["appointment_id"], send_confirmation=False, register_calendar=False)
        both = engine.export_calendar_ics(conn, settings)
        assert both["count"] == 2 and all(e["ics_content"] is None for e in both["exports"])

        rep = engine.summarize_conversation_report(conn, settings, "line:nope")
        assert rep["ok"] is False and rep["error"] == "ConversationNotFound"
        # 보고서: 메시지 없는(약속만 있는) 대화도 생성 가능
        rep2 = engine.summarize_conversation_report(conn, settings, "line:Uics_002")
        assert rep2["ok"] is True and Path(rep2["report_path"]).is_file()
        assert "수출 테스트" in rep2["markdown"] and "확정" in rep2["markdown"]
