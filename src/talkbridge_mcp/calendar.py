"""캘린더 정리 — 표준 iCalendar(.ics) 파일 생성 + Google Calendar API 등록 어댑터.

- 확정된 약속(appointments)을 RFC 5545 iCalendar(.ics) 파일로 저장합니다(Google/Apple/Outlook 어디든 import 가능).
  * Asia/Seoul 타임존은 VTIMEZONE + `DTSTART;TZID=Asia/Seoul:YYYYMMDDTHHMMSS` 형식,
    그 외 타임존은 UTC(`...Z`) 형식으로 기록합니다.
  * 75옥텟 줄바꿈(folding) · TEXT 이스케이프 · 30분 전 VALARM 알림 포함.
- Google Calendar API:
  * 자격증명: TALKBRIDGE_GOOGLE_CALENDAR_ACCESS_TOKEN (또는 GOOGLE_CALENDAR_ACCESS_TOKEN)
    또는 REFRESH_TOKEN + CLIENT_ID + CLIENT_SECRET (토큰 자동 갱신),
    또는 TALKBRIDGE_GOOGLE_CALENDAR_CREDENTIALS (JSON 문자열/파일 경로: {"access_token": ...} 등)
  * `POST {API_BASE}/calendar/v3/calendars/{calendar_id}/events` (기본 calendar_id=primary)
  * 미설정 시 .ics 파일 + 구조화된 캘린더 이벤트 JSON 으로 대체합니다.
"""

from __future__ import annotations

import base64
import hashlib
import json
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .adapters import base
from .adapters.base import ApiError, NotConfiguredError
from .util import KST, now_iso, now_utc_compact, parse_dt, safe_filename

ICUL_UID_DOMAIN = "talkbridge-mcp"
_ACCESS_TOKEN_CACHE: dict[str, str] = {}


def clear_token_cache() -> None:
    _ACCESS_TOKEN_CACHE.clear()


# ---------------------------------------------------------------------------
# 구조화된 캘린더 이벤트 (Google Calendar Events: insert 요청 본문)
# ---------------------------------------------------------------------------
def build_calendar_event(appointment: dict[str, Any]) -> dict[str, Any]:
    tz = str(appointment.get("timezone") or "Asia/Seoul")
    title = str(appointment.get("title") or "약속")
    location = str(appointment.get("location") or "")
    desc_lines = []
    if appointment.get("memo"):
        desc_lines.append(str(appointment["memo"]))
    desc_lines.append(f"상대: {appointment.get('user_name') or appointment.get('user_id') or ''} ({appointment.get('platform') or ''})")
    desc_lines.append(f"대화 ID: {appointment.get('conversation_id') or ''}")
    desc_lines.append(f"약속 ID: {appointment.get('appointment_id') or ''}")
    return {
        "summary": title,
        "location": location,
        "description": "\n".join([x for x in desc_lines if x is not None]).strip(),
        "start": {"dateTime": str(appointment.get("start_ts") or ""), "timeZone": tz},
        "end": {"dateTime": str(appointment.get("end_ts") or ""), "timeZone": tz},
        "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 30}]},
        "transparency": "opaque",
        "status": "confirmed",
    }


# ---------------------------------------------------------------------------
# iCalendar (.ics)
# ---------------------------------------------------------------------------
def _ics_escape(value: Any) -> str:
    text = str(value if value is not None else "")
    text = text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    text = text.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")
    return text


