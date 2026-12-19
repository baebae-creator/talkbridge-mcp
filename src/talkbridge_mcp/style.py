"""내 말투 복제(Style Clone) — 실제 문장 샘플에서 말투 지문(style_profile)과 Few-shot 예시를 추출하고 반영한다.

입력: 사용자가 평소 카톡·문자·DM 으로 보낸 실제 문장들(줄바꿈 구분 10~30줄, 또는 리스트).
추출:
  - 평균 문장/한 줄 길이
  - 종결어미 패턴(~요 · ~죠 · ~용 · ~음 · ~함 · 반말 등)과 격식(존댓말/반말/혼합)
  - 웃음 표현(ㅋㅋ/ㅎㅎ/ㅠㅠ 등) 빈도, 이모지 빈도
  - 추임새·자주 쓰는 어휘
  - 줄바꿈·문장부호(마침표/물결/물음표) 습관
  - 대표 Few-shot 예시 5~10개

반영:
  1) LLM 시스템 프롬프트에 말투 지문 + Few-shot 예시를 자동 주입한다(style_prompt_block).
  2) LLM 키가 없는 템플릿 폴백에서도 apply_style_to_text 로 종결어미(~용 등)·ㅋㅋ·이모지·추임새를 반영한다.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Iterable, Optional

# ---------------------------------------------------------------------------
# 상수 · 정규식
# ---------------------------------------------------------------------------
_EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B50\u2B55\u2764]")
_LAUGH_RE = re.compile(r"(ㅋ{2,}|ㅎ{2,}|ㅠ{2,}|ㅜ{2,}|\^\^|헤헤|히히|후후)")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s*")
_WORD_RE = re.compile(r"[가-힣A-Za-z]{2,}")
_KOREAN_WORD_RE = re.compile(r"[가-힣A-Za-z]+")

# 종결어미 판정 — 구체적인 것부터 순서대로
_ENDING_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("~습니다", re.compile(r"습니다$")),
    ("~입니다", re.compile(r"입니다$")),
    ("~ㅂ니다", re.compile(r"니다$")),
    ("~해요", re.compile(r"해요$")),
    ("~이에요", re.compile(r"이에요$")),
    ("~예요", re.compile(r"예요$")),
    ("~어요", re.compile(r"어요$")),
    ("~아요", re.compile(r"아요$")),
    ("~여요", re.compile(r"여요$")),
    ("~네요", re.compile(r"네요$")),
    ("~나요", re.compile(r"나요$")),
    ("~까요", re.compile(r"까요$")),
    ("~게요", re.compile(r"게요$")),
    ("~죠", re.compile(r"죠$")),
    ("~용", re.compile(r"용$")),
    ("~염", re.compile(r"염$")),
    ("~냥", re.compile(r"냥$")),
    ("~요", re.compile(r"요$")),
    ("~음", re.compile(r"음$")),
    ("~함", re.compile(r"함$")),
    ("~임", re.compile(r"임$")),
    ("~다", re.compile(r"다$")),
    ("~어", re.compile(r"어$")),
    ("~아", re.compile(r"아$")),
    ("~야", re.compile(r"야$")),
    ("~지", re.compile(r"지$")),
]
_POLITE_ENDINGS = {
    "~습니다", "~입니다", "~ㅂ니다", "~해요", "~이에요", "~예요", "~어요", "~아요", "~여요",
    "~네요", "~나요", "~까요", "~게요", "~죠", "~용", "~염", "~냥", "~요",
}
_HONORIFIC_LEVEL_ENDINGS = {"~습니다", "~입니다", "~ㅂ니다"}
_HAEYO_ENDINGS = {"~해요", "~이에요", "~예요", "~어요", "~아요", "~여요", "~네요", "~나요", "~까요", "~게요", "~죠", "~용", "~염", "~냥", "~요"}

# 채팅 추임새·구어체 표지
INTERJECTIONS: list[str] = [
    "아아", "아", "어", "음", "오오", "오", "와아", "와", "헐", "대박", "진짜", "완전", "약간",
    "그니까", "그니깐", "맞아요", "맞아", "있잖아", "솔직히", "사실", "그냥", "일단", "혹시",
    "저기", "근데요", "근데", "앗", "엥", "어머", "응응", "응", "넵", "넹", "네네", "이야", "야",
]
_INTERJECTION_SET = set(INTERJECTIONS)
# 템플릿 답장 앞에 자연스럽게 붙일 수 있는 추임새
FILLER_PREFIX = {"아아", "아", "어", "음", "오오", "오", "와", "헐", "앗", "엥", "어머", "대박", "진짜", "완전"}

_ENDING_CHARS = " \t\r\n.!?~,，…ㅋㅎㅠㅜ'\"”’)]}😊😄🙂😉✨"
_MIN_SAMPLES = 3
MAX_SAMPLES = 200
MIN_SAMPLES = _MIN_SAMPLES
MAX_FEW_SHOT = 10
MIN_FEW_SHOT = 5


def split_samples(samples: Any) -> list[str]:
    """입력(줄바꿈 문자열 · 리스트 · JSON 배열 문자열)을 정리된 줄 목록으로 바꾼다."""
    if samples is None:
        return []
    items: list[str] = []
    if isinstance(samples, (list, tuple)):
        raw_items = [str(x) for x in samples]
    else:
        text = str(samples).strip()
        if not text:
            return []
        raw_items = text.splitlines()
    for raw in raw_items:
        line = str(raw or "").strip()
        if not line:
            continue
        line = re.sub(r"^(?:[-*•·]|\d+[.)])\s*", "", line).strip()
        line = line.strip("\"'").strip()
        if not line:
            continue
        if line not in items:
            items.append(line)
        if len(items) >= MAX_SAMPLES:
            break
    return items


def split_sentences(lines: Iterable[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(line) if p and p.strip()]
        out.extend(parts or [line])
    return out


def _strip_tail(sentence: str) -> str:
    return sentence.strip().strip(_ENDING_CHARS).strip()


def _classify_ending(sentence: str) -> Optional[str]:
    core = _strip_tail(sentence)
    if not core:
        return None
    for name, pattern in _ENDING_RULES:
        if pattern.search(core):
            return name
    return None


def _pick_few_shot(lines: list[str], limit: int = MAX_FEW_SHOT) -> list[str]:
    """대표 예시 5~10개 — 웃음·이모지·추임새·질문이 들어간 줄을 우선하되 원래 순서를 지킨다."""
    if not lines:
        return []
    scored: list[tuple[int, int, str]] = []
    for idx, line in enumerate(lines):
        score = 0
        if _LAUGH_RE.search(line):
            score += 2
        if _EMOJI_RE.search(line):
            score += 1
        if any(tok in _INTERJECTION_SET for tok in _KOREAN_WORD_RE.findall(line)):
            score += 1
        if line.rstrip().endswith("?"):
            score += 1
        if 5 <= len(line) <= 60:
            score += 1
        scored.append((score, idx, line))
    scored.sort(key=lambda t: (-t[0], t[1]))
    chosen = sorted(scored[:limit], key=lambda t: t[1])
    return [line for _, _, line in chosen]


def _top(counter: dict[str, int], limit: int, min_count: int = 1) -> list[tuple[str, int]]:
    items = [(k, v) for k, v in counter.items() if v >= min_count]
    items.sort(key=lambda kv: (-kv[1], kv[0]))
    return items[:limit]


def extract_style_profile(samples: Any) -> dict[str, Any]:
    """실제 문장 샘플에서 말투 지문(style_profile)과 Few-shot 예시를 추출한다."""
    lines = split_samples(samples)
    sentences = split_sentences(lines)
    n_lines = len(lines)
    n_sent = max(1, len(sentences))

    # 1) 종결어미 · 격식
    ending_counter: dict[str, int] = {}
    polite = informal = 0
    ending_sent_count = 0
    for sent in sentences:
        ending = _classify_ending(sent)
        if not ending:
            continue
        ending_sent_count += 1
        ending_counter[ending] = ending_counter.get(ending, 0) + 1
        if ending in _POLITE_ENDINGS:
            polite += 1
        else:
            informal += 1
    endings = [
        {"ending": e, "count": c, "ratio": round(c / max(1, ending_sent_count), 2)}
        for e, c in _top(ending_counter, 8)
    ]
    if ending_sent_count == 0:
        formality, speech_level = "혼합", "혼합"
    elif polite / ending_sent_count >= 0.6:
        formality = "존댓말"
        hon = sum(v for k, v in ending_counter.items() if k in _HONORIFIC_LEVEL_ENDINGS)
        hae = sum(v for k, v in ending_counter.items() if k in _HAEYO_ENDINGS)
        speech_level = "합쇼체" if hon > hae else "해요체"
    elif informal / ending_sent_count >= 0.6:
        formality, speech_level = "반말", "반말"
    else:
        formality, speech_level = "혼합", "혼합"

    # 2) 웃음 표현
    laugh_counter: dict[str, int] = {}
    laugh_sentences = 0
    for sent in sentences:
        hits = _LAUGH_RE.findall(sent)
        if hits:
            laugh_sentences += 1
        for tok in hits:
            laugh_counter[tok] = laugh_counter.get(tok, 0) + 1
    laugh_tokens = [{"token": t, "count": c} for t, c in _top(laugh_counter, 5)]
    laugh_dominant = laugh_tokens[0]["token"] if laugh_tokens else None
    laugh = {
        "count": sum(laugh_counter.values()),
        "sentence_rate": round(laugh_sentences / n_sent, 2),
        "tokens": laugh_tokens,
        "dominant": laugh_dominant,
    }

    # 3) 이모지
    emoji_counter: dict[str, int] = {}
    emoji_sentences = 0
    for sent in sentences:
        found = [_e for _e in _EMOJI_RE.findall(sent.replace("\ufe0f", ""))]
        if found:
            emoji_sentences += 1
        for em in found:
            emoji_counter[em] = emoji_counter.get(em, 0) + 1
    emojis = [{"emoji": e, "count": c} for e, c in _top(emoji_counter, 5)]
    emoji_sentence_rate = round(emoji_sentences / n_sent, 2)

    # 4) 추임새 · 자주 쓰는 어휘
    filler_counter: dict[str, int] = {}
    word_counter: dict[str, int] = {}
    for sent in sentences:
        for tok in _KOREAN_WORD_RE.findall(sent):
            if tok in _INTERJECTION_SET:
                filler_counter[tok] = filler_counter.get(tok, 0) + 1
        for tok in _WORD_RE.findall(sent):
            if tok in _INTERJECTION_SET:
                continue
            word_counter[tok] = word_counter.get(tok, 0) + 1
    # "아" 같은 짧은 추임새가 "아아" 안에 겹쳐 잡히지 않도록 상위만 남긴다
    filler_items = _top(filler_counter, 6)
    fillers = [{"word": w, "count": c} for w, c in filler_items]
    frequent_words = [{"word": w, "count": c} for w, c in _top(word_counter, 8, min_count=2)]

    # 5) 문장부호 · 줄바꿈 습관
    def _rate(suffixes: tuple[str, ...]) -> float:
        hit = sum(1 for s in sentences if s.rstrip().endswith(suffixes))
        return round(hit / n_sent, 2)

    punctuation = {
        "period_rate": _rate((".",)),
        "tilde_rate": _rate(("~", "～")),
        "question_rate": _rate(("?",)),
        "exclamation_rate": _rate(("!",)),
    }
    avg_sentence_chars = round(sum(len(s) for s in sentences) / n_sent, 1)
    avg_line_chars = round(sum(len(line) for line in lines) / max(1, n_lines), 1)
    avg_spaces = round(sum(s.count(" ") for s in sentences) / n_sent, 1)

    top_ending_text = " · ".join(e["ending"] for e in endings[:3]) if endings else "특징 없음"
    summary_parts = [
        f"{formality}({speech_level})",
        f"주요 종결어미 {top_ending_text}",
        f"평균 문장 {avg_sentence_chars}자",
    ]
    if laugh_dominant:
        summary_parts.append(f"'{laugh_dominant}' {int(round(laugh['sentence_rate'] * 100))}% 문장")
    if emojis:
        summary_parts.append("이모지 " + " ".join(e["emoji"] for e in emojis[:3]))
    if fillers:
        summary_parts.append("추임새 " + ", ".join(f["word"] for f in fillers[:4]))
    if punctuation["period_rate"] < 0.2:
        summary_parts.append("마침표 생략")
    if punctuation["tilde_rate"] >= 0.2:
        summary_parts.append("'~' 자주 사용")
    summary = " · ".join(summary_parts)

    few_shot = _pick_few_shot(lines)
    profile: dict[str, Any] = {
        "version": 1,
        "source": "style_clone",
        "sample_count": n_lines,
        "sentence_count": len(sentences),
        "total_chars": sum(len(line) for line in lines),
        "avg_sentence_chars": avg_sentence_chars,
        "avg_line_chars": avg_line_chars,
        "formality": formality,
        "speech_level": speech_level,
        "endings": endings,
        "laugh": laugh,
        "emojis": emojis,
        "emoji_sentence_rate": emoji_sentence_rate,
        "fillers": fillers,
        "frequent_words": frequent_words,
        "punctuation": punctuation,
        "line_habits": {
            "sentences_per_line": round(len(sentences) / max(1, n_lines), 2),
            "avg_line_chars": avg_line_chars,
            "avg_spaces_per_sentence": avg_spaces,
            "spacing_style": "띄어쓰기 위주" if avg_spaces >= 1.0 else "붙여쓰기 위주",
        },
        "few_shot_examples": few_shot,
        "summary": summary,
        "samples": lines[:30],
    }
    return profile


def style_prompt_block(profile: Optional[dict[str, Any]], examples: Optional[list[str]] = None) -> str:
    """LLM 시스템 프롬프트에 붙일 말투 지문 + Few-shot 예시 블록."""
    profile = profile or {}
    if not profile:
        return ""
    ex = list(examples or profile.get("few_shot_examples") or [])[:MAX_FEW_SHOT]
    endings = profile.get("endings") or []
    ending_text = ", ".join(f"{e['ending']}({e['count']}회)" for e in endings[:5]) or "특징 없음"
    laugh = profile.get("laugh") or {}
    laugh_tokens = laugh.get("tokens") or []
    laugh_text = ", ".join(f"'{t['token']}'x{t['count']}" for t in laugh_tokens[:3]) or "없음"
    emojis = profile.get("emojis") or []
    emoji_text = " ".join(e["emoji"] for e in emojis[:5]) or "없음"
    fillers = profile.get("fillers") or []
    filler_text = ", ".join(f["word"] for f in fillers[:5]) or "없음"
    words = profile.get("frequent_words") or []
    word_text = ", ".join(f["word"] for f in words[:6]) or "없음"
    punct = profile.get("punctuation") or {}
    habits = profile.get("line_habits") or {}

    lines = [
        "[말투 지문 — 내 말투 복제(Style Clone)]",
        f"- 요약: {profile.get('summary', '')}",
        f"- 격식/종결어미: {profile.get('formality', '혼합')}({profile.get('speech_level', '혼합')}) · 주요 종결어미: {ending_text}",
        f"- 길이: 평균 문장 {profile.get('avg_sentence_chars', 0)}자 · 한 줄 {profile.get('avg_line_chars', 0)}자 · 한 줄에 문장 {habits.get('sentences_per_line', 1)}개"
        f" · 문장당 띄어쓰기 {habits.get('avg_spaces_per_sentence', 0)}회({habits.get('spacing_style', '')})",
        f"- 웃음 표현: {laugh_text} (문장의 {int(round(float(laugh.get('sentence_rate') or 0) * 100))}%에 사용)",
        f"- 이모지: {emoji_text} (문장의 {int(round(float(profile.get('emoji_sentence_rate') or 0) * 100))}%에 사용)",
        f"- 추임새: {filler_text} · 자주 쓰는 어휘: {word_text}",
        f"- 문장부호: 마침표 {int(round(float(punct.get('period_rate') or 0) * 100))}% · 물결(~) {int(round(float(punct.get('tilde_rate') or 0) * 100))}% · 물음표 {int(round(float(punct.get('question_rate') or 0) * 100))}%",
        "- 규칙: 위 말투 지문과 아래 실제 대화 예시의 어휘·종결어미·웃음 표현·이모지·길이·문장부호 습관을 그대로 따라 답한다. "
        "예시 문장을 그대로 복사하지 말고 말투만 닮게 새로 쓴다. FAQ의 사실(운영시간·가격·숫자·정책)은 바꾸지 않는다.",
    ]
    if ex:
        lines.append("[실제 대화 예시 — Few-shot]")
        for i, sample in enumerate(ex, start=1):
            lines.append(f"{i}. {sample}")
    return "\n".join(lines)


def apply_style_to_text(text: str, profile: Optional[dict[str, Any]], seed_text: str = "") -> dict[str, Any]:
    """템플릿 폴백 답장에 말투 지문을 반영한다 — 종결어미(~용 등) · ㅋㅋ · 이모지 · 추임새.

    LLM 없이도 내 말투가 느껴지도록 결정적(해시 기반)으로 가볍게 덧입힌다.
    """
    out = str(text or "")
    profile = profile or {}
    if not out or not profile:
        return {"text": out, "applied": []}
    seed = hashlib.sha1(f"{seed_text}|{out}".encode("utf-8")).hexdigest()
    h = int(seed[:8], 16)
    applied: list[str] = []

    # 1) 귀여운 종결어미(~용/~염/~냥) — 문장 끝 '요'를 바꿔 쓴다
    endings = [str(e.get("ending") or "") for e in (profile.get("endings") or [])]
    cute = next((e for e in endings if e in ("~용", "~염", "~냥")), None)
    if cute:
        variant = cute[1:]
        swapped = re.sub(r"요(?=[.!?~]*\s*$)", variant, out)
        if swapped != out:
            out = swapped
            applied.append(f"종결어미 {cute}")

    # 2) 웃음 표현(ㅋㅋ/ㅎㅎ …)
    laugh = profile.get("laugh") or {}
    tok = str(laugh.get("dominant") or "")
    rate = float(laugh.get("sentence_rate") or 0)
    if tok and tok not in out and (rate >= 0.3 or h % 2 == 0):
        out = f"{out.rstrip()} {tok}"
        applied.append(f"웃음 표현 {tok}")

    # 3) 이모지
    emojis = profile.get("emojis") or []
    if emojis:
        top = str(emojis[0].get("emoji") or "")
        erate = float(profile.get("emoji_sentence_rate") or 0)
        if top and top not in out and (erate >= 0.25 or h % 3 == 0):
            out = f"{out.rstrip()} {top}"
            applied.append(f"이모지 {top}")

    # 4) 추임새 접두(아, 오, 진짜 …) — 이미 추임새로 시작하면 건너뛴다
    prefix_fillers = [str(f.get("word") or "") for f in (profile.get("fillers") or []) if str(f.get("word") or "") in FILLER_PREFIX]
    if prefix_fillers and int(seed[8:12], 16) % 2 == 0 and not any(out.startswith(w) for w in FILLER_PREFIX):
        word = prefix_fillers[0]
        if word and not out.startswith(word + " "):
            out = f"{word} {out}"
            applied.append(f"추임새 {word}")

    return {"text": out, "applied": applied}


def profile_public_view(profile: Optional[dict[str, Any]]) -> dict[str, Any]:
    """외부 응답에 담을 말투 지문 요약(samples 원문 목록은 30줄까지만 유지)."""
    if not profile:
        return {}
    out = dict(profile)
    out.setdefault("few_shot_examples", [])
    return out
