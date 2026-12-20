"""상대 정보 메모(contact_memory) — 대화하면서 상대의 정보·취향·관심사·선호 시간대를 자동으로 추출·축적한다.

"상대방에 대해서 천천히 알아가서 뜸을 들이다가 해야 하는데" — 핵심 방향 확정:
대화 중 상대가 말한 직업 · 관심사 · 취향 · 선호 요일/시간대 · 지역 · 니즈/고민 · 반려동물 · 예산을
규칙 기반으로 뽑아 `contact_memory` 테이블에 대화별로 저장한다. 쌓인 메모는
① LLM 시스템 프롬프트(대화 단계 지침과 함께)에 주입되어 맞춤 대화에 활용되고,
② `get_conversation_history` · `simulate_reply` · `list_conversations` · 요약 보고서에 바로 보이며,
③ `list_contact_memory` / `delete_contact_memory` 도구로 확인·정리할 수 있다.

무거운 외부 CRM 연동 없이 동작한다(LLM 키 없이도 규칙 기반으로 100% 동작).
"""

from __future__ import annotations

import re
from typing import Any

CATEGORY_LABELS: dict[str, str] = {
    "job": "직업",
    "interest": "관심사",
    "taste": "취향",
    "preferred_time": "선호 시간대",
    "location": "지역",
    "concern": "니즈·고민",
    "pet": "반려동물",
    "budget": "예산",
    "note": "메모",
}
CATEGORY_ORDER = ("job", "preferred_time", "location", "interest", "taste", "pet", "budget", "concern", "note")

JOB_WORDS: list[str] = [
    "회사원", "직장인", "개발자", "프로그래머", "엔지니어", "디자이너", "마케터", "기획자", "간호사", "의사",
    "선생님", "교사", "교수", "강사", "학생", "대학생", "대학원생", "프리랜서", "자영업", "사업가", "변호사",
    "회계사", "세무사", "연구원", "공무원", "군인", "요리사", "셰프", "작가", "유튜버", "약사", "치과의사",
    "한의사", "스튜어디스", "승무원", "상담사", "영업", "서비스직", "생산직", "농부", "은행원",
]
TASTE_WORDS: list[str] = [
    "조용한 곳", "조용한", "분위기 있는", "분위기 좋은", "와인", "커피", "카페", "차", "디저트", "맛집",
    "매운", "순한", "산책", "독서", "영화", "음악", "운동", "헬스", "요가", "필라테스", "여행", "사진",
    "게임", "등산", "캠핑", "요리", "베이킹", "전시", "공연", "뮤지컬", "콘서트", "드라마", "웹툰", "반려동물",
]
PET_WORDS: list[str] = ["강아지", "고양이", "반려견", "반려묘", "반려동물", "멍멍이", "냥이"]
REGION_WORDS: list[str] = [
    "서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종", "수원", "창원", "진해", "마산",
    "해운대", "센텀", "서면", "광안리", "강남", "서초", "송파", "마포", "홍대", "성수", "잠실", "여의도",
    "종로", "명동", "분당", "판교", "일산", "파주", "용인", "천안", "청주", "전주", "포항", "경주", "제주",
]

_TIME_HINT = r"(?:오전|오후|아침|점심|저녁|낮|밤|퇴근\s*후|퇴근하고)"
_DAY = r"(?:평일|주말|월요일|화요일|수요일|목요일|금요일|토요일|일요일|월~금)"
PREFERRED_TIME_RE = re.compile(rf"(?:{_DAY}\s*)?{_TIME_HINT}|{_DAY}")
INTEREST_RE = re.compile(r"([가-힣A-Za-z]{2,12})(?:을|를)?\s*(?:좋아해|좋아해요|좋아합니다|즐겨요|즐깁니다|즐겨|자주\s*(?:가|해)|관심(?:이|도)?\s*(?:많|있))")
HOBBY_RE = re.compile(r"(?:취미는|취미가|관심사는|관심사가|요즘\s*빠진\s*건)\s*([^.?!\n]{1,24})")
CONCERN_RE = re.compile(r"([^.?!\n]{0,24}(?:고민|걱정|불편|문제|증상|아프|아파|가려|필요해|필요합니다|원해요|원합니다|찾고\s*있|알아보고|궁금해요)[^.?!\n]{0,16})")
BUDGET_RE = re.compile(r"(\d+(?:\.\d+)?\s*(?:만\s*원|만원대|만원|원)(?:\s*대)?)")


def _clean(value: str, limit: int = 32) -> str:
    value = re.sub(r"\s+", " ", str(value or "")).strip(" .,!?~…\"'()[]")
    return value[:limit]


def _strip_particle(word: str) -> str:
    w = _clean(word)
    for suffix in ("을", "를", "은", "는", "이", "가", "도", "요"):
        if len(w) > len(suffix) + 1 and w.endswith(suffix):
            return w[: -len(suffix)]
    return w


