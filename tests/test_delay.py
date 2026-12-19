"""자연스러운 랜덤 응답 지연 — 범위 · 글자수 가산 · LINE replyToken 안전 상한 · TEST_NO_SLEEP · 페르소나 프로파일."""

from __future__ import annotations

import random

from talkbridge_mcp import config, delay as delay_mod


def test_delay_defaults(settings):
    assert settings.x_delay_min_s == 5.0 and settings.x_delay_max_s == 25.0
    assert settings.line_delay_min_s == 1.5 and settings.line_delay_max_s == 8.0
    assert settings.typing_cps == 12.0
    assert settings.line_reply_token_safe_max_s == 20.0
    assert settings.test_no_sleep is True  # conftest 기본값


def test_random_delay_stays_within_platform_bounds(settings):
    rng = random.Random(12345)
    line_vals = []
    x_vals = []
    for i in range(300):
        d_line = delay_mod.compute_reply_delay("line", "안녕하세요!" * (i % 20), settings, rng=rng)
        d_x = delay_mod.compute_reply_delay("x", "안녕하세요!" * (i % 20), settings, rng=rng)
        assert 1.5 <= d_line["scheduled_delay_s"] <= 8.0
        assert 5.0 <= d_x["scheduled_delay_s"] <= 25.0
        assert d_line["min_s"] == 1.5 and d_line["max_s"] == 8.0
        assert d_x["min_s"] == 5.0 and d_x["max_s"] == 25.0
        assert d_line["source"] == "random" and d_x["source"] == "random"
        line_vals.append(d_line["scheduled_delay_s"])
        x_vals.append(d_x["scheduled_delay_s"])
    # "답변을 하는 속도가 약간 제각각" — 같은 설정에서도 값이 다양해야 한다
    assert max(line_vals) - min(line_vals) > 2.0
    assert max(x_vals) - min(x_vals) > 8.0
    assert len(set(line_vals)) > 50 and len(set(x_vals)) > 50


def test_typing_add_grows_with_text_length_and_clamps(settings):
    short = delay_mod.compute_reply_delay("line", "네", settings, rng=random.Random(7))
    long = delay_mod.compute_reply_delay("line", "좋은 질문이에요! " * 40, settings, rng=random.Random(7))
    assert short["typing_add_s"] < long["typing_add_s"]
    assert short["text_length"] == 1 and long["text_length"] > 200
    # 같은 난수 시드에서 글자 수 가산만큼 더 길게(또는 클램프 상한 동일)
    assert long["raw_delay_s"] >= short["raw_delay_s"]
    # 상한(max) 내로 클램프 — 아주 긴 텍스트도 max 를 넘지 않는다
    huge = delay_mod.compute_reply_delay("line", "가" * 5000, settings, rng=random.Random(7))
    assert huge["typing_add_s"] == (8.0 - 1.5) * 0.5  # window 의 절반에서 캡
    assert huge["scheduled_delay_s"] <= 8.0
    assert huge["clamped"] in (True, False) and huge["scheduled_delay_s"] <= huge["max_s"] + 1e-9

    x_huge = delay_mod.compute_reply_delay("x", "가" * 5000, settings, rng=random.Random(7))
    assert x_huge["typing_add_s"] == (25.0 - 5.0) * 0.5
    assert 5.0 <= x_huge["scheduled_delay_s"] <= 25.0


def test_typing_cps_env_override(monkeypatch):
    monkeypatch.setenv("TALKBRIDGE_TYPING_CPS", "24")
    settings = config.get_settings()
    d = delay_mod.compute_reply_delay("line", "가" * 48, settings, rng=random.Random(1))
    assert d["typing_cps"] == 24.0
    assert d["typing_add_s"] == 2.0  # 48 / 24
    profile = delay_mod.resolve_reply_speed("line", settings)
    assert profile["typing_cps"] == 24.0


def test_delay_override_zero_and_fixed(settings):
    d0 = delay_mod.compute_reply_delay("x", "아무 문장", settings, override=0)
    assert d0["scheduled_delay_s"] == 0.0 and d0["delay_s"] == 0.0
    assert d0["source"] == "override" and d0["delay_override"] == 0.0
    d1 = delay_mod.compute_reply_delay("line", "아무 문장", settings, override=2.5)
    assert d1["scheduled_delay_s"] == 2.5 and d1["source"] == "override"
    assert d1["use_push_fallback"] is False


