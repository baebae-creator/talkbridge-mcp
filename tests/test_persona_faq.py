"""페르소나 · 톤 프리셋(charming 꼬시는 말투 / friendly) · FAQ 룰 · 선택적 LLM(모의 HTTP)."""

from __future__ import annotations

import pytest

from talkbridge_mcp import config, db, engine, persona as persona_mod


def test_default_persona_is_seeded_with_charming_preset(settings, session):
    with session() as conn:
        p = db.get_persona(conn, "default")
        assert p is not None
        assert p["persona_id"] == "default" and p["name"] == "토키"
        assert p["tone_preset"] == "charming"
        # charming 프리셋 문구가 기본 템플릿에 반영
        assert "반가워요" in p["greeting"] or "😊" in p["greeting"]
        assert "질문 센스" in p["fallback_reply"]
        assert "담당 전문가" in p["escalation_ack"]
        assert "불법" in p["banned_words"]
        assert p["delay_min_s"] is None and p["delay_max_s"] is None  # 플랫폼 기본값 사용
        # 기본 FAQ 6개
        rules = db.list_faq_rules_db(conn)
        assert len(rules) >= 6
        ids = {r["faq_id"] for r in rules}
        assert {"faq-hours", "faq-shipping", "faq-price", "faq-login", "faq-bug", "faq-partnership"} <= ids
        assert db.get_faq_rule(conn, "faq-partnership")["requires_human"] is True


def test_tone_presets_contain_charming_sales_and_safety():
    charming = persona_mod.TONE_PRESETS["charming"]
    friendly = persona_mod.TONE_PRESETS["friendly"]
    assert "꼬시는" in charming["label"] or "charming" in charming["label"]
    assert "판매자" in charming["summary"] and "클로징" in charming["summary"]
    assert "거절" in charming["summary"] and "대안" in charming["summary"] and "수신거부" in charming["summary"]
    assert len(charming["faq_prefix_options"]) >= 2 and len(charming["faq_suffix_options"]) >= 2
    assert "일정" in charming["system_prompt_suffix"] and "거절" in charming["system_prompt_suffix"]
    assert "대안" in charming["system_prompt_suffix"] and "수신거부" in charming["system_prompt_suffix"]
    assert "수신거부" in charming["safety_note"] and "욕설" in charming["safety_note"]
    assert "decline_reply" in charming and "appointment_confirmation" in charming and "decline_followup" in charming
    assert "상담" in friendly["summary"]
    assert friendly["faq_prefix_options"] == []
    # 적극 세일즈 기본(무제한) 기본값
    assert config.DEFAULT_MAX_CONSECUTIVE_AUTO_REPLIES == 0 and config.DEFAULT_COOLDOWN_SEC == 0
    assert config.DEFAULT_MAX_AUTO_REPLIES_PER_USER_PER_DAY == 0 and config.DEFAULT_X_DAILY_BUDGET_USD == 50.0

    prompt = persona_mod.build_system_prompt(persona_mod.DEFAULT_PERSONA)
    assert "charming" in prompt and "적극 세일즈 클로징" in prompt and "[응대 원칙]" in prompt
    assert "[안전선]" not in prompt
    prompt_f = persona_mod.build_system_prompt({"tone_preset": "friendly", "system_prompt": "기본", "tone": friendly["tone"]})
    assert "friendly" in prompt_f and "charming" not in prompt_f
    assert "my_style" in persona_mod.TONE_PRESETS


