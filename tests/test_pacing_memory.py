"""대화 호흡(pacing) · 단계(stage) · 속도 경계(step_back) · 상대 정보 메모(contact_memory)."""

from __future__ import annotations

import json

import pytest

from talkbridge_mcp import config, db, engine, guard as guard_mod, memory as memory_mod, persona as persona_mod


def _msg(event_id: str, user_id: str, text: str) -> dict:
    return {"platform": "line", "event_id": event_id, "event_type": "message", "user_id": user_id, "text": text}


# ---------------------------------------------------------------------------
# 1) 단계 기반 호흡 — 첫 인사에 절대 약속을 꺼내지 않는다
# ---------------------------------------------------------------------------
def test_first_greeting_never_proposes_appointment(settings, session):
    with session() as conn:
        for i, preset in enumerate(["charming", "sales", "friendly", "clinic", "shop", "flirt"]):
            engine.configure_persona(conn, settings, tone_preset=preset)
            r = engine.process_incoming_event(conn, settings, _msg(f"greet-{i}", f"Ugreet_{i}", "안녕하세요"))
            reply = r["reply"]["text"]
            stage = r["conversation_stage"]
            assert stage["stage"] == "rapport" and stage["turn"] == 1 and stage["pacing"] == persona_mod.TONE_PRESETS[preset]["default_pacing"]
            assert reply in persona_mod.TONE_PRESETS[preset]["stage_replies"]["rapport"]
            # 약속·만남을 꺼내는 표현이 없어야 한다(기존 "혹시 이번 주에 잠깐 볼 수 있을까요?" 금지)
            for bad in ("볼 수 있을까요", "시간 내실", "이번 주에 잠깐", "약속 잡", "예약 잡아 드릴게요!"):
                assert bad not in reply, (preset, reply)
            assert "?" in reply or "요" in reply  # 가벼운 질문으로 대화를 이어 간다


def test_explore_until_enough_turns_then_offer_and_step_back(settings, session):
    with session() as conn:
        # 기본 charming(normal=3턴): 1 인사(rapport) → 2 탐색(explore) → 3 제안 가능(ready)
        r1 = engine.process_incoming_event(conn, settings, _msg("p-1", "Upc_1", "안녕하세요"))
        assert r1["conversation_stage"]["stage"] == "rapport"
        r2 = engine.process_incoming_event(conn, settings, _msg("p-2", "Upc_1", "커피 좋아해요. 주말 오후가 편해요"))
        assert r2["conversation_stage"]["stage"] == "explore" and r2["conversation_stage"]["turn"] == 2
        assert r2["reply"]["text"] in persona_mod.TONE_PRESETS["charming"]["stage_replies"]["explore"]
        # 아직 약속을 꺼내지 않는다
        assert "이번 주" not in r2["reply"]["text"] and "약속" not in r2["reply"]["text"]
        r3 = engine.process_incoming_event(conn, settings, _msg("p-3", "Upc_1", "이번 주 토요일 오후에 시간 되세요?"))
        assert r3["conversation_stage"]["stage"] == "ready" and r3["conversation_stage"]["turn"] == 3
        expected_offer = [t.format(**persona_mod.appointment_offer_values(None)) for t in persona_mod.TONE_PRESETS["charming"]["stage_replies"]["offer"]]
        assert r3["reply"]["text"] in expected_offer
        assert "편하신 때" in r3["reply"]["text"] or "이번 주말" in r3["reply"]["text"]

        # 속도 경계 표현 — "뭘 벌써봐요 너무 급하시네요" → 한 발 물러선다
        boundary_detected = r3["conversation_stage"]
        del boundary_detected
        r4 = engine.process_incoming_event(conn, settings, _msg("p-4", "Upc_1", "뭘 벌써봐요 너무 급하시네요"))
        assert r4["conversation_stage"]["stage"] == "step_back" and r4["conversation_stage"]["boundary"] is True
        assert r4["reply"]["text"] in persona_mod.TONE_PRESETS["charming"]["stage_replies"]["step_back"]
        for bad in ("시간 내실", "만나요", "약속", "이번 주"):
            assert bad not in r4["reply"]["text"]
        # 경계 표현 뒤에는 뜸을 더 들인다(+2턴 → 다음 발화는 여전히 explore)
        r5 = engine.process_incoming_event(conn, settings, _msg("p-5", "Upc_1", "주말엔 카페에서 책 읽어요"))
        assert r5["conversation_stage"]["stage"] == "explore" and r5["conversation_stage"]["recent_boundary"] is True
        assert r5["conversation_stage"]["effective_threshold"] == 7  # 경계 발화(4번째) + 3 — 뒤 2턴은 더 뜸을 들인다


