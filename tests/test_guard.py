"""가드 — PII·금칙어 마스킹, 에스컬레이션 트리거, 약속 수락 감지, 킬 스위치, 쿨다운."""

from __future__ import annotations

from datetime import timedelta

from talkbridge_mcp import config, db, guard as guard_mod
from talkbridge_mcp.util import now_iso, now_kst


def test_mask_pii_types_and_labels():
    text = "연락처는 010-1234-5678 이고 이메일은 Hong.Gil@Example.com 이에요. 주민번호 900101-1234567, 카드 4111-1111-1111-1111"
    res = guard_mod.mask_pii(text)
    masked = res["text"]
    assert "010-1234-5678" not in masked and "[전화번호 마스킹]" in masked
    assert "Hong.Gil@Example.com" not in masked and "[이메일 마스킹]" in masked
    assert "900101-1234567" not in masked and "[주민번호 마스킹]" in masked
    assert "4111-1111-1111-1111" not in masked and "[카드번호 마스킹]" in masked
    types = {f["type"] for f in res["findings"]}
    assert types == {"phone", "email", "rrn", "card"}
    assert res["masked"] is True and res["count"] == 4

    # 공백/국제번호/붙여쓴 번호
    assert guard_mod.mask_pii("01012345678")["masked"] is True
    assert guard_mod.mask_pii("+82 10-9876-5432")["masked"] is True
    assert guard_mod.mask_pii("4111 1111 1111 1111")["masked"] is True
    assert guard_mod.mask_pii("02-123-4567")["masked"] is True


def test_mask_pii_does_not_touch_normal_text():
    for text in ("2026-12-19 약속", "가격은 4,900원입니다", "운영시간 09:00~18:00", "평일 1~2일 이내 출고", "주문번호 12345"):
        res = guard_mod.mask_pii(text)
        assert res["masked"] is False, text
        assert res["text"] == text


def test_sanitize_incoming_triggers_and_masking():
    persona = {"banned_words": ["불법", "도박"]}

    refund = guard_mod.sanitize_incoming("어제 결제한 상품을 환불하고 싶어요", persona)
    assert refund["trigger_types"] == ["refund"]
    assert refund["masked_text"] == "어제 결제한 상품을 환불하고 싶어요"  # 트리거 단어는 마스킹 대상 아님

    pay = guard_mod.sanitize_incoming("결제가 두 번 됐어요 이중결제 같아요", persona)
    assert "payment_error" in pay["trigger_types"]

    dispute = guard_mod.sanitize_incoming("소비자원에 신고하겠습니다", persona)
    assert "dispute" in dispute["trigger_types"]

    abuse = guard_mod.sanitize_incoming("ㅅㅂ 뭐 이딴 앱이 다 있어", persona)
    assert "abuse" in abuse["trigger_types"]
    assert "ㅅㅂ" not in abuse["masked_text"] and "***" in abuse["masked_text"]
    assert abuse["abuse_hits"] == ["ㅅㅂ"]

    banned = guard_mod.sanitize_incoming("여기 도박 사이트 있나요", persona)
    assert "banned_word" in banned["trigger_types"]
    assert "도박" not in banned["masked_text"] and "***" in banned["masked_text"]

    pii = guard_mod.sanitize_incoming("제 번호 010-1234-5678 이메일 a@b.com 입니다", persona)
    assert "pii" in pii["trigger_types"]
    assert pii["pii_masked"] is True
    assert "010-1234-5678" not in pii["masked_text"] and "a@b.com" not in pii["masked_text"]

    benign = guard_mod.sanitize_incoming("운영시간이 언제인가요?", persona)
    assert benign["trigger_types"] == [] and benign["masked_text"] == "운영시간이 언제인가요?"
    assert benign["masked"] is False


def test_sanitize_outbound_masks_and_truncates():
    persona = {"banned_words": ["사기꾼"]}
    out = guard_mod.sanitize_outbound("그건 사기꾼 같은 말이에요. fuck", persona, max_chars=100)
    assert "사기꾼" not in out and "fuck" not in out.lower() and "***" in out
    long_out = guard_mod.sanitize_outbound("가" * 50, persona, max_chars=20)
    assert len(long_out) == 20 and long_out.endswith("…")