def test_configure_persona_tone_preset_switch_and_fields(settings, session):
    with session() as conn:
        res = engine.configure_persona(conn, settings, tone_preset="friendly")
        assert res["ok"] is True and res["created"] is False
        assert res["persona"]["tone_preset"] == "friendly"
        assert res["persona"]["greeting"] == persona_mod.TONE_PRESETS["friendly"]["greeting"]
        assert res["persona"]["fallback_reply"] == persona_mod.TONE_PRESETS["friendly"]["fallback_reply"]
        assert res["tone_preset_info"]["preset_id"] == "friendly"

        # charming 으로 되돌리고 이름·금칙어·템플릿 직접 지정(같은 호출의 직접 지정이 우선)
        res2 = engine.configure_persona(
            conn,
            settings,
            tone_preset="charming",
            name="영업왕",
            banned_words="경쟁사, 별로",
            fallback_reply="잠시만요! 제가 바로 찾아서 알려드릴게요 😉",
        )
        assert res2["ok"] is True
        assert res2["persona"]["name"] == "영업왕"
        assert res2["persona"]["tone_preset"] == "charming"
        assert res2["persona"]["banned_words"] == ["경쟁사", "별로"]
        assert res2["persona"]["fallback_reply"] == "잠시만요! 제가 바로 찾아서 알려드릴게요 😉"
        assert "잠시만요" in res2["persona"]["fallback_reply"] and "😉" in res2["persona"]["fallback_reply"]
        assert "반가워요" in res2["persona"]["greeting"]  # 프리셋 greeting 은 적용됨

        bad = engine.configure_persona(conn, settings, tone_preset="sexy")
        assert bad["ok"] is False and bad["error"] == "ValidationError"
        assert any("tone_preset" in e for e in bad["errors"])


def test_configure_persona_speed_profile_changes_and_resets(settings, session):
    with session() as conn:
        before = engine.reply_speed_report(conn, settings)
        assert before["line"]["min_s"] == 1.5 and before["line"]["max_s"] == 8.0
        assert before["x"]["min_s"] == 5.0 and before["x"]["max_s"] == 25.0

        # 채널 전용(line) 페르소나에 속도 프로파일 지정
        res = engine.configure_persona(conn, settings, persona_id="line", delay_min_s=2.0, delay_max_s=4.0, typing_cps=20.0)
        assert res["ok"] is True and res["created"] is True
        assert res["persona"]["delay_min_s"] == 2.0 and res["persona"]["delay_max_s"] == 4.0 and res["persona"]["typing_cps"] == 20.0
        # 결과에 반영된 응답 속도 + 계산된 샘플 지연
        assert res["reply_speed"]["line"]["min_s"] == 2.0 and res["reply_speed"]["line"]["max_s"] == 4.0
        assert res["reply_speed"]["line"]["source"] == "persona:line"
        assert res["reply_speed"]["x"]["min_s"] == 5.0 and res["reply_speed"]["x"]["source"] != "persona:line"
        assert 2.0 <= res["sample_delay_s"]["line"] <= 4.0
        assert 5.0 <= res["sample_delay_s"]["x"] <= 25.0
        assert res["delay_preview"]["line"]["speed"]["typing_cps"] == 20.0

        # simulate_reply 도 line 페르소나 속도를 따라야 한다
        sim = engine.simulate_reply(conn, settings, platform="line", text="운영시간이 언제인가요?", delay_override=None)
        assert sim["reply_speed"]["min_s"] == 2.0 and sim["reply_speed"]["max_s"] == 4.0
        assert 2.0 <= sim["delay_s"] <= 4.0
        assert sim["delay_profile"]["source"] == "persona:line"

        # x 는 여전히 기본값
        sim_x = engine.simulate_reply(conn, settings, platform="x", text="운영시간이 언제인가요?")
        assert 5.0 <= sim_x["delay_s"] <= 25.0

        # 잘못된 값 검증
        bad = engine.configure_persona(conn, settings, delay_min_s=10, delay_max_s=3)
        assert bad["ok"] is False and any("delay_min_s" in e for e in bad["errors"])
        bad2 = engine.configure_persona(conn, settings, typing_cps=0)
        assert bad2["ok"] is False and any("typing_cps" in e for e in bad2["errors"])

        # 리셋 → 플랫폼 기본으로 복귀
        rst = engine.configure_persona(conn, settings, persona_id="line", reset_speed_profile=True)
        assert rst["ok"] is True and rst["persona"]["delay_min_s"] is None
        assert rst["reply_speed"]["line"]["min_s"] == 1.5 and rst["reply_speed"]["line"]["max_s"] == 8.0
        assert rst["reply_speed"]["line"]["typing_cps"] == 12.0


def test_configure_persona_default_speed_affects_both_platforms(settings, session):
    with session() as conn:
        res = engine.configure_persona(conn, settings, persona_id="default", delay_min_s=3.0, delay_max_s=9.0)
        assert res["ok"] is True
        assert res["reply_speed"]["line"]["min_s"] == 3.0 and res["reply_speed"]["line"]["max_s"] == 9.0
        assert res["reply_speed"]["x"]["min_s"] == 3.0 and res["reply_speed"]["x"]["max_s"] == 9.0
        assert 3.0 <= res["sample_delay_s"]["line"] <= 9.0
        assert 3.0 <= res["sample_delay_s"]["x"] <= 9.0