def test_pacing_defaults_and_user_override(settings, session):
    with session() as conn:
        res = engine.configure_persona(conn, settings, tone_preset="clinic")
        assert res["persona"]["effective_pacing"] == "fast" and res["pacing_info"]["default_for_preset"] == "fast"
        assert res["pacing_info"]["options"] == ["fast", "normal", "slow"] and res["pacing_info"]["min_turns"] == {"fast": 1, "normal": 3, "slow": 5}
        res_f = engine.configure_persona(conn, settings, tone_preset="flirt")
        assert res_f["persona"]["effective_pacing"] == "slow"
        res_s = engine.configure_persona(conn, settings, tone_preset="sales")
        assert res_s["persona"]["effective_pacing"] == "normal"
        res_fr = engine.configure_persona(conn, settings, tone_preset="friendly")
        assert res_fr["persona"]["effective_pacing"] == "normal"
        # 사용자가 직접 고른 호흡이 컨셉 기본값보다 우선
        res_over = engine.configure_persona(conn, settings, tone_preset="clinic", pacing="slow")
        assert res_over["pacing_info"]["selected"] == "slow" and res_over["pacing_info"]["effective"] == "slow"
        bad = engine.configure_persona(conn, settings, pacing="turbo")
        assert bad["ok"] is False and any("pacing" in e for e in bad["errors"])

        # clinic(fast): 인사만 있으면 rapport, 구체 예약 문의는 첫 발화부터 바로 안내(ready)
        engine.configure_persona(conn, settings, tone_preset="clinic")
        r_greet = engine.process_incoming_event(conn, settings, _msg("c-g", "Ucf_1", "안녕하세요"))
        assert r_greet["conversation_stage"]["stage"] == "rapport"
        r_book = engine.process_incoming_event(conn, settings, _msg("c-b", "Ucf_2", "피부과 처음인데 예약 가능한 시간 있나요?"))
        assert r_book["conversation_stage"]["stage"] == "ready" and r_book["conversation_stage"]["pacing"] == "fast"
        assert "예약" in r_book["reply"]["text"]

        # flirt(slow): 4턴까지는 explore, 5턴째에 ready
        engine.configure_persona(conn, settings, tone_preset="flirt")
        texts = ["안녕하세요 ㅋㅋ", "오늘 좀 피곤했어요", "주말엔 보통 집에서 쉬어요", "영화 보는 거 좋아해요", "이번 주말에 시간 돼요?"]
        stages = []
        for i, t in enumerate(texts, 1):
            r = engine.process_incoming_event(conn, settings, _msg(f"f-{i}", "Ufl_1", t))
            stages.append(r["conversation_stage"]["stage"])
        assert stages[0] == "rapport" and stages[1] == "explore" and stages[2] == "explore" and stages[3] == "explore"
        assert stages[4] == "ready"