def test_detect_appointment_acceptance():
    yes = guard_mod.detect_appointment_acceptance("네 좋아요! 그때 뵐게요 😊")
    assert yes["accepted"] is True and yes["negative"] is False
    assert "좋아요" in yes["matched"]

    yes_time = guard_mod.detect_appointment_acceptance("네 좋아요, 내일 3시에 뵐게요")
    assert yes_time["accepted"] is True and yes_time["has_time_hint"] is True
    assert any("3시" in t for t in yes_time["time_hints"]) and any("내일" in t for t in yes_time["time_hints"])

    ok = guard_mod.detect_appointment_acceptance("오케이, 15:30에 봬요")
    assert ok["accepted"] is True and any("15:30" in t for t in ok["time_hints"])

    no = guard_mod.detect_appointment_acceptance("그 시간은 어려워요. 다른 시간으로 해요")
    assert no["accepted"] is False and no["negative"] is True
    assert any("어려워" in m for m in no["matched"])

    conflict = guard_mod.detect_appointment_acceptance("좋아요 라고 하고 싶지만 그날은 안 돼요")
    assert conflict["accepted"] is False and conflict["negative"] is True

    neutral = guard_mod.detect_appointment_acceptance("가격 문의드립니다")
    assert neutral["accepted"] is False and neutral["negative"] is False and neutral["matched"] == []


def test_kill_switch_reasons_env_stopfile_and_db(monkeypatch, settings, session):
    with session() as conn:
        assert guard_mod.kill_switch_reasons(conn, settings) == []
        db.set_state(conn, "kill_switch", "1")
        db.set_state(conn, "kill_switch_reason", "점검")
        reasons = guard_mod.kill_switch_reasons(conn, settings)
        assert any("set_kill_switch" in r and "점검" in r for r in reasons)
        db.set_state(conn, "kill_switch", "0")

    monkeypatch.setenv("TALKBRIDGE_KILL_SWITCH", "1")
    s2 = config.get_settings()
    with session() as conn:
        assert any("TALKBRIDGE_KILL_SWITCH=1" in r for r in guard_mod.kill_switch_reasons(conn, s2))
    monkeypatch.delenv("TALKBRIDGE_KILL_SWITCH")

    stop = settings.stop_file
    stop.parent.mkdir(parents=True, exist_ok=True)
    stop.write_text("stop", encoding="utf-8")
    s3 = config.get_settings()
    assert s3.stop_file_active() is True
    with session() as conn:
        assert any("STOP 파일" in r for r in guard_mod.kill_switch_reasons(conn, s3))
    stop.unlink()
    assert config.get_settings().stop_file_active() is False


def test_check_cooldown_blocks_recent_auto_reply(monkeypatch, session):
    monkeypatch.setenv("TALKBRIDGE_COOLDOWN_SEC", "20")
    settings = config.get_settings()
    with session() as conn:
        conv = {"conversation_id": "line:U1", "last_auto_reply_ts": (now_kst() - timedelta(seconds=5)).isoformat(timespec="seconds")}
        res = guard_mod.check_cooldown(conn, settings, conversation=conv, platform="line", user_id="U1")
        assert res["blocked"] is True and res["cooldown_sec"] == 20 and res["remaining_s"] > 10
        old = {"conversation_id": "line:U1", "last_auto_reply_ts": (now_kst() - timedelta(seconds=60)).isoformat(timespec="seconds")}
        res2 = guard_mod.check_cooldown(conn, settings, conversation=old, platform="line", user_id="U1")
        assert res2["blocked"] is False
        none = {"conversation_id": "line:U2", "last_auto_reply_ts": ""}
        assert guard_mod.check_cooldown(conn, settings, conversation=none, platform="line", user_id="U2")["blocked"] is False

    # 쿨다운 0 이면 항상 통과(conftest 기본)
    monkeypatch.setenv("TALKBRIDGE_COOLDOWN_SEC", "0")
    s0 = config.get_settings()
    with session() as conn:
        conv = {"conversation_id": "line:U1", "last_auto_reply_ts": now_iso()}
        assert guard_mod.check_cooldown(conn, s0, conversation=conv, platform="line", user_id="U1")["blocked"] is False


def test_detect_appointment_acceptance_soft_decline_and_opt_out():
    """가벼운 망설임·거절(soft_decline)과 명시적 수신거부(opt_out)를 구분한다."""
    soft = guard_mod.detect_appointment_acceptance("그날은 어려워요. 다른 시간으로 해주세요")
    assert soft["negative"] is True and soft["soft_decline"] is True and soft["opt_out"] is False
    assert soft["accepted"] is False and soft["opt_out_matched"] == []

    for phrase in ("관심 없어요. 연락하지 마세요", "수신거부할게요", "그만 보내세요", "스팸 신고할게요", "not interested", "unsubscribe please", "do not contact me", "leave me alone"):
        r = guard_mod.detect_appointment_acceptance(phrase)
        assert r["opt_out"] is True and r["negative"] is True and r["soft_decline"] is False and r["accepted"] is False, phrase
        assert r["opt_out_matched"], phrase

    # 좋아요 + 거절 혼합은 수락 아님(기존 규칙 유지)
    mix = guard_mod.detect_appointment_acceptance("좋아요 라고 하고 싶지만 연락하지 마세요")
    assert mix["accepted"] is False and mix["opt_out"] is True