def test_upsert_faq_rule_validation_and_matching(settings, session):
    with session() as conn:
        out = engine.upsert_faq_rule(
            conn,
            settings,
            {"name": "주차 안내", "keywords": ["주차", "주차장"], "reply": "건물 지하 주차장을 무료로 이용하실 수 있어요.", "priority": 7},
        )
        assert out["ok"] is True and out["created"] is True
        fid = out["rule"]["faq_id"]
        assert fid.startswith("faq-") and out["rule"]["keywords"] == ["주차", "주차장"]

        upd = engine.upsert_faq_rule(conn, settings, {"faq_id": fid, "reply": "주차는 2시간 무료입니다.", "priority": 9})
        assert upd["ok"] is True and upd["created"] is False and upd["rule"]["reply"] == "주차는 2시간 무료입니다."
        assert upd["rule"]["keywords"] == ["주차", "주차장"]  # 기존 값 유지

        regex = engine.upsert_faq_rule(conn, settings, {"name": "주문번호", "pattern": r"주문\s*#?\d{4,}", "reply": "주문번호를 확인해 주세요.", "platform": "line"})
        assert regex["ok"] is True and regex["rule"]["pattern"].startswith("주문")

        errors = engine.upsert_faq_rule(conn, settings, {"name": "x"})
        assert errors["ok"] is False and errors["error"] == "InvalidFaqRule"
        assert any("keywords" in e for e in errors["errors"]) and any("reply" in e for e in errors["errors"])
        bad_re = engine.upsert_faq_rule(conn, settings, {"pattern": "[unclosed", "reply": "x"})
        assert bad_re["ok"] is False and any("정규식" in e for e in bad_re["errors"])
        bad_pf = engine.upsert_faq_rule(conn, settings, {"keywords": "a", "reply": "x", "platform": "kakao"})
        assert bad_pf["ok"] is False and any("platform" in e for e in bad_pf["errors"])

        # 매칭: 키워드
        m = persona_mod.match_faq(conn, "line", "혹시 주차장 있어요?")
        assert m is not None and m["rule"]["faq_id"] == fid and "주차장" in m["matched_keywords"]
        # 매칭: 정규식 (line 전용 → x 에서는 안 걸림)
        assert persona_mod.match_faq(conn, "line", "주문 #12345 확인해줘")["rule"]["faq_id"] == regex["rule"]["faq_id"]
        assert persona_mod.match_faq(conn, "x", "주문 #12345 확인해줘") is None
        # 매칭 안 됨
        assert persona_mod.match_faq(conn, "line", "안녕하세요") is None

        # 목록 필터
        lst = engine.list_faq_rules(conn, settings, platform="line")
        assert all(r["platform"] in ("all", "line") for r in lst["rules"])
        assert lst["count"] >= 7