def test_offer_template_uses_appointment_goal_and_ready_fallback(settings, session):
    with session() as conn:
        # direct 로 small talk 없이 3턴을 채운 뒤 목표가 있으면 그 일시·장소를 제안 템플릿에 채운다
        engine.set_appointment_goal(conn, settings, platform="line", user_id="Uof_1", title="상담", date="2026-12-26", time_start="15:00", location="센텀 카페")
        for i, t in enumerate(["안녕하세요", "커피 좋아해요", "주말 오후가 편해요"], 1):
            engine.process_incoming_event(conn, settings, _msg(f"of-{i}", "Uof_1", t))
        r = engine.process_incoming_event(conn, settings, _msg("of-4", "Uof_1", "그럼 언제 만날까요?"))
        assert r["conversation_stage"]["stage"] == "ready"
        reply = r["reply"]["text"]
        assert reply in [t.format(**persona_mod.appointment_offer_values(db.get_proposed_appointment(conn, "line:Uof_1"))) for t in persona_mod.TONE_PRESETS["charming"]["stage_replies"]["offer"]]
        assert "2026-12-26 (토) 15:00" in reply and "센텀 카페" in reply


# ---------------------------------------------------------------------------
# 2) 속도 경계 + 약속 목표(proposed) — 밀지 않고 한 발 물러선다
# ---------------------------------------------------------------------------
def test_proposed_goal_pace_boundary_steps_back_instead_of_pushing(settings, session):
    with session() as conn:
        goal = engine.set_appointment_goal(conn, settings, platform="line", user_id="Upace_1", title="카페 미팅", date="2026-12-24", time_start="15:00", location="스타벅스")
        assert goal["ok"] is True
        r = engine.process_incoming_event(conn, settings, _msg("pb-1", "Upace_1", "뭘 벌써봐요 너무 급하시네요"))
        assert r["action"] == "appointment_step_back" and r["reason"] == "pace_boundary_detected"
        assert r["pace_boundary"]["boundary"] is True
        assert r["reply"]["text"] in persona_mod.TONE_PRESETS["charming"]["stage_replies"]["step_back"]
        assert r["reply"]["source"] == "appointment_pace_boundary"
        appt = db.get_appointment(conn, goal["appointment"]["appointment_id"])
        assert appt["status"] == "proposed" and appt["meta"]["pace_backoffs"] == 1  # 목표는 유지하되 밀지 않는다

        # 시뮬레이터도 step_back 으로 판정
        engine.set_appointment_goal(conn, settings, platform="line", user_id="Upace_2", title="카페 미팅", date="2026-12-24", time_start="15:00", location="스타벅스")
        sim = engine.simulate_reply(conn, settings, platform="line", text="아직은 좀 부담스러워요", conversation_id="line:Upace_2")
        assert sim["decision"] == "step_back" and sim["would_step_back"] is True
        assert sim["conversation_stage"]["stage"] == "step_back"

        # 반대로 일반 망설임("그날은 어려워요")은 기존처럼 적극 클로징 대안 제시
        engine.set_appointment_goal(conn, settings, platform="line", user_id="Upace_3", title="카페 미팅", date="2026-12-24", time_start="15:00", location="스타벅스")
        r2 = engine.process_incoming_event(conn, settings, _msg("pb-2", "Upace_3", "그날은 어려워요"))
        assert r2["action"] == "appointment_declined_followup"