def extract_contact_memories(text: str, *, max_items: int = 10) -> list[dict[str, Any]]:
    """상대 메시지 1건에서 정보·취향·관심사·선호 시간대·지역·니즈를 뽑아낸다(규칙 기반, LLM 불필요).

    돌려주는 항목: {"category", "label", "value", "tag"} — 같은 (category, value) 는 한 번만.
    """
    raw = str(text or "")
    if not raw.strip():
        return []
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    seen_values: set[str] = set()

    def _add(category: str, value: str) -> None:
        val = _clean(value)
        if not val:
            return
        key = (category, val)
        # 같은 값을 다른 카테고리(예: 관심사 '커피' vs 취향 '커피')에 중복 저장하지 않는다.
        if key in seen or val in seen_values:
            return
        seen.add(key)
        seen_values.add(val)
        label = CATEGORY_LABELS.get(category, category)
        found.append({"category": category, "label": label, "value": val, "tag": f"{label}: {val}"})

    lowered = raw.lower()
    for word in JOB_WORDS:
        if word in raw:
            _add("job", word)
            break
    for word in PET_WORDS:
        if word in raw:
            _add("pet", word)
            break

    # 선호 시간대 — 날짜/요일·시간 표현 (예: "다음 주 화요일 오전", "주말 오후", "평일 저녁")
    for m in PREFERRED_TIME_RE.finditer(raw):
        val = _clean(m.group(0))
        if val and len(val) <= 14:
            _add("preferred_time", val)
        if len([f for f in found if f["category"] == "preferred_time"]) >= 2:
            break

    # 지역
    for region in REGION_WORDS:
        if region in raw:
            # "부산 해운대"처럼 두 단어가 붙어 있으면 첫 번째만
            _add("location", region)
            if len([f for f in found if f["category"] == "location"]) >= 2:
                break

    # 관심사 ("커피 좋아해요", "요즘 빠진 건 등산")
    for m in INTEREST_RE.finditer(raw):
        val = _strip_particle(m.group(1))
        if val and val not in ("제가", "나는", "저는", "그거", "이거", "그것", "이것", "당신", "너무", "정말"):
            _add("interest", val)
    for m in HOBBY_RE.finditer(raw):
        _add("interest", m.group(1))

    # 취향 키워드
    for word in TASTE_WORDS:
        if word in raw:
            _add("taste", word)
            if len([f for f in found if f["category"] == "taste"]) >= 3:
                break

    # 예산
    m = BUDGET_RE.search(raw)
    if m:
        _add("budget", m.group(1))

    # 니즈·고민 (증상·불편·필요)
    m = CONCERN_RE.search(raw)
    if m:
        _add("concern", m.group(1))

    # 사용자가 직접 "제 이름은/불러 주세요" 같은 호칭을 밝힌 경우
    m = re.search(r"(?:이름은|제\s*이름은|불러\s*주세요)\s*([가-힣A-Za-z]{2,10})", raw)
    if m:
        _add("note", f"호칭: {_clean(m.group(1))}")

    order = {c: i for i, c in enumerate(CATEGORY_ORDER)}
    found.sort(key=lambda x: order.get(x["category"], 99))
    return found[:max_items]


# ---------------------------------------------------------------------------
# DB 연동 헬퍼 (db.py 의 contact_memory 테이블)
# ---------------------------------------------------------------------------
def record_contact_memories(
    conn: Any,
    *,
    conversation_id: str,
    platform: str,
    user_id: str,
    text: str,
) -> dict[str, Any]:
    """상대 메시지에서 메모를 추출해 contact_memory 테이블에 저장하고, 새로/기존 메모를 돌려준다."""
    from . import db

    extracted = extract_contact_memories(text)
    inserted: list[dict[str, Any]] = []
    if extracted and conversation_id:
        inserted = db.upsert_contact_memory(
            conn,
            conversation_id=conversation_id,
            platform=platform,
            user_id=user_id,
            items=extracted,
            source_text=str(text or "")[:200],
        )
    summary = contact_memory_summary(conn, conversation_id) if conversation_id else {"count": 0, "items": [], "grouped": {}, "tags": [], "summary": ""}
    new_items = [i for i in inserted if i.get("created")]
    return {
        "extracted": extracted,
        "new": new_items,
        "count": summary.get("count", 0),
        "tags": summary.get("tags", []),
        "summary": summary.get("summary", ""),
    }


def contact_memory_summary(conn: Any, conversation_id: str) -> dict[str, Any]:
    """대화 1건의 상대 정보 메모 요약 — grouped · tags · summary(한 줄)."""
    from . import db

    rows = db.list_contact_memory_db(conn, conversation_id=str(conversation_id or ""), limit=200)
    grouped: dict[str, list[str]] = {}
    for r in rows:
        grouped.setdefault(str(r.get("category") or "note"), []).append(str(r.get("value") or ""))
    parts: list[str] = []
    for cat in CATEGORY_ORDER:
        vals = grouped.get(cat) or []
        if vals:
            parts.append(f"{CATEGORY_LABELS.get(cat, cat)}: {', '.join(vals)}")
    tags = [f"{CATEGORY_LABELS.get(c.get('category'), c.get('category'))}: {c.get('value')}" for c in rows]
    return {
        "conversation_id": conversation_id,
        "count": len(rows),
        "items": rows,
        "grouped": grouped,
        "tags": tags,
        "summary": " · ".join(parts),
    }


def memory_llm_hint(memory_summary: dict[str, Any] | str | None) -> str:
    """LLM 시스템 프롬프트에 넣을 [상대 정보 메모] 블록."""
    if isinstance(memory_summary, dict):
        line = str(memory_summary.get("summary") or "").strip()
        count = int(memory_summary.get("count") or 0)
    else:
        line = str(memory_summary or "").strip()
        count = 1 if line else 0
    if not line:
        return (
            "[상대 정보 메모 — contact_memory] 아직 파악한 상대 정보가 없다. "
            "첫 대화에서는 이름·상황·관심사·취향을 한 가지씩 가볍게 물어보며 천천히 알아가라."
        )
    return (
        f"[상대 정보 메모 — contact_memory · {count}건] 지금까지 대화에서 파악한 상대: {line}. "
        "이 메모를 자연스럽게 대화에 활용하되 한 번에 나열하지 말고 한 가지씩 언급하며 친밀감을 쌓아라. "
        "아직 모르는 것은 질문으로 알아가라."
    )