def test_compose_reply_faq_charming_vs_friendly_and_fallback(settings, session):
    with session() as conn:
        p_charm = db.get_persona(conn, "default")
        p_friendly = dict(p_charm, tone_preset="friendly", tone=persona_mod.TONE_PRESETS["friendly"]["tone"], fallback_reply=persona_mod.TONE_PRESETS["friendly"]["fallback_reply"])
        comp = persona_mod.compose_reply(conn, settings, platform="line", persona=p_charm, text="운영시간이 언제인가요?")
        assert comp["source"] == "faq" and comp["faq_id"] == "faq-hours"
        assert "운영시간은 평일 09:00~18:00" in comp["text"]
        assert any(comp["text"].startswith(pref) for pref in persona_mod.TONE_PRESETS["charming"]["faq_prefix_options"])
        assert any(suf in comp["text"] for suf in persona_mod.TONE_PRESETS["charming"]["faq_suffix_options"])
        assert comp["requires_escalation"] is False

        comp_f = persona_mod.compose_reply(conn, settings, platform="line", persona=p_friendly, text="운영시간이 언제인가요?")
        assert comp_f["source"] == "faq" and comp_f["text"] == comp_f["raw_text"]  # friendly 는 장식 없음
        assert "운영시간은 평일 09:00~18:00" in comp_f["text"]

        # FAQ 미매칭 + LLM 없음 + 첫 발화(탐색 단계) → charming 탐색 템플릿 + 사람 확인 에스컬레이션
        comp_no = persona_mod.compose_reply(conn, settings, platform="line", persona=p_charm, text="혹시 주차 가능한가요?")
        assert comp_no["source"] == "template"
        assert comp_no["stage"]["stage"] == "explore" and comp_no["stage"]["turn"] == 1
        assert comp_no["text"] in persona_mod.TONE_PRESETS["charming"]["stage_replies"]["explore"]
        assert comp_no["requires_escalation"] is True and comp_no["escalation_trigger"] == "no_faq_match"

        # requires_human FAQ
        comp_partner = persona_mod.compose_reply(conn, settings, platform="line", persona=p_charm, text="제휴 협업 문의드려요")
        assert comp_partner["faq_id"] == "faq-partnership"
        assert comp_partner["requires_escalation"] is True and comp_partner["escalation_trigger"] == "faq_requires_human"

    # 채널별 페르소나 우선순위: line 전용 페르소나가 있으면 line 만 그 페르소나
    with session() as conn:
        engine.configure_persona(conn, settings, persona_id="line", tone_preset="friendly")
        assert persona_mod.resolve_persona(conn, "line")["persona_id"] == "line"
        assert persona_mod.resolve_persona(conn, "line")["tone_preset"] == "friendly"
        assert persona_mod.resolve_persona(conn, "x")["persona_id"] == "default"
        assert persona_mod.resolve_persona(conn, "x")["tone_preset"] == "charming"


def test_compose_reply_llm_openai_and_fallback_on_error(monkeypatch, http_mock, session):
    monkeypatch.setenv("TALKBRIDGE_OPENAI_API_KEY", "sk-test-openai")
    settings = config.get_settings()
    assert settings.llm_provider() == "openai"
    http_mock.add(
        "POST",
        "/chat/completions",
        200,
        {"choices": [{"message": {"content": "저희 매장 주차는 2시간 무료예요! 오실 때 알려 주시면 자리도 챙겨 둘게요 😉"}}]},
    )
    with session() as conn:
        persona = db.get_persona(conn, "default")
        comp = persona_mod.compose_reply(conn, settings, platform="line", persona=persona, text="주차 되나요?")
        assert comp["source"] == "llm" and comp["llm_used"] is True and comp["llm_provider"] == "openai"
        assert "2시간 무료" in comp["text"]
        assert comp["requires_escalation"] is False
        call = http_mock.calls_to("/chat/completions")[0]
        assert call["url"] == "https://api.openai.com/v1/chat/completions"
        assert call["headers"]["Authorization"] == "Bearer sk-test-openai"
        body = http_mock.json_body(call)
        assert body["model"] == "gpt-4o-mini"
        assert body["messages"][0]["role"] == "system"
        assert "charming" in body["messages"][0]["content"]
        assert body["messages"][-1] == {"role": "user", "content": "주차 되나요?"}

    # LLM 오류 → 템플릿 폴백 + llm_error 기록
    monkeypatch.setenv("TALKBRIDGE_OPENAI_API_KEY", "sk-test-openai")
    http_mock.add("POST", "/chat/completions", 500, {"error": "boom"})
    with session() as conn:
        persona = db.get_persona(conn, "default")
        comp2 = persona_mod.compose_reply(conn, settings, platform="line", persona=persona, text="주차 되나요?")
        assert comp2["source"] == "template" and comp2["llm_used"] is False
        assert comp2["llm_error"] and "500" in comp2["llm_error"]
        assert comp2["requires_escalation"] is True


def test_compose_reply_llm_gemini(monkeypatch, http_mock, session):
    monkeypatch.setenv("TALKBRIDGE_GEMINI_API_KEY", "gem-test-key")
    settings = config.get_settings()
    assert settings.llm_provider() == "gemini"
    http_mock.add("POST", ":generateContent", 200, {"candidates": [{"content": {"parts": [{"text": "주차는 2시간 무료예요! 편하게 오세요 😊"}]}}]})
    with session() as conn:
        persona = db.get_persona(conn, "default")
        comp = persona_mod.compose_reply(conn, settings, platform="x", persona=persona, text="주차 되나요?")
        assert comp["source"] == "llm" and comp["llm_provider"] == "gemini"
        call = http_mock.calls_to(":generateContent")[0]
        assert "models/gemini-2.0-flash:generateContent" in call["url"]
        assert call["headers"]["x-goog-api-key"] == "gem-test-key"
        body = http_mock.json_body(call)
        assert "systemInstruction" in body and body["contents"][-1]["parts"][0]["text"] == "주차 되나요?"