# ---------------------------------------------------------------------------
# 3) 상대 정보 메모(contact_memory) — 자동 추출·축적·노출
# ---------------------------------------------------------------------------
def test_contact_memory_extract_and_accumulate(settings, session):
    items = memory_mod.extract_contact_memories("저는 개발자예요. 커피 좋아해요. 주말 오후가 편하고 부산 해운대 쪽이에요. 강아지도 키워요.")
    pairs = {(i["category"], i["value"]) for i in items}
    assert ("job", "개발자") in pairs
    assert ("interest", "커피") in pairs
    assert ("location", "부산") in pairs or ("location", "해운대") in pairs
    assert ("pet", "강아지") in pairs
    assert any(c == "preferred_time" and "주말 오후" in v for c, v in pairs)
    assert len({v for _, v in pairs}) == len(pairs)  # 같은 값이 여러 카테고리에 중복되지 않는다
    assert memory_mod.extract_contact_memories("") == []
    assert memory_mod.extract_contact_memories("안녕하세요") == []

    with session() as conn:
        r1 = engine.process_incoming_event(conn, settings, _msg("m-1", "Umem_1", "안녕하세요, 저는 디자이너예요. 와인 좋아해요. 평일 저녁이 편해요."))
        assert r1["contact_memory"]["count"] >= 3
        new_cats = {i["category"] for i in r1["contact_memory"]["new"]}
        assert {"job", "interest", "preferred_time"} <= new_cats
        r2 = engine.process_incoming_event(conn, settings, _msg("m-2", "Umem_1", "와인 좋아해요 정말"))
        # 이미 아는 정보는 중복 저장하지 않는다(mentions 만 증가)
        assert r2["contact_memory"]["new"] == [] and r2["contact_memory"]["count"] == r1["contact_memory"]["count"]
        hist = engine.get_conversation_history(conn, settings, conversation_id="line:Umem_1")
        assert hist["contact_memory"]["count"] >= 3
        assert any("직업: 디자이너" in t for t in hist["contact_memory"]["tags"]) or "디자이너" in hist["contact_memory"]["summary"]
        listed = engine.list_conversations(conn, settings, platform="line")
        conv = next(c for c in listed["conversations"] if c["conversation_id"] == "line:Umem_1")
        assert conv["memory_count"] >= 3 and conv["memory_tags"] and "디자이너" in conv["memory_summary"]

        # simulate_reply 는 DB 변경 없이 추출 미리보기 + 기존 메모를 보여 준다
        before = db.count_contact_memory(conn, "line:Umem_1")
        sim = engine.simulate_reply(conn, settings, platform="line", text="주말엔 캠핑 가는 걸 좋아해요", conversation_id="line:Umem_1")
        assert sim["contact_memory"]["extracted"] and any(i["value"] == "캠핑" for i in sim["contact_memory"]["extracted"])
        assert sim["contact_memory"]["known"]["count"] == before
        assert db.count_contact_memory(conn, "line:Umem_1") == before

        # 도구: list_contact_memory · delete_contact_memory
        mem_list = engine.list_contact_memory(conn, settings, conversation_id="line:Umem_1")
        assert mem_list["ok"] is True and mem_list["count"] == before and mem_list["grouped"]
        assert mem_list["category_labels"]["job"] == "직업"
        target = mem_list["items"][0]
        deleted = engine.delete_contact_memory(conn, settings, target["memory_id"])
        assert deleted["ok"] is True and deleted["deleted"] is True
        assert db.count_contact_memory(conn, "line:Umem_1") == before - 1
        missing = engine.delete_contact_memory(conn, settings, 999999)
        assert missing["ok"] is False and missing["error"] == "ContactMemoryNotFound"

        # 요약 보고서에 상대 정보 메모 섹션이 들어간다
        rep = engine.summarize_conversation_report(conn, settings, "line:Umem_1")
        assert rep["ok"] is True and "## 2. 상대 정보 메모 (contact_memory)" in rep["markdown"]
        assert "디자이너" in rep["markdown"] and rep["summary"]["contact_memory"]["count"] == before - 1


