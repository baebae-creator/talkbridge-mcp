"""페르소나 · 톤 프리셋 · FAQ 룰 매칭 · 선택적 LLM(OpenAI / Gemini) 응답 구성.

포지셔닝: 판매자·영업자·컨설턴트가 X / LINE 잠재고객과의 대화에서 부담 없이 호감을 사고
자연스럽게 상담·방문·미팅 약속을 성사(클로징)한 뒤, 캘린더 등록과 대화 요약 보고서까지
이어 주는 24시간 세일즈 어시스턴트.

톤 프리셋 (TONE_PRESETS):
  - charming (기본): "꼬시는 말투" — 친근하고 위트 있게 은근한 호감과 설렘을 주는 대화체.
    가벼운 칭찬·공감·장난스러운 질문으로 티키타카를 이어가다 자연스럽게 일정·장소 제안으로
    연결한다. 단, 스팸·강압·과한 유혹(성적 암시·신체 평가)은 금지하고, 상대가 거절하거나
    불편해하면 즉시 매너 있게 한 발 물러난다(decline_reply). 개인정보를 요구하지 않는다.
  - friendly: 정중하고 간결한 일반 상담(CS) 말투.

페르소나 해석: 채널별 persona_id 가 있으면('line' / 'x') 그 페르소나를, 없으면 'default' 를 씁니다.
configure_persona(tone_preset="charming"|"friendly") 로 톤 프리셋을 바꾸면 greeting /
fallback_reply / escalation_ack / tone 이 프리셋 기본값으로 채워집니다(같은 호출에서 직접 지정한
값은 그대로 우선합니다).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Optional

from . import config, db
from .adapters import base
from .util import parse_json_arg, slug_id

FAQ_PLATFORMS = ("all", "line", "x")

BASE_SYSTEM_PROMPT = (
    "너는 공식 채널의 24시간 상담 도우미 '{name}'다. 반드시 한국어 존댓말로, 짧고 자연스럽게(1~3문장) 답한다. "
    "모르는 내용은 추측하지 말고 확인 후 안내하겠다고 말한다. "
    "개인정보(이메일·전화번호·주민번호·카드번호)를 요구하거나 그대로 반복하지 않는다. "
    "환불·분쟁·결제 오류·법적 문제는 사람 상담으로 넘긴다. 확정되지 않은 사실을 단정하지 않는다."
)

TONE_PRESETS: dict[str, dict[str, Any]] = {
    "charming": {
        "preset_id": "charming",
        "label": "charming — 꼬시는 말투(설레는 세일즈 클로징)",
        "summary": (
            "판매자·영업자·컨설턴트가 고객에게 부담 없이 호감을 사고 자연스럽게 상담·방문·미팅 약속으로 "
            "클로징하는 톤. 가벼운 칭찬·공감·장난스러운 질문으로 티키타카를 이어가다 일정·장소 제안으로 연결하되, "
            "스팸·강압·과한 유혹은 피하고 거절·불편 신호에는 즉시 매너 있게 물러난다."
        ),
        "tone": (
            "친근하고 위트 있으며 은근한 호감과 설렘을 주는 자연스러운 대화체(존댓말 기본). "
            "가벼운 칭찬·공감·장난스러운 질문으로 티키타카를 이어가고, 타이밍을 봐서 상담·방문·미팅 일정과 장소를 "
            "부담 없이 제안한다. 과한 유혹·신체적 표현·성적 암시·재촉은 금지. 상대가 거절하거나 불편해하면 즉시 "
            "매너 있게 한 발 물러난다."
        ),
        "greeting": (
            "안녕하세요! 연락 주셔서 반가워요 😊 궁금한 거 편하게 던져 주세요 — "
            "제가 귀찮을 정도로 꼼꼼하게 챙겨 드릴게요."
        ),
        "fallback_reply": (
            "오, 질문 센스 좋으세요 😄 바로 답을 드리면 좋겠는데 한 번 더 확인해야 정확할 것 같아요. "
            "제가 확인해서 제일 좋은 방법으로 알려드릴게요!"
        ),
        "escalation_ack": (
            "이건 제가 대충 답하면 안 될 것 같아요 😅 담당 전문가가 직접 붙어서 가장 정확하게 도와드리게 "
            "연결해 둘게요. 잠시만 기다려 주세요!"
        ),
        "decline_reply": (
            "아, 그 일정은 어려우시군요! 전혀 눈치 보지 않으셔도 돼요 😊 "
            "편하실 때 말씀 주시면 제가 맞춰서 다시 잡아 드릴게요."
        ),
        "appointment_confirmation": (
            "약속 확정이에요! 🎉 {date} {time}, {location}에서 뵙기로 해요. "
            "캘린더에 바로 정리해 뒀으니 그날 설레는 마음으로 기다릴게요 — 제가 먼저 도착해서 자리 잡고 있을게요!"
        ),
        "faq_prefix_options": [
            "좋은 질문이에요! 😊 ",
            "오, 그거 궁금하셨군요! ",
            "센스 있는 질문이네요 ✨ ",
        ],
        "faq_suffix_options": [
            "혹시 더 궁금한 점 있으시면 언제든 편하게 물어봐 주세요 🙂",
            "이야기하다 보니 더 알려드리고 싶네요 — 필요하면 편하게 말씀 주세요!",
            "원하시면 이어서 상담·방문 일정도 편하게 잡아 드릴게요 😉",
        ],
        "system_prompt_suffix": (
            "[톤 지침 — charming 꼬시는 말투(세일즈 클로징)] "
            "1) 첫 문장에 가벼운 공감·칭찬·위트를 한 스푼 넣어 상대가 편하게 느끼게 한다. "
            "2) 장난스러운 질문이나 가벼운 선택지를 던져 티키타카를 이어 간다. "
            "3) 대화가 무르익으면 상담·방문·미팅 같은 다음 행동과 일정·장소를 부담 없이 제안한다. "
            "4) 과한 유혹·신체적 표현·성적 암시, 협박·재촉·스팸성 반복은 절대 하지 않는다. "
            "5) 상대가 거절하거나 불편해하면 즉시 사과하고 한 발 물러난다('편하실 때 말씀 주세요'). "
            "6) 개인정보를 요구하지 않는다."
        ),
        "safety_note": "스팸·강압·과한 유혹 금지. 거절·불편 신호에는 즉시 매너 있게 철수. 개인정보 요구 금지.",
    },
    "friendly": {
        "preset_id": "friendly",
        "label": "friendly — 정중하고 간결한 상담 말투",
        "summary": "정중하고 간결한 일반 상담(CS) 말투. 감정적 장식 없이 사실 위주로 안내한다.",
        "tone": "친근하고 정중한 존댓말, 이모지 최소화, 1~3문장으로 짧게",
        "greeting": "안녕하세요! 궁금하신 점을 남겨 주시면 빠르게 도와드릴게요.",
        "fallback_reply": "문의 감사합니다! 말씀해 주신 내용은 담당자가 확인 후 자세히 안내드리겠습니다. 조금만 기다려 주세요.",
        "escalation_ack": "문의하신 내용은 담당자가 직접 확인한 뒤 안내드리겠습니다. 잠시만 기다려 주세요.",
        "decline_reply": "아, 그 일정은 어려우시군요. 괜찮으실 때 편하게 말씀 주세요. 맞춰서 다시 잡아드리겠습니다.",
        "appointment_confirmation": "{title} 약속이 확정되었습니다! {date} {time}, {location}에서 뵙겠습니다. 캘린더에 정리해 두었습니다.",
        "faq_prefix_options": [],
        "faq_suffix_options": [],
        "system_prompt_suffix": "[톤 지침 — friendly 상담 말투] 정중하고 간결하게, 사실 위주로 안내한다. 과한 수식어는 쓰지 않는다.",
        "safety_note": "정중한 상담 말투. 개인정보 요구 금지.",
    },
}
DEFAULT_TONE_PRESET = "charming"

DEFAULT_FAQ_RULES: list[dict[str, Any]] = [
    {
        "faq_id": "faq-hours",
        "name": "운영시간",
        "platform": "all",
        "keywords": ["운영시간", "영업시간", "몇 시", "몇시", "오픈 시간", "마감"],
        "reply": "운영시간은 평일 09:00~18:00(주말·공휴일 휴무)입니다. 점심시간은 12:00~13:00입니다.",
        "priority": 10,
    },
    {
        "faq_id": "faq-shipping",
        "name": "배송 안내",
        "platform": "all",
        "keywords": ["배송", "택배", "도착", "출고"],
        "reply": "결제 후 평균 1~2일 이내 출고되며, 주문 후 보통 2~3일 안에 받아보실 수 있습니다.",
        "priority": 8,
    },
    {
        "faq_id": "faq-price",
        "name": "요금·플랜",
        "platform": "all",
        "keywords": ["가격", "요금", "얼마", "비용", "플랜", "구독"],
        "reply": "기본 플랜은 무료이며, Pro 플랜은 월 4,900원입니다. 언제든 해지하실 수 있어요.",
        "priority": 8,
    },
    {
        "faq_id": "faq-login",
        "name": "로그인·계정",
        "platform": "all",
        "keywords": ["로그인", "비밀번호", "계정"],
        "reply": "로그인에 문제가 있다면 가입하신 이메일과 비밀번호를 먼저 확인해 주세요. 계속 안 되면 담당자가 이어서 도와드리겠습니다.",
        "priority": 5,
    },
    {
        "faq_id": "faq-bug",
        "name": "앱 오류·버그",
        "platform": "all",
        "keywords": ["버그", "앱이 안", "튕겨", "업데이트"],
        "reply": "불편을 드려 죄송합니다. 앱을 최신 버전으로 업데이트한 뒤 다시 시도해 주세요. 계속되면 담당자가 확인하겠습니다.",
        "priority": 5,
    },
    {
        "faq_id": "faq-partnership",
        "name": "제휴·협업",
        "platform": "all",
        "keywords": ["제휴", "협업", "협찬", "광고 문의"],
        "reply": "제휴·협업 문의는 담당자가 확인 후 1~2일 이내에 이메일로 답변드립니다.",
        "priority": 5,
        "requires_human": True,
    },
]


def _preset_for(persona: Optional[dict[str, Any]]) -> dict[str, Any]:
    name = str((persona or {}).get("tone_preset") or DEFAULT_TONE_PRESET).lower()
    return TONE_PRESETS.get(name) or TONE_PRESETS[DEFAULT_TONE_PRESET]


def build_default_persona() -> dict[str, Any]:
    preset = TONE_PRESETS[DEFAULT_TONE_PRESET]
    return {
        "persona_id": "default",
        "name": "토키",
        "tone_preset": DEFAULT_TONE_PRESET,
        "tone": preset["tone"],
        "system_prompt": BASE_SYSTEM_PROMPT.format(name="토키"),
        "banned_words": ["불법", "도박", "마약"],
        "fallback_reply": preset["fallback_reply"],
        "greeting": preset["greeting"],
        "escalation_ack": preset["escalation_ack"],
        "delay_min_s": None,
        "delay_max_s": None,
        "typing_cps": None,
        "enabled": True,
    }


DEFAULT_PERSONA: dict[str, Any] = build_default_persona()


def get_tone_preset(name: Optional[str]) -> dict[str, Any]:
    return TONE_PRESETS.get(str(name or DEFAULT_TONE_PRESET).lower()) or TONE_PRESETS[DEFAULT_TONE_PRESET]


# ---------------------------------------------------------------------------
# 페르소나 해석 · 시스템 프롬프트
# ---------------------------------------------------------------------------
def resolve_persona(conn: Any, platform: str, persona_id: Optional[str] = None) -> dict[str, Any]:
    """채널별 persona_id('line'/'x') → 없으면 'default'. 모두 없으면 기본 페르소나."""
    candidates = [persona_id, platform, "default"] if persona_id else [platform, "default"]
    for pid in candidates:
        if not pid:
            continue
        p = db.get_persona(conn, str(pid))
        if p and p.get("enabled", True):
            return p
    return build_default_persona()


def build_system_prompt(persona: Optional[dict[str, Any]], extra_context: str = "") -> str:
    persona = persona or DEFAULT_PERSONA
    preset = _preset_for(persona)
    base_prompt = str(persona.get("system_prompt") or BASE_SYSTEM_PROMPT.format(name=persona.get("name") or "도우미")).strip()
    parts = [base_prompt]
    tone = str(persona.get("tone") or preset.get("tone") or preset.get("tone") or "").strip()
    if tone:
        parts.append(f"[말투] {tone}")
    suffix = str(preset.get("system_prompt_suffix") or "").strip()
    if suffix and suffix not in base_prompt:
        parts.append(suffix)
    note = str(preset.get("safety_note") or "").strip()
    if note and note not in base_prompt:
        parts.append(f"[안전선] {note}")
    if extra_context:
        parts.append(extra_context)
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# LLM (선택) — OpenAI Chat Completions / Gemini generateContent
# ---------------------------------------------------------------------------
def _llm_openai(settings: Any, system_prompt: str, messages: list[dict[str, str]], timeout: int) -> str:
    url = f"{settings.openai_base_url}/chat/completions"
    payload = {
        "model": settings.openai_model,
        "messages": [{"role": "system", "content": system_prompt}] + messages,
        "temperature": 0.75,
        "max_tokens": 300,
    }
    headers = {
        "Authorization": f"Bearer {settings.openai_api_key}",
        "Content-Type": "application/json; charset=UTF-8",
        "User-Agent": settings.user_agent,
    }
    status, raw = base.http_request("POST", url, headers=headers, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), timeout=timeout)
    data = base.parse_json_body(status, raw, "OpenAI")
    choices = data.get("choices") or []
    if not choices:
        raise base.ApiError("OpenAI 응답에 choices 가 없습니다.")
    content = ((choices[0].get("message") or {}).get("content") or "").strip()
    if not content:
        raise base.ApiError("OpenAI 응답 본문이 비어 있습니다.")
    return content


def _llm_gemini(settings: Any, system_prompt: str, messages: list[dict[str, str]], timeout: int) -> str:
    url = f"{settings.gemini_base_url}/models/{settings.gemini_model}:generateContent"
    contents = [
        {"role": "model" if m.get("role") == "assistant" else "user", "parts": [{"text": str(m.get("content") or "")}]}
        for m in messages
    ]
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.8, "maxOutputTokens": 300},
    }
    headers = {
        "x-goog-api-key": settings.gemini_api_key,
        "Content-Type": "application/json; charset=UTF-8",
        "User-Agent": settings.user_agent,
    }
    status, raw = base.http_request("POST", url, headers=headers, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), timeout=timeout)
    data = base.parse_json_body(status, raw, "Gemini")
    candidates = data.get("candidates") or []
    if not candidates:
        raise base.ApiError("Gemini 응답에 candidates 가 없습니다.")
    parts = ((candidates[0].get("content") or {}).get("parts") or [])
    content = "".join(str(p.get("text") or "") for p in parts).strip()
    if not content:
        raise base.ApiError("Gemini 응답 본문이 비어 있습니다.")
    return content


def call_llm(
    settings: Any,
    persona: Optional[dict[str, Any]],
    text: str,
    *,
    history: Optional[list[dict[str, str]]] = None,
    timeout: Optional[int] = None,
) -> dict[str, Any]:
    provider = settings.llm_provider()
    if not provider:
        return {"ok": False, "provider": None, "text": "", "error": "LLM 키 미설정"}
    timeout = int(timeout or getattr(settings, "llm_timeout", config.DEFAULT_LLM_TIMEOUT))
    messages: list[dict[str, str]] = []
    for h in (history or [])[-8:]:
        content = str(h.get("content") or h.get("text") or "").strip()
        if content:
            messages.append({"role": "assistant" if h.get("role") == "assistant" else "user", "content": content})
    messages.append({"role": "user", "content": str(text or "")})
    system_prompt = build_system_prompt(persona)
    try:
        if provider == "openai":
            reply = _llm_openai(settings, system_prompt, messages, timeout)
        else:
            reply = _llm_gemini(settings, system_prompt, messages, timeout)
        return {"ok": True, "provider": provider, "text": reply, "error": None}
    except Exception as exc:  # noqa: BLE001 - LLM 실패는 템플릿 폴백으로 흡수
        return {"ok": False, "provider": provider, "text": "", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}


# ---------------------------------------------------------------------------
# FAQ 규칙 — 검증 · 매칭 · 톤 스타일링
# ---------------------------------------------------------------------------
def validate_faq_rule(payload: Any, existing: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any] | None, list[str]]:
    """upsert_faq_rule 입력 검증 → (정규화된 규칙, 오류 목록)."""
    try:
        data = parse_json_arg(payload)
    except (ValueError, TypeError) as exc:
        return None, [f"JSON 파싱 실패: {exc}"]
    if not isinstance(data, dict):
        return None, ["rule_json 은 JSON 객체여야 합니다."]
    errors: list[str] = []
    existing = existing or {}

    name = str(data.get("name", existing.get("name", "")) or "").strip()
    platform = str(data.get("platform", existing.get("platform", "all")) or "all").lower()
    if platform not in FAQ_PLATFORMS:
        errors.append(f"platform 은 {FAQ_PLATFORMS} 중 하나여야 합니다 ({platform!r})")

    raw_keywords = data.get("keywords", existing.get("keywords", []))
    if isinstance(raw_keywords, str):
        keywords = [k.strip() for k in raw_keywords.split(",") if k.strip()]
    elif isinstance(raw_keywords, (list, tuple)):
        keywords = [str(k).strip() for k in raw_keywords if str(k).strip()]
    else:
        errors.append("keywords 는 리스트 또는 쉼표 문자열이어야 합니다.")
        keywords = []
    keywords = list(dict.fromkeys(keywords))

    pattern = str(data.get("pattern", existing.get("pattern", "")) or "").strip()
    if pattern:
        try:
            re.compile(pattern)
        except re.error as exc:
            errors.append(f"pattern 정규식이 잘못되었습니다: {exc}")
    if not keywords and not pattern:
        errors.append("keywords 또는 pattern 중 하나는 필요합니다.")

    reply_text = str(data.get("reply", existing.get("reply", "")) or "").strip()
    if not reply_text:
        errors.append("reply 는 비어 있을 수 없습니다.")

    try:
        priority = int(data.get("priority", existing.get("priority", 0)) or 0)
    except (TypeError, ValueError):
        errors.append("priority 는 정수여야 합니다.")
        priority = 0

    enabled = data.get("enabled", existing.get("enabled", True))
    requires_human = data.get("requires_human", existing.get("requires_human", False))
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() not in ("0", "false", "no", "off")
    if isinstance(requires_human, str):
        requires_human = requires_human.strip().lower() in config._TRUE

    faq_id = str(data.get("faq_id", existing.get("faq_id", "")) or "").strip()
    if not faq_id:
        faq_id = slug_id("faq", f"{name}|{keywords}|{pattern}|{reply_text}")
    if not name:
        name = keywords[0] if keywords else faq_id

    if errors:
        return None, errors
    rule = {
        "faq_id": faq_id,
        "name": name,
        "platform": platform,
        "keywords": keywords,
        "pattern": pattern,
        "reply": reply_text,
        "priority": priority,
        "enabled": bool(enabled),
        "requires_human": bool(requires_human),
    }
    return rule, []


def match_faq(conn: Any, platform: str, text: str) -> Optional[dict[str, Any]]:
    """활성 FAQ 규칙 중 키워드/정규식이 매칭되는 최선의 규칙 1개."""
    text_l = str(text or "").lower()
    best: Optional[dict[str, Any]] = None
    best_score: tuple = (-1,)
    for rule in db.list_faq_rules_db(conn):
        if not rule.get("enabled", True):
            continue
        if rule.get("platform", "all") not in ("all", platform):
            continue
        kw_hits = [kw for kw in (rule.get("keywords") or []) if kw.lower() in text_l]
        regex_hit = False
        if rule.get("pattern"):
            try:
                regex_hit = bool(re.search(rule["pattern"], str(text or ""), re.IGNORECASE))
            except re.error:
                regex_hit = False
        if not kw_hits and not regex_hit:
            continue
        longest = max((len(k) for k in kw_hits), default=0)
        score = (int(rule.get("priority", 0)), len(kw_hits), longest, 1 if regex_hit else 0)
        if best is None or score > best_score:
            best = rule
            best_score = score
    if best is None:
        return None
    kw_hits = [kw for kw in (best.get("keywords") or []) if kw.lower() in text_l]
    regex_hit = False
    if best.get("pattern"):
        try:
            regex_hit = bool(re.search(best["pattern"], str(text or ""), re.IGNORECASE))
        except re.error:
            regex_hit = False
    return {"rule": best, "matched_keywords": kw_hits, "regex_matched": regex_hit}


def style_faq_reply(base_text: str, persona: Optional[dict[str, Any]], user_text: str = "") -> str:
    """톤 프리셋에 따라 FAQ 답변에 가벼운 앞/뒤 멘트를 붙인다(charming 만)."""
    preset = _preset_for(persona)
    prefixes = preset.get("faq_prefix_options") or []
    suffixes = preset.get("faq_suffix_options") or []
    if not prefixes and not suffixes:
        return base_text
    seed = hashlib.sha1(f"{user_text}|{base_text}".encode("utf-8")).hexdigest()
    prefix = prefixes[int(seed[:8], 16) % len(prefixes)] if prefixes else ""
    suffix = suffixes[int(seed[8:16], 16) % len(suffixes)] if suffixes else ""
    out = f"{prefix}{base_text}"
    if suffix:
        out = f"{out}\n{suffix}"
    return out


# ---------------------------------------------------------------------------
# 응답 구성 — FAQ 매칭 → (없으면) LLM → (없으면) 페르소나 템플릿
# ---------------------------------------------------------------------------
def compose_reply(
    conn: Any,
    settings: Any,
    *,
    platform: str,
    persona: dict[str, Any],
    text: str,
    conversation_id: Optional[str] = None,
    use_llm: Optional[bool] = None,
) -> dict[str, Any]:
    """응답 초안을 만든다(발송·지연·에스컬레이션은 engine 이 담당)."""
    matched = match_faq(conn, platform, text)
    charming = str(persona.get("tone_preset") or "").lower() == "charming"

    if matched:
        rule = matched["rule"]
        raw_reply = str(rule.get("reply") or "")
        reply_text = style_faq_reply(raw_reply, persona, text) if charming else raw_reply
        requires_human = bool(rule.get("requires_human"))
        return {
            "text": reply_text,
            "raw_text": raw_reply,
            "source": "faq",
            "faq_id": rule["faq_id"],
            "faq_name": rule.get("name") or rule["faq_id"],
            "llm_used": False,
            "llm_provider": None,
            "llm_error": None,
            "requires_escalation": requires_human,
            "escalation_trigger": "faq_requires_human" if requires_human else None,
            "reason": f"FAQ 규칙 '{rule.get('name') or rule['faq_id']}' 매칭",
            "matched_keywords": matched["matched_keywords"],
            "regex_matched": matched["regex_matched"],
        }

    provider = settings.llm_provider()
    want_llm = bool(provider) and use_llm is not False
    llm_error = None
    if want_llm:
        history: list[dict[str, str]] = []
        if conversation_id:
            rows = db.list_messages(conn, conversation_id, limit=10)
            for m in rows:
                if not m.get("text"):
                    continue
                history.append({"role": "user" if m.get("direction") == "in" else "assistant", "text": m.get("text")})
            # 방금 저장된 현재 메시지는 text 로 따로 넘기므로 이력에서 제거
            if history and history[-1]["role"] == "user" and history[-1]["text"] == str(text):
                history = history[:-1]
        res = call_llm(settings, persona, text, history=history)
        if res.get("ok") and res.get("text"):
            return {
                "text": res["text"],
                "raw_text": res["text"],
                "source": "llm",
                "faq_id": None,
                "faq_name": "",
                "llm_used": True,
                "llm_provider": res.get("provider"),
                "llm_error": None,
                "requires_escalation": False,
                "escalation_trigger": None,
                "reason": f"LLM({res.get('provider')}) 생성",
                "matched_keywords": [],
                "regex_matched": False,
            }
        llm_error = res.get("error")

    fallback = str(persona.get("fallback_reply") or DEFAULT_PERSONA["fallback_reply"])
    requires = bool(getattr(settings, "escalate_on_no_faq", True))
    return {
        "text": fallback,
        "raw_text": fallback,
        "source": "template",
        "faq_id": None,
        "faq_name": "",
        "llm_used": False,
        "llm_provider": provider,
        "llm_error": llm_error,
        "requires_escalation": requires,
        "escalation_trigger": "no_faq_match" if requires else None,
        "reason": "FAQ 미매칭 — 페르소나 폴백 템플릿" + (" + 사람 확인 에스컬레이션" if requires else ""),
        "matched_keywords": [],
        "regex_matched": False,
    }


# ---------------------------------------------------------------------------
# 톤 프리셋 문구 (약속 확정 · 거절)
# ---------------------------------------------------------------------------
_KOREAN_WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]


def _format_date_kr(date_str: str) -> str:
    try:
        from datetime import date as _date

        d = _date.fromisoformat(str(date_str)[:10])
        return f"{d.isoformat()} ({_KOREAN_WEEKDAYS[d.weekday()]})"
    except ValueError:
        return str(date_str or "")


def appointment_confirmation_text(persona: Optional[dict[str, Any]], appointment: dict[str, Any]) -> str:
    preset = _preset_for(persona)
    template = str(preset.get("appointment_confirmation") or TONE_PRESETS["friendly"]["appointment_confirmation"])
    start = str(appointment.get("start_ts") or "")
    end = str(appointment.get("end_ts") or "")
    date_part = _format_date_kr(start[:10])
    t_start = start[11:16] if len(start) >= 16 else ""
    t_end = end[11:16] if len(end) >= 16 else ""
    time_part = f"{t_start}~{t_end}" if t_start and t_end else t_start
    values = {
        "title": appointment.get("title") or "약속",
        "date": date_part,
        "time": time_part,
        "location": appointment.get("location") or "장소 미정",
        "user_name": appointment.get("user_name") or "",
    }
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError):
        return f"{values['title']} 약속이 확정되었습니다! {values['date']} {values['time']}, {values['location']}에서 뵙겠습니다."


def decline_reply_text(persona: Optional[dict[str, Any]]) -> str:
    preset = _preset_for(persona)
    return str(preset.get("decline_reply") or TONE_PRESETS["friendly"]["decline_reply"])
