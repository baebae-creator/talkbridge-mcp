"""pytest 공용 픽스처 — 테스트마다 TALKBRIDGE_* 환경변수 초기화, 임시 cwd·DB·보고서/ICS 폴더 격리.

기본값: TALKBRIDGE_TEST_NO_SLEEP=1 (실제 sleep 없이 지연 계산값 검증), TALKBRIDGE_COOLDOWN_SEC=0
(쿨다운 테스트는 각 테스트에서 명시적으로 켬), TALKBRIDGE_ENABLE_LIVE=0 (드라이런 기본).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from talkbridge_mcp import calendar as calendar_mod  # noqa: E402
from talkbridge_mcp import config, db  # noqa: E402
from talkbridge_mcp.adapters import base, kakao as kakao_adapter, line as line_adapter, x as x_adapter  # noqa: E402


class HttpMock:
    """urllib 대신 쓰이는 모의 HTTP — 호출 기록 + 경로 부분일치 라우팅."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.routes: list[tuple[str, str, int, bytes]] = []

    def add(self, method: str, url_contains: str, status: int = 200, body: Any = None) -> "HttpMock":
        if body is None:
            body = {}
        raw = body if isinstance(body, (bytes, bytearray)) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.routes.append((method.upper(), url_contains, status, bytes(raw)))
        return self

    def __call__(self, method: str, url: str, headers: dict[str, str] | None = None, data: bytes | None = None, timeout: int = 15):
        self.calls.append({"method": method.upper(), "url": url, "headers": dict(headers or {}), "data": data, "timeout": timeout})
        for m, sub, status, body in reversed(self.routes):  # 나중에 추가한 라우트가 우선
            if m == method.upper() and sub in url:
                return status, body
        return 404, b'{"error":"not_mocked","url":"' + url.encode("utf-8") + b'"}'

    def calls_to(self, url_contains: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if url_contains in c["url"]]

    def json_body(self, call: dict[str, Any]) -> Any:
        return json.loads((call.get("data") or b"{}").decode("utf-8"))


@pytest.fixture(autouse=True)
def tb_env(tmp_path, monkeypatch):
    """모든 테스트: TALKBRIDGE_* · GOOGLE_CALENDAR_* 제거 → 임시 cwd·.env·DB·보고서·ICS 폴더로 격리."""
    for key in list(os.environ.keys()):
        if key.startswith(("TALKBRIDGE_", "GOOGLE_CALENDAR_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TALKBRIDGE_ENV_FILE", str(tmp_path / ".env.test-isolated"))
    monkeypatch.setenv("TALKBRIDGE_DB_PATH", str(tmp_path / "data" / "talkbridge.db"))
    monkeypatch.setenv("TALKBRIDGE_ICS_DIR", str(tmp_path / "data" / "calendar"))
    monkeypatch.setenv("TALKBRIDGE_REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setenv("TALKBRIDGE_TEST_NO_SLEEP", "1")
    monkeypatch.setenv("TALKBRIDGE_COOLDOWN_SEC", "0")
    calendar_mod.clear_token_cache()
    yield tmp_path
    calendar_mod.clear_token_cache()


@pytest.fixture
def settings():
    return config.get_settings()


@pytest.fixture
def http_mock(monkeypatch):
    """base.http_request · line.http_request · x.http_request 를 모두 모의 객체로 교체."""
    mock = HttpMock()
    monkeypatch.setattr(base, "http_request", mock)
    monkeypatch.setattr(line_adapter, "http_request", mock)
    monkeypatch.setattr(x_adapter, "http_request", mock)
    monkeypatch.setattr(kakao_adapter, "http_request", mock)
    return mock


def set_live_env(monkeypatch) -> None:
    """실발송 게이트 열린 상태 — 더미 자격증명(LINE + X bearer + X OAuth1)."""
    monkeypatch.setenv("TALKBRIDGE_ENABLE_LIVE", "1")
    monkeypatch.setenv("TALKBRIDGE_LINE_CHANNEL_ACCESS_TOKEN", "line-test-access-token")
    monkeypatch.setenv("TALKBRIDGE_LINE_CHANNEL_SECRET", "line-test-channel-secret")
    monkeypatch.setenv("TALKBRIDGE_X_BEARER_TOKEN", "x-test-bearer-token")
    monkeypatch.setenv("TALKBRIDGE_X_CONSUMER_KEY", "x-test-consumer-key")
    monkeypatch.setenv("TALKBRIDGE_X_CONSUMER_SECRET", "x-test-consumer-secret")
    monkeypatch.setenv("TALKBRIDGE_X_ACCESS_TOKEN", "x-test-access-token")
    monkeypatch.setenv("TALKBRIDGE_X_ACCESS_TOKEN_SECRET", "x-test-access-token-secret")
    monkeypatch.setenv("TALKBRIDGE_X_BOT_USER_ID", "x_bot_1")


@pytest.fixture
def live_env(monkeypatch):
    set_live_env(monkeypatch)
    return config.get_settings()


@pytest.fixture
def sample_events() -> dict[str, Any]:
    return json.loads(config.SAMPLE_EVENTS_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def session(settings):
    """시드가 끝난 DB 세션 제너레이터 — 테스트 코드에서 with session as conn 형태로 사용."""
    from contextlib import contextmanager

    @contextmanager
    def _open():
        with db.session(settings.db_path, settings) as conn:
            yield conn

    return _open