def test_appointment_and_decline_texts_per_preset():
    appt = {
        "appointment_id": "apt-1",
        "title": "카페 미팅",
        "location": "스타벅스 창원역점",
        "start_ts": "2026-12-22T15:00:00+09:00",
        "end_ts": "2026-12-22T16:30:00+09:00",
        "user_name": "김민수",
    }
    charm = persona_mod.appointment_confirmation_text(persona_mod.DEFAULT_PERSONA, appt)
    assert "2026-12-22 (화)" in charm and "15:00~16:30" in charm and "스타벅스 창원역점" in charm
    assert "설레" in charm or "확정" in charm
    friendly = persona_mod.appointment_confirmation_text({"tone_preset": "friendly"}, appt)
    assert friendly.startswith("카페 미팅 약속이 확정되었습니다!") and "스타벅스 창원역점" in friendly
    assert persona_mod.decline_reply_text(persona_mod.DEFAULT_PERSONA) != persona_mod.decline_reply_text({"tone_preset": "friendly"})
    assert "편하실 때" in persona_mod.decline_reply_text(persona_mod.DEFAULT_PERSONA)


def test_decline_followup_text_builds_alternatives_from_goal():
    appt = {
        "appointment_id": "apt-2",
        "title": "카페 미팅",
        "location": "스타벅스 창원역점",
        "start_ts": "2026-12-24T15:00:00+09:00",
        "end_ts": "2026-12-24T16:00:00+09:00",
    }
    text = persona_mod.decline_followup_text(persona_mod.DEFAULT_PERSONA, appt)
    assert "12월 25일 (금)" in text and "12월 27일 (일)" in text
    assert "스타벅스 창원역점 말고 다른 곳도 괜찮아요" in text
    assert "어떤 날이 좋으세요" in text and "12월 24일" not in text
    # 약속 정보가 없으면 일반 표현으로 대안 제시
    generic = persona_mod.decline_followup_text(persona_mod.DEFAULT_PERSONA, None)
    assert "다음 주 화요일" in generic and "주말" in generic
    # friendly 는 대안 제시 없이 물러서기
    assert persona_mod.decline_followup_text({"tone_preset": "friendly"}, appt) == persona_mod.decline_reply_text({"tone_preset": "friendly"})
    # my_style 도 대안 제시 템플릿을 가짐
    my = persona_mod.decline_followup_text({"tone_preset": "my_style"}, appt)
    assert "12월 25일 (금)" in my, my


def test_my_style_preset_with_profile_injects_prompt_block(monkeypatch, http_mock, session):
    monkeypatch.setenv("TALKBRIDGE_GEMINI_API_KEY", "gem-style-key")
    settings = config.get_settings()
    http_mock.add("POST", ":generateContent", 200, {"candidates": [{"content": {"parts": [{"text": "좋은 하루 보내세요 ㅋㅋ"}]}}]})
    with session() as conn:
        res = engine.learn_style_profile(conn, settings, "안녕하세요 ㅋㅋ\n오늘 진짜 좋네요 ㅋㅋ\n주말에 시간 돼요?\n그니까요 ㅎㅎ")
        assert res["ok"] is True and res["tone_preset"] == "my_style"
        persona = db.get_persona(conn, "default")
        comp = persona_mod.compose_reply(conn, settings, platform="line", persona=persona, text="주차 되나요?")
        assert comp["source"] == "llm" and comp["llm_provider"] == "gemini"
        assert comp["style_clone"] is True and comp["style_applied"] == ["llm_prompt_style_clone"]
        call = http_mock.calls_to(":generateContent")[0]
        system = http_mock.json_body(call)["systemInstruction"]["parts"][0]["text"]
        assert "[말투 지문 — 내 말투 복제(Style Clone)]" in system
        assert "[실제 대화 예시 — Few-shot]" in system
        assert "안녕하세요 ㅋㅋ" in system
        assert "내 말투" in comp["reason"] or "내 말투 지문" in comp["reason"]
