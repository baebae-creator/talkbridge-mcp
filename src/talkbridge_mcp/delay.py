"""사람처럼 자연스러운 랜덤 응답 지연(Jitter + Typing Delay).

"답변을 하는 속도가 약간 제각각이어야 해" — 봇처럼 0초 만에 즉시 답하지 않고,
플랫폼별 [min, max] 범위 안에서 랜덤 지터를 뽑고, 답변 글자 수에 따른 타이핑 시간을
약간 더한 뒤 상한(max) 안으로 클램프합니다.

  delay = clamp( jitter + typing_add , min, max )
  jitter     ~ U[min, max - typing_add]     (typing_add 가 window 의 절반을 넘지 않게 제한)
  typing_add = min( len(text) / TYPING_CPS , (max - min) * 0.5 )

플랫폼별 기본 범위 (.env.example · config.py):
  TALKBRIDGE_X_DELAY_MIN_S=5.0     TALKBRIDGE_X_DELAY_MAX_S=25.0
  TALKBRIDGE_LINE_DELAY_MIN_S=1.5  TALKBRIDGE_LINE_DELAY_MAX_S=8.0
  TALKBRIDGE_KAKAO_DELAY_MIN_S=0.5 TALKBRIDGE_KAKAO_DELAY_MAX_S=2.5
    → 카카오 i 오픈빌더 스킬은 5초 안에 응답해야 해서 계산 범위를 짧게 두고, 스킬 응답은 즉시 돌려줍니다.
  TALKBRIDGE_TYPING_CPS=12.0
  TALKBRIDGE_LINE_REPLY_TOKEN_SAFE_MAX_S=20.0
    → LINE replyToken 은 유효 시간이 짧습니다(통상 수십 초). 안전 상한(기본 20초)을 넘는
      지연이 계산되면 reply 대신 push 폴백을 고르도록 use_push_fallback=True 로 표시합니다.
      기본 LINE 범위(1.5~8초)는 항상 안전 상한 안쪽이라 reply(무료)로 나갑니다.

테스트: TALKBRIDGE_TEST_NO_SLEEP=1 이면 실제 sleep 을 건너뛰고 계산값만 기록합니다.
       함수 인자 delay_override(예: 0)로 지연을 고정할 수도 있습니다.

페르소나별 속도 프로파일: configure_persona(delay_min_s=..., delay_max_s=..., typing_cps=...)
  — 지정된 값이 플랫폼 기본값을 덮어씁니다(채널별 persona_id='line' / 'x' 로 채널별 조정 가능).
"""

from __future__ import annotations

import random
import time
from typing import Any, Optional

from . import config

DEFAULT_RNG = random.Random()


def _bounds(platform: str, settings: Any, persona: Optional[dict[str, Any]] = None) -> tuple[float, float, float, str]:
    """(min_s, max_s, typing_cps, source) — 페르소나 오버라이드 > 플랫폼 기본값."""
    p = str(platform or "").lower()
    if p == "line":
        min_s = float(getattr(settings, "line_delay_min_s", config.DEFAULT_LINE_DELAY_MIN_S))
        max_s = float(getattr(settings, "line_delay_max_s", config.DEFAULT_LINE_DELAY_MAX_S))
    elif p == "kakao_biz":
        min_s = float(getattr(settings, "kakao_delay_min_s", config.DEFAULT_KAKAO_DELAY_MIN_S))
        max_s = float(getattr(settings, "kakao_delay_max_s", config.DEFAULT_KAKAO_DELAY_MAX_S))
    else:
        min_s = float(getattr(settings, "x_delay_min_s", config.DEFAULT_X_DELAY_MIN_S))
        max_s = float(getattr(settings, "x_delay_max_s", config.DEFAULT_X_DELAY_MAX_S))
    cps = float(getattr(settings, "typing_cps", config.DEFAULT_TYPING_CPS))
    source = "env_default"

    if persona:
        p_min = persona.get("delay_min_s")
        p_max = persona.get("delay_max_s")
        p_cps = persona.get("typing_cps")
        overridden = False
        if p_min is not None:
            min_s = float(p_min)
            overridden = True
        if p_max is not None:
            max_s = float(p_max)
            overridden = True
        if p_cps is not None:
            cps = float(p_cps)
            overridden = True
        if overridden:
            source = f"persona:{persona.get('persona_id', 'custom')}"

    min_s = max(0.0, min_s)
    max_s = max(0.0, max_s)
    if max_s < min_s:
        min_s, max_s = max_s, min_s
    if cps <= 0:
        cps = float(getattr(settings, "typing_cps", config.DEFAULT_TYPING_CPS)) or config.DEFAULT_TYPING_CPS
    return min_s, max_s, cps, source


