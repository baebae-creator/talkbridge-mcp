"""어댑터 공통 — 예외 · 표준 라이브러리 urllib HTTP 헬퍼 · 쿼리 빌더."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class TalkBridgeError(Exception):
    """talkbridge-mcp 어댑터 공통 예외."""


class NotConfiguredError(TalkBridgeError):
    """자격증명이 없어 실 API를 쓸 수 없음."""


class LiveDisabledError(TalkBridgeError):
    """실발송 게이트(TALKBRIDGE_ENABLE_LIVE)가 꺼져 있음."""


class ApiError(TalkBridgeError):
    """외부 API가 오류 상태를 반환."""

    def __init__(self, message: str, status: int | None = None, body: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.body = (body or "")[:800]


class SignatureError(TalkBridgeError):
    """웹훅 서명 검증 실패."""


def http_request(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: int = 15,
) -> tuple[int, bytes]:
    """urllib 기반 HTTP 요청(테스트에서 monkeypatch 가능). 오류 상태도 (status, body) 로 돌려준다."""
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - 고정된 https API
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read() if hasattr(exc, "read") else b""
        return int(exc.code), body
    except urllib.error.URLError as exc:
        raise ApiError(f"네트워크 오류: {exc.reason}") from exc


def parse_json_body(status: int, body: bytes, what: str = "API") -> Any:
    if status >= 400:
        text = body.decode("utf-8", "replace") if body else ""
        raise ApiError(f"{what} 오류 {status}: {text[:300]}", status=status, body=text)
    if not body:
        return {}
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ApiError(f"{what} 응답 JSON 파싱 실패: {exc}") from exc


def build_query(params: dict[str, Any]) -> str:
    return urllib.parse.urlencode({k: v for k, v in params.items() if v is not None and v != ""})


def json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")