def _fold_line(line: str) -> str:
    """RFC 5545 §3.1 — 75옥텟 초과 줄은 CRLF + 공백으로 접는다(멀티바이트 안전)."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    parts: list[str] = []
    idx = 0
    limit = 75
    while idx < len(raw):
        chunk = raw[idx : idx + limit]
        while chunk:
            try:
                parts.append(chunk.decode("utf-8"))
                break
            except UnicodeDecodeError:
                chunk = chunk[:-1]
        if not chunk:
            break
        idx += len(chunk)
        limit = 74  # 연속 줄은 앞 공백 1옥텟을 포함해 75옥텟
    return "\r\n ".join(parts)


def _resolve_tz(tz_name: str):
    name = str(tz_name or "Asia/Seoul")
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name), name
    except Exception:  # noqa: BLE001 - tzdata 없는 환경 폴백
        return KST, "Asia/Seoul"


def build_ics(appointment: dict[str, Any], dtstamp: str | None = None) -> str:
    """확정 약속 1건 → iCalendar 텍스트(CRLF)."""
    tz, tz_name = _resolve_tz(appointment.get("timezone") or "Asia/Seoul")
    start = parse_dt(appointment.get("start_ts"))
    end = parse_dt(appointment.get("end_ts"))
    if start is None or end is None:
        raise ValueError("약속 시작/종료 시각이 올바르지 않습니다.")
    start_local = start.astimezone(tz)
    end_local = end.astimezone(tz)
    attendee = appointment.get("user_name") or appointment.get("user_id") or ""
    desc = []
    if appointment.get("memo"):
        desc.append(str(appointment["memo"]))
    desc.append(f"상대: {attendee} ({appointment.get('platform', '')})")
    desc.append(f"대화 ID: {appointment.get('conversation_id', '')}")
    desc.append(f"약속 ID: {appointment.get('appointment_id', '')}")
    summary = appointment.get("title") or "약속"
    location = appointment.get("location") or ""

    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//talkbridge-mcp//TalkBridge Appointment//KO",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    if tz_name == "Asia/Seoul":
        lines += [
            "BEGIN:VTIMEZONE",
            "TZID:Asia/Seoul",
            "BEGIN:STANDARD",
            "DTSTART:19700101T000000",
            "TZOFFSETFROM:+0900",
            "TZOFFSETTO:+0900",
            "TZNAME:KST",
            "END:STANDARD",
            "END:VTIMEZONE",
        ]
    lines += [
        "BEGIN:VEVENT",
        f"UID:{appointment.get('appointment_id', 'appointment')}@{ICUL_UID_DOMAIN}",
        f"DTSTAMP:{dtstamp or now_utc_compact()}",
    ]
    if tz_name == "Asia/Seoul":
        lines.append(f"DTSTART;TZID=Asia/Seoul:{start_local.strftime('%Y%m%dT%H%M%S')}")
        lines.append(f"DTEND;TZID=Asia/Seoul:{end_local.strftime('%Y%m%dT%H%M%S')}")
    else:
        lines.append(f"DTSTART:{start.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
        lines.append(f"DTEND:{end.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
    lines += [
        f"SUMMARY:{_ics_escape(summary)}",
        f"LOCATION:{_ics_escape(location)}",
        f"DESCRIPTION:{_ics_escape(chr(10).join(desc))}",
        "STATUS:CONFIRMED",
        "TRANSP:OPAQUE",
        "BEGIN:VALARM",
        "TRIGGER:-PT30M",
        "ACTION:DISPLAY",
        f"DESCRIPTION:{_ics_escape('약속 30분 전 알림')}",
        "END:VALARM",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(_fold_line(line) for line in lines) + "\r\n"


def ics_path_for(appointment: dict[str, Any], settings: Any) -> Path:
    ics_dir = Path(getattr(settings, "ics_dir", Path("./data/calendar")))
    name = f"talkbridge_{safe_filename(str(appointment.get('appointment_id') or 'appointment'))}.ics"
    return ics_dir / name


def export_ics(appointment: dict[str, Any], settings: Any) -> dict[str, Any]:
    """약속 1건을 .ics 파일로 저장하고 경로·크기·내용을 돌려준다."""
    content = build_ics(appointment)
    path = ics_path_for(appointment, settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))
    return {
        "path": str(path),
        "abs_path": str(path.resolve()),
        "bytes": len(content.encode("utf-8")),
        "created": True,
        "content": content,
    }


# ---------------------------------------------------------------------------
# Google Calendar API
# ---------------------------------------------------------------------------
def google_calendar_configured(settings: Any) -> bool:
    try:
        return bool(settings.google_calendar_configured())
    except Exception:  # noqa: BLE001
        return False


def get_access_token(settings: Any, timeout: int = 15) -> str:
    """액세스 토큰 확보 — 직접 토큰 또는 refresh_token 으로 토큰 엔드포인트 갱신."""
    direct = ""
    try:
        direct = settings.google_calendar_access_token_value()
    except Exception:  # noqa: BLE001
        direct = getattr(settings, "google_calendar_access_token", "") or ""
    if direct:
        return direct
    refresh = settings.google_calendar_refresh_token_value()
    client_id = settings.google_calendar_client_id_value()
    client_secret = settings.google_calendar_client_secret_value()
    if not (refresh and client_id and client_secret):
        raise NotConfiguredError("Google Calendar 자격증명 미설정(access token 또는 refresh token+client).")
    cache_key = hashlib.sha1(f"{refresh}:{client_id}".encode("utf-8")).hexdigest()[:16]
    if cache_key in _ACCESS_TOKEN_CACHE:
        return _ACCESS_TOKEN_CACHE[cache_key]
    body = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh,
            "client_id": client_id,
            "client_secret": client_secret,
        }
    ).encode("utf-8")
    headers = {"Content-Type": "application/x-www-form-urlencoded", "User-Agent": getattr(settings, "user_agent", "talkbridge-mcp")}
    status, raw = base.http_request("POST", settings.google_calendar_token_uri, headers=headers, data=body, timeout=timeout)
    data = base.parse_json_body(status, raw, "Google OAuth token")
    token = str(data.get("access_token") or "")
    if not token:
        raise ApiError("Google OAuth 응답에 access_token 이 없습니다.")
    _ACCESS_TOKEN_CACHE[cache_key] = token
    return token


def register_google_event(settings: Any, appointment: dict[str, Any], *, timeout: int = 15) -> dict[str, Any]:
    """Google Calendar `POST /calendar/v3/calendars/{calendar_id}/events` — 미설정이면 .ics 대체 안내."""
    event_payload = build_calendar_event(appointment)
    calendar_id = settings.google_calendar_calendar_id()
    if not google_calendar_configured(settings):
        return {
            "provider": "ics_only",
            "configured": False,
            "registered": False,
            "calendar_id": calendar_id,
            "reason": "Google Calendar 자격증명 미설정 — .ics 파일과 구조화된 캘린더 이벤트 JSON 으로 대체합니다.",
            "event_payload": event_payload,
        }
    try:
        token = get_access_token(settings, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return {
            "provider": "google",
            "configured": True,
            "registered": False,
            "calendar_id": calendar_id,
            "error": f"{type(exc).__name__}: {str(exc)[:300]}",
            "event_payload": event_payload,
        }
    url = f"{settings.google_calendar_api_base.rstrip('/')}/calendar/v3/calendars/{urllib.parse.quote(calendar_id, safe='')}/events"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=UTF-8",
        "User-Agent": getattr(settings, "user_agent", "talkbridge-mcp"),
    }
    data = json.dumps(event_payload, ensure_ascii=False).encode("utf-8")
    try:
        status, raw = base.http_request("POST", url, headers=headers, data=data, timeout=timeout)
        parsed = base.parse_json_body(status, raw, "Google Calendar")
    except Exception as exc:  # noqa: BLE001
        return {
            "provider": "google",
            "configured": True,
            "registered": False,
            "calendar_id": calendar_id,
            "error": f"{type(exc).__name__}: {str(exc)[:300]}",
            "event_payload": event_payload,
        }
    return {
        "provider": "google",
        "configured": True,
        "registered": True,
        "calendar_id": calendar_id,
        "event_id": str(parsed.get("id") or ""),
        "html_link": str(parsed.get("htmlLink") or ""),
        "status": str(parsed.get("status") or "confirmed"),
        "http_status": int(status),
        "event_payload": event_payload,
        "registered_at": now_iso(),
    }
