"""공용 유틸 — 시간(KST) · JSON 직렬화 · 날짜/시각 파싱 · 정수/실수 정리 · ID 생성."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

KST = timezone(timedelta(hours=9))
DEFAULT_TZ_NAME = "Asia/Seoul"


def now_kst() -> datetime:
    return datetime.now(KST)


def now_iso() -> str:
    """ISO 8601 KST 문자열 (초 단위). 예: 2026-12-19T18:45:00+09:00"""
    return now_kst().isoformat(timespec="seconds")


def today_kst() -> date:
    return now_kst().date()


def today_str() -> str:
    return today_kst().isoformat()


def now_utc_compact() -> str:
    """iCalendar DTSTAMP 형식 (UTC). 예: 20261219T130500Z"""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def to_json(data: Any) -> str:
    """MCP 도구 응답용 JSON 문자열(한글 그대로, 기본값은 str 변환)."""
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def parse_date(value: Any) -> date | None:
    """'2026-12-17' · '2026-12-17T22:08:15+00:00' → date (실패 시 None)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def parse_dt(value: Any) -> datetime | None:
    """ISO 8601 문자열 → aware datetime(KST). 실패 시 None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=KST)
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    return dt.astimezone(KST)


def parse_hhmm(value: Any) -> tuple[int, int] | None:
    """'15:00' · '9:5' · '1500' → (시, 분). 실패 시 None."""
    text = str(value or "").strip().replace(".", ":")
    if not text:
        return None
    if ":" in text:
        hh, _, mm = text.partition(":")
        try:
            h, m = int(hh), int(mm)
        except ValueError:
            return None
    elif text.isdigit() and len(text) in (3, 4):
        h, m = int(text[:-2]), int(text[-2:])
    else:
        return None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return h, m


def date_range(since: date, until: date) -> list[date]:
    """since ~ until(포함) 날짜 목록."""
    if since > until:
        return []
    out: list[date] = []
    cur = since
    while cur <= until:
        out.append(cur)
        cur += timedelta(days=1)
    return out


def clamp_int(value: Any, default: int, min_value: int | None = None, max_value: int | None = None) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        v = default
    if min_value is not None:
        v = max(min_value, v)
    if max_value is not None:
        v = min(max_value, v)
    return v


def clamp_float(value: Any, default: float, min_value: float | None = None, max_value: float | None = None) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = default
    if min_value is not None:
        v = max(min_value, v)
    if max_value is not None:
        v = min(max_value, v)
    return v


def parse_json_arg(value: Any) -> Any:
    """도구 인자로 들어온 JSON 문자열을 dict/list 로 파싱(이미 객체면 그대로)."""
    if isinstance(value, (dict, list)):
        return value
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return json.loads(text)


def truncate(text: str, limit: int = 400) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def round2(value: float | None) -> float | None:
    if value is None:
        return None
    return round(float(value), 2)


def round3(value: float | None) -> float | None:
    if value is None:
        return None
    return round(float(value), 3)


def slug_id(prefix: str, text: str) -> str:
    """'faq' + 짧은 안정 해시 — id 없는 규칙에 부여."""
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
    return f"{prefix}-{digest}"


def new_id(prefix: str, n: int = 10) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:n]}"


def safe_filename(text: str, replacement: str = "_") -> str:
    """경로 구분자·제어문자만 치환한 파일명 조각(대화 ID 의 ':' 는 유지)."""
    import re

    cleaned = re.sub(r"[\\/\x00-\x1f<>\"|?*]", replacement, str(text or ""))
    cleaned = cleaned.replace("..", replacement * 2)
    return cleaned.strip() or "unknown"
