"""내 말투 복제(Style Clone) — 말투 지문 추출 · Few-shot 예시 · 프롬프트 주입 · 템플릿 폴백 반영."""

from __future__ import annotations

from talkbridge_mcp import config, db, engine, persona as persona_mod, style as style_mod

SAMPLES = """안녕하세요! 오늘 날씨 진짜 좋네요ㅋㅋ
저는 커피 좋아해요 ㅋㅋ
이번 주말에 시간 돼요?
ㅎㅎ 그럼 이따 연락 주세요~~
아 맞다 내일 약속 몇 시였죠?
진짜 궁금한 거 있으면 편하게 물어보세요 ㅋㅋ
그니까요 저도 그렇게 생각해요
오늘도 좋은 하루 보내세요 ㅋㅋ"""


def test_split_samples_handles_newlines_list_and_bullets():
    assert style_mod.split_samples("안녕 ㅋㅋ\n- 오늘 좋다\n2. 진짜 좋아") == ["안녕 ㅋㅋ", "오늘 좋다", "진짜 좋아"]
    assert style_mod.split_samples(["하나", "둘", "", "중복", "중복"]) == ["하나", "둘", "중복"]
    assert style_mod.split_samples("") == []


def test_extract_style_profile_fields():
    p = style_mod.extract_style_profile(SAMPLES)
    assert p["sample_count"] == 8
    assert p["formality"] == "존댓말" and p["speech_level"] == "해요체"
    assert p["endings"][0]["ending"] == "~요" and p["endings"][0]["count"] >= 4
    assert p["laugh"]["dominant"] == "ㅋㅋ" and p["laugh"]["count"] >= 4
    assert p["laugh"]["sentence_rate"] >= 0.5
    assert any(f["word"] == "진짜" for f in p["fillers"])
    assert p["punctuation"]["period_rate"] == 0.0 and p["punctuation"]["question_rate"] > 0
    assert p["line_habits"]["avg_spaces_per_sentence"] > 0 and p["line_habits"]["spacing_style"] == "띄어쓰기 위주"
    assert 12.0 <= p["avg_sentence_chars"] <= 20.0
    assert 5 <= len(p["few_shot_examples"]) <= 10
    assert "안녕하세요! 오늘 날씨 진짜 좋네요ㅋㅋ" in p["few_shot_examples"]
    assert "ㅋㅋ" in p["summary"] and "~요" in p["summary"] and "존댓말" in p["summary"]


def test_extract_style_profile_informal_and_cute_endings():
    banmal = style_mod.extract_style_profile("오늘 뭐 함\n나 지금 집 감\n진짜 배고프다\n내일 보자")
    assert banmal["formality"] == "반말" and banmal["speech_level"] == "반말"
    endings = {e["ending"] for e in banmal["endings"]}
    assert "~함" in endings and ("~다" in endings or "~어" in endings or "~아" in endings or "~자" in endings or "~지" in endings)

    cute = style_mod.extract_style_profile("안녕하세요용\n오늘 뭐하세요용\n좋아용")
    assert cute["endings"][0]["ending"] == "~용"
    styled = style_mod.apply_style_to_text("가격은 4,900원이에요.", cute, seed_text="x")
    assert styled["text"] == "가격은 4,900원이에용." and "종결어미 ~용" in styled["applied"]


def test_apply_style_to_text_reflects_laugh_emoji_filler():
    p = style_mod.extract_style_profile(SAMPLES)
    styled = style_mod.apply_style_to_text("운영시간은 평일 09:00~18:00(주말·공휴일 휴무)입니다.", p, seed_text="운영시간이 언제인가요?")
    assert styled["text"].endswith("ㅋㅋ") and "웃음 표현 ㅋㅋ" in styled["applied"]
    assert "운영시간은 평일 09:00~18:00" in styled["text"]  # 사실은 그대로

    with_emoji = style_mod.extract_style_profile("안녕하세요 😊\n오늘도 좋아요 😊\n또 봐요 😊")
    s2 = style_mod.apply_style_to_text("가격은 4,900원입니다.", with_emoji, seed_text="가격")
    assert "😊" in s2["text"] and any("이모지" in a for a in s2["applied"])

    # 지문이 없으면 원문 그대로
    assert style_mod.apply_style_to_text("그대로", {}, seed_text="x") == {"text": "그대로", "applied": []}


def test_style_prompt_block_contains_profile_and_few_shot():
    p = style_mod.extract_style_profile(SAMPLES)
    block = style_mod.style_prompt_block(p)
    assert "[말투 지문 — 내 말투 복제(Style Clone)]" in block
    assert "[실제 대화 예시 — Few-shot]" in block
    assert "존댓말(해요체)" in block and "~요(" in block and "ㅋㅋ" in block and "진짜" in block
    assert "안녕하세요! 오늘 날씨 진짜 좋네요ㅋㅋ" in block
    assert "예시 문장을 그대로 복사하지 말고" in block
    assert style_mod.style_prompt_block({}) == ""


def test_learn_style_profile_saves_to_personas_table_and_simulate(settings, session):
    with session() as conn:
        res = engine.learn_style_profile(conn, settings, SAMPLES)
        assert res["ok"] is True and res["created"] is False
        assert res["persona"]["tone_preset"] == "my_style" and res["persona"]["has_style_profile"] is True
        assert res["sample_count"] == 8 and "ㅋㅋ" in res["summary"]

        row = db.get_persona(conn, "default")
        assert row["tone_preset"] == "my_style"
        assert row["style_profile"]["laugh"]["dominant"] == "ㅋㅋ"
        assert row["style_profile"]["endings"][0]["ending"] == "~요"
        assert len(row["few_shot_examples"]) == len(res["few_shot_examples"]) >= 5

        # LLM 없음(템플릿 폴백)에서도 말투가 반영된다
        sim = engine.simulate_reply(conn, settings, platform="line", text="운영시간이 언제인가요?")
        assert sim["decision"] == "auto_reply" and sim["reply_source"] == "faq"
        assert "ㅋㅋ" in sim["reply_text"] and "웃음 표현 ㅋㅋ" in sim["style_applied"]
        assert sim["has_style_profile"] is True and sim["style_clone"] is True
        assert sim["tone_preset"] == "my_style"

        # 시스템 프롬프트(LLM 용)에도 지문+예시가 들어간다
        prompt = persona_mod.build_system_prompt(row)
        assert "[말투 지문 — 내 말투 복제(Style Clone)]" in prompt
        assert "안녕하세요! 오늘 날씨 진짜 좋네요ㅋㅋ" in prompt
        assert "[톤 지침 — my_style]" in prompt

        # 채널 전용 페르소나에도 저장 가능
        res_line = engine.learn_style_profile(conn, settings, SAMPLES, persona_id="line", tone_preset="charming")
        assert res_line["ok"] is True and res_line["created"] is True and res_line["overlay"] is True
        assert persona_mod.resolve_persona(conn, "line")["style_profile"]["laugh"]["dominant"] == "ㅋㅋ"

        # 3줄 미만 → ValidationError / 잘못된 프리셋 → ValidationError
        assert engine.learn_style_profile(conn, settings, "한 줄\n두 줄")["error"] == "ValidationError"
        assert engine.learn_style_profile(conn, settings, SAMPLES, tone_preset="sexy")["error"] == "ValidationError"

        # JSON 배열 문자열 입력도 허용
        js = engine.learn_style_profile(conn, settings, '["안녕 ㅋㅋ", "좋아 ㅋㅋ", "또 봐 ㅋㅋ"]')
        assert js["ok"] is True and js["sample_count"] == 3