def test_line_reply_token_safe_upper_bound_default(settings):
    rng = random.Random(99)
    for _ in range(300):
        d = delay_mod.compute_reply_delay("line", "가" * rng.randint(1, 400), settings, rng=rng)
        assert d["channel_hint"] == "reply_token"
        assert d["use_push_fallback"] is False
        assert d["scheduled_delay_s"] <= settings.line_reply_token_safe_max_s
        assert d["line_reply_token_safe_max_s"] == 20.0


def test_line_push_fallback_only_when_delay_exceeds_reply_token_safe_max(monkeypatch):
    monkeypatch.setenv("TALKBRIDGE_LINE_DELAY_MIN_S", "1.5")
    monkeypatch.setenv("TALKBRIDGE_LINE_DELAY_MAX_S", "60")
    settings = config.get_settings()
    rng = random.Random(2026)
    saw_push = False
    saw_reply = False
    for _ in range(400):
        d = delay_mod.compute_reply_delay("line", "가" * rng.randint(0, 100), settings, rng=rng)
        assert 1.5 <= d["scheduled_delay_s"] <= 60.0
        if d["scheduled_delay_s"] > settings.line_reply_token_safe_max_s:
            assert d["use_push_fallback"] is True and d["channel_hint"] == "push"
            saw_push = True
        else:
            assert d["use_push_fallback"] is False and d["channel_hint"] == "reply_token"
            saw_reply = True
    assert saw_push and saw_reply
    # push 폴백이 아닌 모든 응답은 안전 상한 이내
    assert delay_mod.resolve_reply_speed("line", settings)["push_fallback_above_s"] == 20.0


def test_apply_delay_respects_test_no_sleep(settings):
    calls: list[float] = []
    res = delay_mod.apply_delay(4.2, settings, sleep_fn=lambda s: calls.append(s))
    assert res["skipped"] is True and res["reason"] == "TALKBRIDGE_TEST_NO_SLEEP=1"
    assert calls == []  # 20초씩 기다리지 않는다
    assert res["scheduled_delay_s"] == 4.2

    zero = delay_mod.apply_delay(0, settings, sleep_fn=lambda s: calls.append(s))
    assert zero["skipped"] is True and zero["reason"] == "zero_delay" and calls == []


def test_apply_delay_sleeps_when_no_sleep_flag_off(monkeypatch):
    monkeypatch.delenv("TALKBRIDGE_TEST_NO_SLEEP")
    settings = config.get_settings()
    assert settings.test_no_sleep is False
    calls: list[float] = []
    res = delay_mod.apply_delay(3.5, settings, sleep_fn=lambda s: calls.append(s))
    assert res["skipped"] is False and res["slept_s"] == 3.5
    assert calls == [3.5]


def test_persona_speed_profile_overrides_platform_bounds(settings):
    persona = {"persona_id": "line", "delay_min_s": 2.0, "delay_max_s": 4.0, "typing_cps": 20.0}
    speed = delay_mod.resolve_reply_speed("line", settings, persona)
    assert speed["min_s"] == 2.0 and speed["max_s"] == 4.0 and speed["typing_cps"] == 20.0
    assert speed["source"] == "persona:line"
    assert speed["reply_path_max_s"] == 4.0
    rng = random.Random(5)
    for _ in range(100):
        d = delay_mod.compute_reply_delay("line", "안녕하세요 반가워요!", settings, persona=persona, rng=rng)
        assert 2.0 <= d["scheduled_delay_s"] <= 4.0
        assert d["typing_cps"] == 20.0
        assert d["reply_speed"]["source"] == "persona:line"
    # X 는 페르소나 오버라이드가 없으면 기본값 유지
    x_speed = delay_mod.resolve_reply_speed("x", settings)
    assert x_speed["min_s"] == 5.0 and x_speed["max_s"] == 25.0


def test_env_delay_bounds_swap_when_inverted(monkeypatch):
    monkeypatch.setenv("TALKBRIDGE_LINE_DELAY_MIN_S", "9")
    monkeypatch.setenv("TALKBRIDGE_LINE_DELAY_MAX_S", "3")
    settings = config.get_settings()
    assert settings.line_delay_min_s == 3.0 and settings.line_delay_max_s == 9.0