# ---------------------------------------------------------------------------
# 4) LLM 프롬프트에 대화 단계 + 상대 정보 메모가 주입된다
# ---------------------------------------------------------------------------
def test_llm_system_prompt_includes_stage_guidance_and_contact_memory(settings, session, monkeypatch):
    captured: dict = {}

    def fake_gemini(s, system_prompt, messages, timeout):
        captured["system"] = system_prompt
        captured["messages"] = messages
        return "안녕하세요! 오늘 하루는 어떠셨어요? 😊"

    monkeypatch.setattr(persona_mod, "_llm_gemini", fake_gemini)
    monkeypatch.setenv("TALKBRIDGE_GEMINI_API_KEY", "gemini-test-key")
    s2 = config.get_settings()
    with session() as conn:
        # 1번째 메시지 — 인사만 → 첫 인사·라포 지침 (아직 상대 정보 없음)
        engine.process_incoming_event(conn, s2, _msg("llm-0", "Ullm_1", "안녕하세요"))
        sys0 = captured["system"]
        assert "[대화 단계 — 첫 인사·라포]" in sys0
        assert "절대 바로 약속·예약·만남 시간이나 장소를 꺼내지 마라" in sys0
        assert "아직 파악한 상대 정보가 없다" in sys0
        # 2번째 메시지 — 관심사·직업·선호 시간 언급 → 탐색 지침 + 상대 정보 메모 주입
        r2 = engine.process_incoming_event(conn, s2, _msg("llm-1", "Ullm_1", "저는 간호사예요. 조용한 카페 좋아해요. 주말 오후가 편해요"))
        assert r2["compose"]["llm_used"] is True and r2["reply"]["text"].startswith("안녕하세요!")
        sys2 = captured["system"]
        assert "[대화 단계 — 탐색·티키타카" in sys2 and "약속 날짜·시간·장소를 제안하거나 재촉하지 마라" in sys2
        assert "[상대 정보 메모 — contact_memory" in sys2 and "간호사" in sys2 and "주말 오후" in sys2
        # 4번째 메시지 — 경계 표현 → 한 발 물러서기 지침
        engine.process_incoming_event(conn, s2, _msg("llm-2", "Ullm_1", "조용한 곳이 좋아요"))
        engine.process_incoming_event(conn, s2, _msg("llm-3", "Ullm_1", "아직은 좀 부담스러워요"))
        sys3 = captured["system"]
        assert "[대화 단계 — 한 발 물러서기" in sys3 and "절대 약속·예약·만남을 다시 밀어붙이지 마라" in sys3

        # build_stage_guidance 직접 확인 (명시적 pacing slow)
        g = persona_mod.build_stage_guidance(
            guard_mod.detect_conversation_stage("주말에 시간 돼요?", prior_customer_texts=["안녕", "뭐 해요", "커피 좋아해요"], pacing="slow"),
            {"tone_preset": "flirt", "pacing": "slow"},
            {"count": 1, "summary": "관심사: 커피"},
        )
        assert "고객 발화 4번째" in g and "최소 5번째부터" in g and "관심사: 커피" in g

        # 5턴 이상 + 구체 문의 → 제안 가능 지침
        g2 = persona_mod.build_stage_guidance(
            guard_mod.detect_conversation_stage("그럼 언제 만날까요?", prior_customer_texts=["a", "b"], pacing="normal"),
            {"tone_preset": "charming"},
            None,
        )
        assert "[대화 단계 — 제안 가능 (고객 발화 3번째" in g2 and "아직 파악한 상대 정보가 없다" in g2


def test_stage_helpers_edge_cases():
    assert guard_mod.is_greeting_only("안녕하세요") and guard_mod.is_greeting_only("ㅎㅇ!") and guard_mod.is_greeting_only("하이요")
    assert not guard_mod.is_greeting_only("안녕하세요, 서비스가 궁금해서요")
    for phrase in ("너무 급하시네요", "벌써요?", "부담스러워요", "천천히 해요", "아직은 빨라요"):
        assert guard_mod.detect_pace_boundary(phrase)["boundary"] is True, phrase
    for phrase in ("좋아요", "이번 주 토요일 가능해요?", "가격이 궁금해요"):
        assert guard_mod.detect_pace_boundary(phrase)["boundary"] is False, phrase
    assert guard_mod.has_schedule_intent("이번 주에 시간 되세요?") and guard_mod.has_schedule_intent("예약하고 싶어요")
    assert not guard_mod.has_schedule_intent("오늘 날씨 좋네요")
    info = guard_mod.detect_conversation_stage("안녕하세요", prior_customer_texts=[], pacing="fast")
    assert info["stage"] == "rapport" and info["threshold"] == 1
    info2 = guard_mod.detect_conversation_stage("예약 가능한 시간 있나요?", prior_customer_texts=[], pacing="fast")
    assert info2["stage"] == "ready" and info2["schedule_intent"] is True
    info3 = guard_mod.detect_conversation_stage("예약 가능한 시간 있나요?", prior_customer_texts=[], pacing="normal")
    assert info3["stage"] == "explore"