def resolve_reply_speed(
    platform: str,
    settings: Any,
    persona: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """플랫폼별 응답 속도 프로파일(계산 없이 설정값만) — 도구 결과의 reply_speed 에 사용."""
    p = str(platform or "").lower()
    min_s, max_s, cps, source = _bounds(p, settings, persona)
    out: dict[str, Any] = {
        "platform": p,
        "min_s": round(min_s, 3),
        "max_s": round(max_s, 3),
        "typing_cps": round(cps, 3),
        "source": source,
        "persona_id": (persona or {}).get("persona_id") if persona else None,
        "test_no_sleep": bool(getattr(settings, "test_no_sleep", False)),
    }
    if p == "line":
        safe_max = float(getattr(settings, "line_reply_token_safe_max_s", config.DEFAULT_LINE_REPLY_TOKEN_SAFE_MAX_S))
        out["line_reply_token_safe_max_s"] = round(safe_max, 3)
        out["reply_path_max_s"] = round(min(max_s, safe_max), 3)
        out["push_fallback_above_s"] = round(safe_max, 3)
    if p == "kakao_biz":
        out["openbuilder_skill_timeout_s"] = round(float(getattr(settings, "kakao_skill_timeout_s", config.DEFAULT_KAKAO_SKILL_TIMEOUT_S)), 3)
        out["skill_reply_immediate"] = True
    return out


def compute_reply_delay(
    platform: str,
    reply_text: str,
    settings: Any,
    *,
    persona: Optional[dict[str, Any]] = None,
    rng: Optional[random.Random] = None,
    override: Optional[float] = None,
) -> dict[str, Any]:
    """응답 지연을 계산한다.

    반환 dict:
      platform, min_s, max_s, typing_cps, text_length
      jitter_s, typing_add_s, raw_delay_s, scheduled_delay_s(=delay_s), clamped
      source('random'|'override'), delay_override
      use_push_fallback(bool, line) · line_reply_token_safe_max_s(line) · channel_hint
      reply_speed(프로파일)
    """
    p = str(platform or "").lower()
    rng = rng or DEFAULT_RNG
    text = str(reply_text or "")
    min_s, max_s, cps, speed_source = _bounds(p, settings, persona)
    speed = resolve_reply_speed(p, settings, persona)

    text_len = len(text)
    if override is not None:
        scheduled = round(max(0.0, float(override)), 3)
        result: dict[str, Any] = {
            "platform": p,
            "min_s": round(min_s, 3),
            "max_s": round(max_s, 3),
            "typing_cps": round(cps, 3),
            "text_length": text_len,
            "jitter_s": 0.0,
            "typing_add_s": 0.0,
            "raw_delay_s": scheduled,
            "scheduled_delay_s": scheduled,
            "delay_s": scheduled,
            "clamped": False,
            "source": "override",
            "delay_override": float(override),
            "speed_source": speed_source,
            "reply_speed": speed,
        }
    else:
        window = max(0.0, max_s - min_s)
        typing_cap = window * 0.5
        typing_add = min(text_len / cps, typing_cap) if cps > 0 and text_len > 0 else 0.0
        hi = max(min_s, max_s - typing_add)
        jitter = rng.uniform(min_s, hi) if hi > min_s else min_s
        raw = jitter + typing_add
        clamped = raw > max_s + 1e-9
        scheduled = round(min(raw, max_s), 3)
        result = {
            "platform": p,
            "min_s": round(min_s, 3),
            "max_s": round(max_s, 3),
            "typing_cps": round(cps, 3),
            "text_length": text_len,
            "jitter_s": round(jitter, 3),
            "typing_add_s": round(typing_add, 3),
            "raw_delay_s": round(raw, 3),
            "scheduled_delay_s": scheduled,
            "delay_s": scheduled,
            "clamped": bool(clamped),
            "source": "random",
            "delay_override": None,
            "speed_source": speed_source,
            "reply_speed": speed,
        }

    scheduled_val = float(result["scheduled_delay_s"])
    if p == "line":
        safe_max = float(getattr(settings, "line_reply_token_safe_max_s", config.DEFAULT_LINE_REPLY_TOKEN_SAFE_MAX_S))
        if safe_max <= 0:
            safe_max = config.DEFAULT_LINE_REPLY_TOKEN_SAFE_MAX_S
        if scheduled_val > safe_max + 1e-9:
            # replyToken 유효 시간 초과가 필요한 긴 지연 → push 폴백(POST /v2/bot/message/push)
            result["use_push_fallback"] = True
            result["channel_hint"] = "push"
            result["reason"] = (
                f"계산 지연 {scheduled_val}s 가 replyToken 안전 상한 {safe_max}s 를 넘어 push 폴백을 선택합니다."
            )
        else:
            result["use_push_fallback"] = False
            result["channel_hint"] = "reply_token"
            result["reason"] = "replyToken 안전 상한 이내 — 무료 reply API 사용"
        result["line_reply_token_safe_max_s"] = round(safe_max, 3)
    else:
        result["use_push_fallback"] = False
        result["channel_hint"] = "live"
        result["reason"] = "X API 지연 후 발송"
    return result


def apply_delay(scheduled_delay_s: float, settings: Any, *, sleep_fn: Any = None) -> dict[str, Any]:
    """계산된 지연을 실제로 기다린다.

    TALKBRIDGE_TEST_NO_SLEEP=1 이면 실제 sleep 을 건너뛰고 skipped=True 로 기록(테스트용).
    sleep_fn 을 넘기면 그것을 사용(예: asyncio.sleep 대체·테스트 기록용).
    """
    delay_s = max(0.0, float(scheduled_delay_s or 0.0))
    no_sleep = bool(getattr(settings, "test_no_sleep", False))
    if delay_s <= 0:
        return {"scheduled_delay_s": round(delay_s, 3), "slept_s": 0.0, "skipped": True, "reason": "zero_delay"}
    if no_sleep:
        return {"scheduled_delay_s": round(delay_s, 3), "slept_s": 0.0, "skipped": True, "reason": "TALKBRIDGE_TEST_NO_SLEEP=1"}
    (sleep_fn or time.sleep)(delay_s)
    return {"scheduled_delay_s": round(delay_s, 3), "slept_s": round(delay_s, 3), "skipped": False, "reason": "slept"}


def sample_delay_preview(
    platform: str,
    settings: Any,
    *,
    persona: Optional[dict[str, Any]] = None,
    text: str = "안녕하세요! 궁금하신 점을 남겨 주시면 빠르게 도와드릴게요.",
    rng: Optional[random.Random] = None,
) -> dict[str, Any]:
    """대표 문구로 지금 설정의 지연을 한 번 계산해 보여 준다(configure_persona 응답용)."""
    return compute_reply_delay(platform, text, settings, persona=persona, rng=rng)
