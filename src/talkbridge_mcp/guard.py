"""안전 가드 — PII·금칙어 마스킹, 에스컬레이션 트리거, 약속 수락 감지, 킬 스위치, 쿨다운.

원칙:
  - 상대 메시지의 이메일·전화번호·주민번호·카드번호는 저장 전에 마스킹하고(원문 미저장),
    욕설·페르소나 금칙어도 마스킹한다.
  - 환불/분쟁/결제오류/욕설/금칙어/PII/연속 미답변 은 자동응답 대신 에스컬레이션 큐로 보낸다
    (안내 답장 옵션 — TALKBRIDGE_ESCALATION_ACK_ENABLED).
  - 봇 자기 메시지 무시 · 중복 이벤트 무시는 항상 유지. 연속 자동응답 상한 · 유저 일일 상한 · 쿨다운은
    기본 무제한/0 이고, 원할 때만 설정으로 조인다(engine.process_incoming_event 에서 강제).
  - 킬 스위치: TALKBRIDGE_KILL_SWITCH=1 · STOP 파일 · set_kill_switch 도구(DB runtime_state) — 항상 유지.
  - 약속 거절 감지: 가벼운 망설임·거절(NEGATIVE_PHRASES)과 명시적 수신거부(OPT_OUT_PHRASES)를 구분한다.
    전자는 적극 세일즈 모드에서 대안을 제시하며 한 번 더 클로징하고, 후자(또는 강한 욕설)에는 바로 물러난다.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Optional

from .util import KST, now_kst, parse_dt

# ---------------------------------------------------------------------------
# 대화 호흡(pacing) · 단계(stage) 감지
#   "상대방에 대해서 천천히 알아가서 뜸을 들이다가 해야 하는데" — 인사(1턴)에 바로 약속을 꺼내지 않고
#   상대의 상황·취향·니즈를 묻고 공감하며 정보를 모은 뒤, 충분히 무르익었을 때만 약속/예약을 제안한다.
# ---------------------------------------------------------------------------
PACE_OPTIONS = ("fast", "normal", "slow")
# 몇 번째 고객 발화부터 약속·예약을 제안해도 되는지 (fast: 1~2턴 안내 / normal: 3~4턴 / slow: 4~5턴 이상)
PACE_MIN_TURNS: dict[str, int] = {"fast": 1, "normal": 3, "slow": 5}
PACE_LABELS: dict[str, str] = {"fast": "빠르게", "normal": "보통", "slow": "천천히 뜸들이기"}
# 상대가 "너무 급하다 / 부담스럽다"고 느끼는 경계 표현 — 즉시 한 발 물러선다.
PACE_BOUNDARY_PATTERNS: list[str] = [
    r"급하(네|네요|다고|잖아|시네|시네요|게)",
    r"벌써",
    r"부담(스럽|스러|쓸|되|돼)",
    r"천천히",
    r"아직(은|이요)?\s*(괜찮|됐|일러|빠르|빨라|안)",
    r"서두르",
    r"재촉",
    r"너무\s*빠르",
    r"빠르(네|다고|시네|네요)",
    r"살살",
    r"왜\s*이렇게\s*급",
    r"진정하",
    r"차분하",
    r"여유\s*(있게|를|좀)",
    r"급하게\s*(하지|말|안|ㄴ)",
    r"좀\s*천천히",
    r"not so fast",
    r"take it slow",
    r"too fast",
    r"slow down",
]
GREETING_ONLY_PATTERN = re.compile(
    r"^\s*(안녕하?[세요]{0,3}|하이(요)?|헬로(우)?|hello|hi|ㅎㅇ|반가워(요)?|반갑습니다|처음\s*뵙겠습니다|처음\s*인사|좋은\s*(아침|하루|저녁))[\s!~.,ㅋㅎ😊🙂👋]*$",
    re.IGNORECASE,
)
SCHEDULE_INTENT_PATTERN = re.compile(
    r"예약|약속|만나|만날|상담\s*(신청|받|하고|원)|방문|내방|언제\s*(되|가능|시간|쉬|올)|"
    r"시간\s*(되|있|괜찮|언제|비|날)|날짜|가능한\s*시간|자리\s*있|되나요|되세요|잡아|신청|체험|수업|견적|가격|비용|얼마"
)

# ---------------------------------------------------------------------------
# PII 마스킹
# ---------------------------------------------------------------------------
PII_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("email", "[이메일 마스킹]", re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")),
    ("rrn", "[주민번호 마스킹]", re.compile(r"(?<!\d)\d{6}[-\s]?[1-8]\d{6}(?!\d)")),
    (
        "card",
        "[카드번호 마스킹]",
        re.compile(r"(?<!\d)(?:\d{4}[-\s]?){3}\d{4}(?!\d)|(?<!\d)\d{4}[-\s]?\d{6}[-\s]?\d{5}(?!\d)"),
    ),
    (
        "phone",
        "[전화번호 마스킹]",
        re.compile(
            r"(?<!\d)(?:\+?82[-\s.]?)?0?1[016789][-\s.]?\d{3,4}[-\s.]?\d{4}(?!\d)"
            r"|(?<!\d)0\d{1,2}[-\s.]\d{3,4}[-\s.]\d{4}(?!\d)"
        ),
    ),
]


def mask_pii(text: str) -> dict[str, Any]:
    """이메일·전화번호·주민번호·카드번호를 라벨로 치환한다(원문은 어디에도 남기지 않음)."""
    original = str(text or "")
    out = original
    findings: list[dict[str, Any]] = []
    total = 0
    for ptype, label, pattern in PII_PATTERNS:
        count = 0

        def _sub(_m: re.Match[str], _label: str = label, _ptype: str = ptype) -> str:
            nonlocal count
            count += 1
            return _label

        out = pattern.sub(_sub, out)
        if count:
            findings.append({"type": ptype, "label": label, "count": count})
            total += count
    return {"text": out, "findings": findings, "count": total, "masked": total > 0}


# ---------------------------------------------------------------------------
# 금칙어 · 에스컬레이션 키워드
# ---------------------------------------------------------------------------
ABUSE_WORDS: list[str] = [
    "시발", "씨발", "ㅅㅂ", "ㅆㅂ", "개새끼", "개색기", "병신", "지랄", "꺼져", "좆",
    "fuck", "shit", "bitch", "asshole", "moron",
]

ESCALATION_KEYWORDS: dict[str, list[str]] = {
    "refund": [
        "환불", "반품", "refund", "chargeback", "돈 돌려", "결제 취소", "취소하고 싶", "취소해 주", "취소해주",
    ],
    "payment_error": [
        "결제 오류", "결제가 안", "결제 안 됨", "결제 안됨", "결제가 두 번", "결제 두 번", "이중결제", "중복결제",
        "이중 결제", "중복 결제", "payment failed", "charged twice", "결제 실패", "돈이 두 번", "두 번 나갔",
    ],
    "dispute": [
        "분쟁", "dispute", "소송", "고소", "신고하겠", "소비자원", "변호사", "lawyer", "법적 조치", "공정위",
    ],
}

TRIGGER_LABELS: dict[str, str] = {
    "refund": "환불 요청",
    "payment_error": "결제 오류",
    "dispute": "분쟁·법적 언급",
    "abuse": "욕설",
    "banned_word": "금칙어",
    "pii": "개인정보 포함",
    "unanswered_streak": "연속 미답변",
    "consecutive_limit": "연속 자동응답 상한 도달",
    "daily_limit": "유저 일일 자동응답 상한 도달",
    "x_budget_cap": "X API 일일 비용 상한 도달",
    "no_faq_match": "FAQ 미매칭(사람 확인 필요)",
    "faq_requires_human": "FAQ 규칙이 사람 응대 요구",
    "send_failed": "발송 실패",
    "missing_reply_target": "답장 대상 없음",
}


def mask_words(text: str, words: list[str]) -> dict[str, Any]:
    """단어 목록을 '***' 로 마스킹(부분 일치, 대소문자 무시)."""
    out = str(text or "")
    hits: list[str] = []
    seen: set[str] = set()
    for w in words or []:
        word = str(w or "").strip()
        if not word or word.lower() in seen:
            continue
        seen.add(word.lower())
        pattern = re.compile(re.escape(word), re.IGNORECASE)
        if pattern.search(out):
            hits.append(word)
            out = pattern.sub("***", out)
    return {"text": out, "hits": hits}


def find_words(text: str, words: list[str]) -> list[str]:
    lower = str(text or "").lower()
    out: list[str] = []
    for w in words or []:
        word = str(w or "").strip()
        if word and word.lower() in lower and word not in out:
            out.append(word)
    return out


def detect_triggers(
    text: str,
    *,
    pii_findings: Optional[list[dict[str, Any]]] = None,
    banned_hits: Optional[list[str]] = None,
    abuse_hits: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    """에스컬레이션 트리거 감지 — 자동응답 대신 사람에게 넘길 신호."""
    lower = str(text or "").lower()
    triggers: list[dict[str, Any]] = []
    for ttype in ("refund", "payment_error", "dispute"):
        hits = [kw for kw in ESCALATION_KEYWORDS[ttype] if kw.lower() in lower]
        if hits:
            triggers.append({"type": ttype, "label": TRIGGER_LABELS[ttype], "matched": hits[:5]})
    if abuse_hits:
        triggers.append({"type": "abuse", "label": TRIGGER_LABELS["abuse"], "matched": list(abuse_hits)[:5]})
    if banned_hits:
        triggers.append({"type": "banned_word", "label": TRIGGER_LABELS["banned_word"], "matched": list(banned_hits)[:5]})
    if pii_findings:
        triggers.append(
            {
                "type": "pii",
                "label": TRIGGER_LABELS["pii"],
                "matched": [f["type"] for f in pii_findings],
            }
        )
    return triggers


def sanitize_incoming(text: str, persona: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """수신 메시지 1건 정리: PII 마스킹 → 금칙어·욕설 마스킹 → 에스컬레이션 트리거 감지."""
    persona = persona or {}
    raw = str(text or "")
    pii = mask_pii(raw)
    persona_words = list(persona.get("banned_words") or [])
    banned_hits = find_words(pii["text"], persona_words)
    abuse_hits = find_words(pii["text"], ABUSE_WORDS)
    all_words = persona_words + ABUSE_WORDS
    word_masked = mask_words(pii["text"], all_words)
    triggers = detect_triggers(
        pii["text"],
        pii_findings=pii["findings"],
        banned_hits=banned_hits,
        abuse_hits=abuse_hits,
    )
    return {
        "masked_text": word_masked["text"],
        "pii_findings": pii["findings"],
        "pii_masked": pii["masked"],
        "masked_banned_words": word_masked["hits"],
        "banned_hits": banned_hits,
        "abuse_hits": abuse_hits,
        "triggers": triggers,
        "trigger_types": [t["type"] for t in triggers],
        "masked": bool(pii["masked"] or word_masked["hits"]),
    }


def sanitize_outbound(text: str, persona: Optional[dict[str, Any]] = None, max_chars: int = 5000) -> str:
    """발신 문구 정리 — 금칙어·욕설 마스킹 + 길이 제한(플랫폼 한도)."""
    persona = persona or {}
    out = mask_words(str(text or ""), list(persona.get("banned_words") or []) + ABUSE_WORDS)["text"]
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    if max_chars and len(out) > max_chars:
        out = out[: max_chars - 1] + "…"
    return out


# ---------------------------------------------------------------------------
# 약속 수락 의도 감지
# ---------------------------------------------------------------------------
ACCEPT_PHRASES: list[str] = [
    "좋아요", "좋습니다", "좋아", "좋네요", "괜찮아요", "괜찮습니다", "괜찮아", "가능해요", "가능합니다",
    "오케이", "오키", "ㅇㅋ", "콜", "수락", "확정", "그렇게 하죠", "그렇게 해요", "그렇게 할게요",
    "그때 봬요", "그때 봐요", "그때 뵐게요", "그때 뵙겠습니다", "거기로 할게요", "거기서 봐요", "거기서 뵈요",
    "어디든 좋", "어디든 괜찮", "시간 좋아요", "시간 괜찮", "그 시간 좋", "그 시간 괜찮",
    "sounds good", "works for me", "okay", "ok", "yes", "확정해", "잡아줘", "잡아 주세요", "네 좋아",
]
NEGATIVE_PHRASES: list[str] = [
    "안 돼요", "안돼요", "안 돼", "안돼", "어려워요", "어려워", "힘들어요", "힘들어", "다른 시간", "다른 날",
    "다른 곳", "다른 장소", "변경", "미뤄", "취소", "별로", "안 될 것", "안될 것", "못 해요", "못해요",
    "안 되겠", "안되겠", "no", "cannot", "can't",
]
# 명시적 수신거부·강한 거절 — 적극 세일즈 모드에서도 밀지 않고 매너 있게 물러난다.
OPT_OUT_PHRASES: list[str] = [
    "연락하지 마", "연락하지 말", "연락 그만", "연락하지 않을게", "연락하지 않겠", "연락 사절",
    "메시지 보내지 마", "메시지 그만", "문자 보내지 마", "문자 그만", "보내지 마세요", "보내지 마",
    "그만 보내", "그만 연락", "그만하세요", "그만해 주세요", "그만해주세요", "그만해",
    "수신거부", "수신 거부", "차단할게", "차단할게요", "차단해 주세요", "차단해주세요", "차단해",
    "스팸 신고", "신고할게", "신고할게요", "신고하겠",
    "관심 없어요", "관심 없습니다", "관심없어요", "관심없습니다", "관심 없다", "관심없다",
    "필요 없어요", "필요없어요", "필요 없습니다", "필요없습니다",
    "사지 않을게요", "구매 안 해요", "구매 안해요", "거래 안 해요", "거래 안해요", "다시 연락하지",
    "unsubscribe", "opt out", "opt-out", "do not contact", "don't contact", "do not message", "don't message",
    "do not text", "don't text", "stop messaging", "stop sending", "stop contacting", "leave me alone",
    "not interested", "no thanks", "no thank you", "block you", "report you",
]
TIME_HINT_PATTERN = re.compile(
    r"(\d{1,2}\s*시(\s*\d{1,2}\s*분)?|\d{1,2}:\d{2}|오전|오후|아침|점심|저녁|내일|모레|월요일|화요일|수요일|목요일|금요일|토요일|일요일|주말|다음\s*주)"
)


def _positive_accept_hits(lower: str) -> list[str]:
    """수락 표현 매칭 — 단, '커피 좋아해요'처럼 '좋아해/좋아하'의 일부인 '좋아'는 수락으로 보지 않는다."""
    hits: list[str] = []
    for phrase in ACCEPT_PHRASES:
        pl = phrase.lower()
        start = 0
        while True:
            idx = lower.find(pl, start)
            if idx < 0:
                break
            nxt = lower[idx + len(pl): idx + len(pl) + 1]
            if pl == "좋아" and nxt in ("해", "하"):
                start = idx + 1
                continue
            if phrase not in hits:
                hits.append(phrase)
            break
    return hits


def detect_appointment_acceptance(text: str) -> dict[str, Any]:
    """상대방 메시지에서 약속 수락 / 가벼운 거절(망설임) / 명시적 수신거부 의도를 감지한다.

    - negative: 가벼운 거절·망설임 (예: "그날은 어려워요", "다른 시간으로")
    - opt_out:  명시적 수신거부·강한 거절 (예: "연락하지 마세요", "관심 없어요") — 밀지 않고 물러난다
    - soft_decline: negative 이지만 opt_out 은 아님 — charming 이면 대안을 제시하며 한 번 더 클로징
    """
    raw = str(text or "")
    lower = raw.lower()
    opt_out_hits = [p for p in OPT_OUT_PHRASES if p.lower() in lower]
    negative_hits = [p for p in NEGATIVE_PHRASES if p.lower() in lower]
    positive_hits = _positive_accept_hits(lower)
    time_hints = [m.group(0).strip() for m in TIME_HINT_PATTERN.finditer(raw)]
    accepted = bool(positive_hits) and not negative_hits and not opt_out_hits
    return {
        "accepted": accepted,
        "negative": bool(negative_hits) or bool(opt_out_hits),
        "opt_out": bool(opt_out_hits),
        "soft_decline": (bool(negative_hits) or bool(opt_out_hits)) and not opt_out_hits,
        "matched": positive_hits[:5] if accepted else (opt_out_hits[:5] if opt_out_hits else negative_hits[:5]),
        "opt_out_matched": opt_out_hits[:5],
        "time_hints": time_hints[:5],
        "has_time_hint": bool(time_hints),
    }


# ---------------------------------------------------------------------------
# 대화 호흡(pacing) · 단계(stage)
# ---------------------------------------------------------------------------
def detect_pace_boundary(text: str) -> dict[str, Any]:
    """'급하네요·벌써요·부담스러워요·천천히·아직' 같은 속도 경계 표현을 감지한다."""
    raw = str(text or "")
    hits: list[str] = []
    for pat in PACE_BOUNDARY_PATTERNS:
        if re.search(pat, raw, re.IGNORECASE):
            hits.append(pat)
    return {"boundary": bool(hits), "matched": hits[:3]}


def is_greeting_only(text: str) -> bool:
    """인사만 있는 짧은 첫 메시지인지(예: '안녕하세요', 'ㅎㅇ', '하이요')."""
    return bool(GREETING_ONLY_PATTERN.match(str(text or "")))


def has_schedule_intent(text: str) -> bool:
    """예약·상담·방문·시간·가격 등 구체적인 문의/관심 신호."""
    return bool(SCHEDULE_INTENT_PATTERN.search(str(text or "")))


def detect_conversation_stage(
    text: str,
    *,
    prior_customer_texts: Optional[list[str]] = None,
    pacing: str = "normal",
) -> dict[str, Any]:
    """이번 고객 메시지의 대화 단계를 판정한다.

    - rapport:   첫 인사/라포 단계(인사만 있는 메시지) — 절대 약속을 꺼내지 않는다.
    - explore:   탐색·티키타카 단계(제안 최소 턴 수 전이거나, 최근 속도 경계 표현 뒤) — 질문·공감으로 정보를 모은다.
    - step_back: 상대가 '급하네요·벌써요·부담스러워요·천천히' 등으로 부담을 표현 — 한 발 물러선다.
    - ready:     충분히 무르익음 — 약속/예약을 부드럽게 제안해도 되는 단계.
    """
    prior = [str(t or "") for t in (prior_customer_texts or [])]
    pacing_key = str(pacing or "normal").lower()
    if pacing_key not in PACE_MIN_TURNS:
        pacing_key = "normal"
    base_threshold = PACE_MIN_TURNS[pacing_key]
    turn = len(prior) + 1
    boundary = detect_pace_boundary(text)
    # 이전 고객 발화 중 마지막 속도 경계 표현의 위치(1-based 발화 번호)
    last_boundary_turn = 0
    for idx, prev in enumerate(prior):
        if detect_pace_boundary(prev)["boundary"]:
            last_boundary_turn = idx + 1
    # 직전 2턴 안에 속도 경계가 있었다면 뜸을 더 들인다 — 경계 발화 뒤 2턴은 탐색(explore)으로 유지
    recent_boundary = bool(last_boundary_turn and (len(prior) - last_boundary_turn) < 2)
    effective_threshold = max(base_threshold, last_boundary_turn + 3) if last_boundary_turn else base_threshold
    greeting_only = is_greeting_only(text)
    schedule_intent = has_schedule_intent(text)
    if boundary["boundary"]:
        stage = "step_back"
    elif greeting_only:
        stage = "rapport"
    elif turn < effective_threshold:
        stage = "explore"
    else:
        stage = "ready"
    return {
        "stage": stage,
        "turn": turn,
        "pacing": pacing_key,
        "pacing_label": PACE_LABELS.get(pacing_key, pacing_key),
        "threshold": base_threshold,
        "effective_threshold": effective_threshold,
        "recent_boundary": recent_boundary,
        "boundary": boundary["boundary"],
        "matched": boundary["matched"],
        "greeting_only": greeting_only,
        "schedule_intent": schedule_intent,
    }


# ---------------------------------------------------------------------------
# 킬 스위치 · 쿨다운
# ---------------------------------------------------------------------------
def kill_switch_reasons(conn: Any, settings: Any) -> list[str]:
    """킬 스위치가 켜져 있는 이유 목록(환경변수 · STOP 파일 · DB runtime_state)."""
    from . import db

    reasons: list[str] = []
    if getattr(settings, "kill_switch", False):
        reasons.append("TALKBRIDGE_KILL_SWITCH=1 (환경변수)")
    try:
        if settings.stop_file_active():
            reasons.append(f"STOP 파일 존재 ({settings.stop_file})")
    except Exception:  # noqa: BLE001
        pass
    try:
        if db.get_state(conn, "kill_switch") == "1":
            since = db.get_state(conn, "kill_switch_since") or ""
            why = db.get_state(conn, "kill_switch_reason") or ""
            extra = " · ".join(x for x in (since, why) if x)
            reasons.append("킬 스위치 ON (set_kill_switch)" + (f" — {extra}" if extra else ""))
    except Exception:  # noqa: BLE001
        pass
    return reasons


def check_cooldown(
    conn: Any,
    settings: Any,
    *,
    conversation: dict[str, Any],
    platform: str,
    user_id: str,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """같은 사용자/스레드에 대한 연속 자동응답 쿨다운 검사."""
    from . import db

    cooldown = int(getattr(settings, "cooldown_sec", 0) or 0)
    if cooldown <= 0:
        return {"blocked": False, "cooldown_sec": 0, "elapsed_s": None, "last_auto_reply_ts": conversation.get("last_auto_reply_ts") or ""}
    last_ts = conversation.get("last_auto_reply_ts") or ""
    user_last = ""
    try:
        user_last = db.last_auto_reply_ts_for_user(conn, platform, user_id) or ""
    except Exception:  # noqa: BLE001
        user_last = ""
    candidates = [t for t in (last_ts, user_last) if t]
    if not candidates:
        return {"blocked": False, "cooldown_sec": cooldown, "elapsed_s": None, "last_auto_reply_ts": ""}
    latest = max(candidates, key=lambda t: parse_dt(t) or datetime.min.replace(tzinfo=KST))
    latest_dt = parse_dt(latest)
    now_dt = now or now_kst()
    if latest_dt is None:
        return {"blocked": False, "cooldown_sec": cooldown, "elapsed_s": None, "last_auto_reply_ts": latest}
    elapsed = max(0.0, (now_dt - latest_dt).total_seconds())
    blocked = elapsed < cooldown
    return {
        "blocked": blocked,
        "cooldown_sec": cooldown,
        "elapsed_s": round(elapsed, 1),
        "remaining_s": round(max(0.0, cooldown - elapsed), 1) if blocked else 0.0,
        "last_auto_reply_ts": latest,
    }
