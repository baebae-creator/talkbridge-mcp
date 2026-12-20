"""설정·환경변수(.env) 로더.

우선순위: 프로세스 환경변수 > .env 파일
.env 탐색 순서: TALKBRIDGE_ENV_FILE → 현재 폴더 .env → 프로젝트 루트 .env

주요 환경변수(전체 목록은 .env.example 참고):
  [1] LINE Messaging API
    TALKBRIDGE_LINE_CHANNEL_ACCESS_TOKEN · TALKBRIDGE_LINE_CHANNEL_SECRET · TALKBRIDGE_LINE_BASE_URL
  [2] X (Twitter) API v2
    TALKBRIDGE_X_BEARER_TOKEN (OAuth 2.0) · TALKBRIDGE_X_CONSUMER_KEY / CONSUMER_SECRET /
    ACCESS_TOKEN / ACCESS_TOKEN_SECRET (OAuth 1.0a) · TALKBRIDGE_X_BOT_USER_ID · TALKBRIDGE_X_API_BASE
  [2-b] 카카오톡 비즈니스 (오픈빌더 스킬 서버 /webhook/kakao + 상담톡·알림톡 딜러사 아웃바운드)
    TALKBRIDGE_KAKAO_BOT_ID · TALKBRIDGE_KAKAO_CHANNEL_ID · TALKBRIDGE_KAKAO_PROVIDER(solapi|nhn|bizmsg|generic)
    · TALKBRIDGE_KAKAO_API_KEY · TALKBRIDGE_KAKAO_API_SECRET · TALKBRIDGE_KAKAO_SENDER_KEY
    · TALKBRIDGE_KAKAO_SENDER_PHONE · TALKBRIDGE_KAKAO_TEMPLATE_CODE · TALKBRIDGE_KAKAO_BASE_URL
    · TALKBRIDGE_KAKAO_WEBHOOK_SECRET · TALKBRIDGE_KAKAO_DELAY_MIN_S / MAX_S
    ※ 일반 개인 카카오톡은 연결 불가 — 사업자 카카오톡 채널(카카오 비즈니스) 전용
  [3] 선택 LLM
    TALKBRIDGE_OPENAI_API_KEY / TALKBRIDGE_OPENAI_MODEL / TALKBRIDGE_OPENAI_BASE_URL
    TALKBRIDGE_GEMINI_API_KEY / TALKBRIDGE_GEMINI_MODEL / TALKBRIDGE_GEMINI_BASE_URL
    TALKBRIDGE_LLM_PROVIDER=auto|openai|gemini|off · TALKBRIDGE_LLM_TIMEOUT
  [4] 안전 게이트 (핵심) — 기본은 적극 세일즈 모드(제한 풀림, 원할 때만 조임)
    TALKBRIDGE_ENABLE_LIVE=0                 실발송 게이트(옵트인). 0 이면 모든 발송은 드라이런
    TALKBRIDGE_AUTO_REPLY=1                  기본 24h 자동응답 모드
    TALKBRIDGE_KILL_SWITCH=0                 킬 스위치(환경변수) — 1 이면 모든 발송·자동응답 중단
    TALKBRIDGE_STOP_FILE                    STOP 파일 경로(기본 DB 폴더/STOP)
    TALKBRIDGE_OFFLINE=0                    오프라인(외부 API 호출 금지)
    TALKBRIDGE_X_DAILY_BUDGET_USD=50.00      X API 일일 비용 상한(USD) — 0 이면 무제한
    TALKBRIDGE_MAX_CONSECUTIVE_AUTO_REPLIES=0   스레드당 연속 자동응답 상한 — 0 이면 무제한(기본)
                                             별칭: TALKBRIDGE_MAX_CONSECUTIVE_BOT_REPLIES
    TALKBRIDGE_MAX_AUTO_REPLIES_PER_USER_PER_DAY=0  유저당 일일 자동응답 상한 — 0 이면 무제한(기본)
    TALKBRIDGE_COOLDOWN_SEC=0                같은 사용자 연속 자동응답 쿨다운(초) — 0 이면 없음(기본)
                                             별칭: TALKBRIDGE_COOLDOWN_S
    TALKBRIDGE_UNANSWERED_ESCALATE_AFTER=3   연속 미답변 메시지 에스컬레이션 임계값
    TALKBRIDGE_ESCALATION_ACK_ENABLED=1 · TALKBRIDGE_ESCALATE_ON_NO_FAQ=1
  [5] 자연스러운 랜덤 응답 지연 (지터 + 타이핑 시간)
    TALKBRIDGE_X_DELAY_MIN_S=5.0 · TALKBRIDGE_X_DELAY_MAX_S=25.0
    TALKBRIDGE_LINE_DELAY_MIN_S=1.5 · TALKBRIDGE_LINE_DELAY_MAX_S=8.0
    TALKBRIDGE_KAKAO_DELAY_MIN_S=0.5 · TALKBRIDGE_KAKAO_DELAY_MAX_S=2.5 (오픈빌더 스킬은 5초 응답 제한)
    TALKBRIDGE_TYPING_CPS=12.0 (답변 글자 수 기반 가산: 글자수 / CPS)
    TALKBRIDGE_LINE_REPLY_TOKEN_SAFE_MAX_S=20.0 (replyToken 안전 상한 — 초과 시 push 폴백)
    TALKBRIDGE_TEST_NO_SLEEP=0 (1 이면 실제 sleep 생략, 계산값만 기록)
  [6] 약속 · 캘린더 · 보고서
    TALKBRIDGE_GOOGLE_CALENDAR_ACCESS_TOKEN / REFRESH_TOKEN / CLIENT_ID / CLIENT_SECRET /
    CREDENTIALS · TALKBRIDGE_GOOGLE_CALENDAR_ID(=primary) · TALKBRIDGE_GOOGLE_CALENDAR_API_BASE /
    TOKEN_URI (GOOGLE_CALENDAR_* 접두사 없는 이름도 폴백으로 읽음)
    TALKBRIDGE_REPORTS_DIR=./reports · TALKBRIDGE_ICS_DIR=./data/calendar
  [7] 저장소 · 호스팅
    TALKBRIDGE_DB_PATH · TALKBRIDGE_SEED_SAMPLE · TALKBRIDGE_TRANSPORT(stdio 기본 | sse |
    streamable-http) · TALKBRIDGE_HOST · TALKBRIDGE_PORT · TALKBRIDGE_AUTH_TOKEN ·
    TALKBRIDGE_ALLOWED_HOSTS · TALKBRIDGE_WATCH_INTERVAL_SEC
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import __version__

APP_NAME = "talkbridge-mcp"

PACKAGE_DIR = Path(__file__).resolve().parent
DATA_DIR = PACKAGE_DIR / "data"
SAMPLE_DATA_PATH = DATA_DIR / "sample_data.json"
SAMPLE_EVENTS_PATH = DATA_DIR / "sample_events.json"
_PROJECT_ROOT_GUESS = PACKAGE_DIR.parent.parent

PLATFORMS = ("line", "x", "kakao_biz")
KAKAO_PROVIDERS = ("solapi", "nhn", "bizmsg", "generic")
AUTO_REPLY_MODES = ("auto", "off")
LLM_PROVIDERS = ("auto", "openai", "gemini", "off")
X_AUTH_MODES = ("auto", "bearer", "oauth1")

DEFAULT_X_DELAY_MIN_S = 5.0
DEFAULT_X_DELAY_MAX_S = 25.0
DEFAULT_LINE_DELAY_MIN_S = 1.5
DEFAULT_LINE_DELAY_MAX_S = 8.0
# 카카오톡 비즈니스 — 오픈빌더 스킬은 5초 안에 응답해야 하므로 지연 계산 범위를 짧게 둔다(실제 스킬 응답은 즉시 반환).
DEFAULT_KAKAO_DELAY_MIN_S = 0.5
DEFAULT_KAKAO_DELAY_MAX_S = 2.5
DEFAULT_KAKAO_SKILL_TIMEOUT_S = 5.0
DEFAULT_TYPING_CPS = 12.0
DEFAULT_LINE_REPLY_TOKEN_SAFE_MAX_S = 20.0

# 적극 세일즈 모드 기본값 — 루프 가드·쿨다운·예산은 기본 무제한/넉넉히 두고, 원할 때만 환경변수로 조인다.
DEFAULT_X_DAILY_BUDGET_USD = 50.0
DEFAULT_MAX_CONSECUTIVE_AUTO_REPLIES = 0  # 0 = 무제한
DEFAULT_MAX_AUTO_REPLIES_PER_USER_PER_DAY = 0  # 0 = 무제한
DEFAULT_COOLDOWN_SEC = 0  # 0 = 쿨다운 없음
# 적극 세일즈 모드 — 약속 목표에 대해 첫 망설임·거절이 왔을 때 대안을 제시하며 다시 클로징하는 횟수
MAX_DECLINE_FOLLOWUPS = 1
DEFAULT_UNANSWERED_ESCALATE_AFTER = 3
DEFAULT_HTTP_TIMEOUT = 15
DEFAULT_LLM_TIMEOUT = 20
DEFAULT_WATCH_INTERVAL_SEC = 300
DEFAULT_X_API_BASE = "https://api.x.com"
DEFAULT_LINE_BASE_URL = "https://api.line.me"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_GEMINI_MODEL = "gemini-2.0-flash"
DEFAULT_GOOGLE_CALENDAR_API_BASE = "https://www.googleapis.com"
DEFAULT_GOOGLE_CALENDAR_TOKEN_URI = "https://oauth2.googleapis.com/token"
DEFAULT_GOOGLE_CALENDAR_ID = "primary"
DEFAULT_USER_AGENT = f"talkbridge-mcp/{__version__} (auto-reply + appointment MCP)"

X_MAX_TWEET_CHARS = 280
LINE_MAX_TEXT_CHARS = 5000
KAKAO_MAX_TEXT_CHARS = 1000

_TRUE = {"1", "true", "yes", "on", "y"}


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def parse_env_file(path: Path) -> dict[str, str]:
    """간단한 KEY=VALUE .env 파서(주석·빈 줄·따옴표 처리)."""
    out: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        raw_value = value.strip()
        if raw_value[:1] in ("'", '"'):
            value = _strip_quotes(raw_value)
        else:
            value = _strip_quotes(raw_value.split(" #", 1)[0])
        out[key] = value
    return out


def env_file_candidates(env: dict[str, str] | None = None) -> list[Path]:
    env = os.environ if env is None else env
    candidates: list[Path] = []
    explicit = (env.get("TALKBRIDGE_ENV_FILE") or "").strip()
    if explicit:
        candidates.append(Path(explicit).expanduser())
    candidates.append(Path.cwd() / ".env")
    candidates.append(_PROJECT_ROOT_GUESS / ".env")
    seen: list[Path] = []
    for c in candidates:
        if c not in seen:
            seen.append(c)
    return seen


def load_env() -> dict[str, str]:
    """`.env` 파일 → 프로세스 환경변수 순으로 합친 dict. 프로세스 환경변수가 항상 우선."""
    merged: dict[str, str] = {}
    for candidate in env_file_candidates():
        if candidate.is_file():
            merged.update(parse_env_file(candidate))
            break  # 가장 먼저 찾은 .env 하나만 사용
    merged.update({k: v for k, v in os.environ.items()})
    return merged


def _raw(env: dict[str, str], suffix: str) -> str:
    value = env.get(f"TALKBRIDGE_{suffix}")
    return str(value).strip() if value is not None else ""


def _raw_any(env: dict[str, str], suffix: str) -> str:
    """TALKBRIDGE_<suffix> 우선, 없으면 접두사 없는 <suffix>(예: GOOGLE_CALENDAR_CREDENTIALS) 폴백."""
    value = _raw(env, suffix)
    if value:
        return value
    alt = env.get(suffix)
    return str(alt).strip() if alt is not None else ""


def _raw_first(env: dict[str, str], suffixes: list[str]) -> str:
    """여러 환경변수 이름을 순서대로 시도해 첫 번째 비어 있지 않은 TALKBRIDGE_<suffix> 값."""
    for suffix in suffixes:
        value = _raw(env, suffix)
        if value:
            return value
    return ""


def _int_raw(raw: str, default: int) -> int:
    if not raw:
        return default
    try:
        return int(float(raw))
    except ValueError:
        return default


def _flag(env: dict[str, str], suffix: str, default: bool = False) -> bool:
    raw = _raw(env, suffix).lower()
    if not raw:
        return default
    return raw in _TRUE


def _int(env: dict[str, str], suffix: str, default: int) -> int:
    raw = _raw(env, suffix)
    if not raw:
        return default
    try:
        return int(float(raw))
    except ValueError:
        return default


def _float(env: dict[str, str], suffix: str, default: float) -> float:
    raw = _raw(env, suffix)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _list(env: dict[str, str], suffix: str, default: list[str]) -> list[str]:
    raw = _raw(env, suffix)
    if not raw:
        return list(default)
    items = [x.strip() for x in raw.split(",")]
    return [x for x in items if x]


def _load_google_credentials(env: dict[str, str]) -> dict[str, Any]:
    """GOOGLE_CALENDAR_CREDENTIALS — JSON 문자열 또는 JSON 파일 경로를 dict 로 읽는다."""
    raw = _raw_any(env, "GOOGLE_CALENDAR_CREDENTIALS")
    if not raw:
        return {}
    text = raw
    if raw.startswith("{"):
        pass
    else:
        path = Path(raw).expanduser()
        try:
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
        except OSError:
            text = ""
    if not text:
        return {}
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


@dataclass
class Settings:
    env_file: str | None = None
    # [1] LINE
    line_channel_access_token: str = ""
    line_channel_secret: str = ""
    line_base_url: str = DEFAULT_LINE_BASE_URL
    # [2] X
    x_bearer_token: str = ""
    x_consumer_key: str = ""
    x_consumer_secret: str = ""
    x_access_token: str = ""
    x_access_token_secret: str = ""
    x_bot_user_id: str = ""
    x_bot_username: str = ""
    x_api_base: str = DEFAULT_X_API_BASE
    x_auth_mode: str = "auto"
    # [2-b] 카카오톡 비즈니스 (오픈빌더 스킬 서버 + 상담톡/알림톡 딜러사 아웃바운드)
    kakao_bot_id: str = ""
    kakao_channel_id: str = ""
    kakao_provider: str = ""  # "" | solapi | nhn | bizmsg | generic
    kakao_api_key: str = ""
    kakao_api_secret: str = ""
    kakao_sender_key: str = ""
    kakao_sender_phone: str = ""
    kakao_template_code: str = ""
    kakao_base_url: str = ""
    kakao_webhook_secret: str = ""
    # [3] LLM
    openai_api_key: str = ""
    openai_model: str = DEFAULT_OPENAI_MODEL
    openai_base_url: str = DEFAULT_OPENAI_BASE_URL
    gemini_api_key: str = ""
    gemini_model: str = DEFAULT_GEMINI_MODEL
    gemini_base_url: str = DEFAULT_GEMINI_BASE_URL
    llm_provider_pref: str = "auto"
    llm_timeout: int = DEFAULT_LLM_TIMEOUT
    # [4] 안전 게이트
    enable_live: bool = False
    auto_reply: bool = True
    kill_switch: bool = False
    offline: bool = False
    stop_file: Path | None = None
    x_daily_budget_usd: float = DEFAULT_X_DAILY_BUDGET_USD
    max_consecutive_auto_replies: int = DEFAULT_MAX_CONSECUTIVE_AUTO_REPLIES
    max_auto_replies_per_user_per_day: int = DEFAULT_MAX_AUTO_REPLIES_PER_USER_PER_DAY
    cooldown_sec: int = DEFAULT_COOLDOWN_SEC
    unanswered_escalate_after: int = DEFAULT_UNANSWERED_ESCALATE_AFTER
    escalation_ack_enabled: bool = True
    escalate_on_no_faq: bool = True
    # [5] 랜덤 지연
    x_delay_min_s: float = DEFAULT_X_DELAY_MIN_S
    x_delay_max_s: float = DEFAULT_X_DELAY_MAX_S
    line_delay_min_s: float = DEFAULT_LINE_DELAY_MIN_S
    line_delay_max_s: float = DEFAULT_LINE_DELAY_MAX_S
    kakao_delay_min_s: float = DEFAULT_KAKAO_DELAY_MIN_S
    kakao_delay_max_s: float = DEFAULT_KAKAO_DELAY_MAX_S
    typing_cps: float = DEFAULT_TYPING_CPS
    line_reply_token_safe_max_s: float = DEFAULT_LINE_REPLY_TOKEN_SAFE_MAX_S
    test_no_sleep: bool = False
    # [6] 약속·캘린더·보고서
    google_calendar_credentials: dict[str, Any] = field(default_factory=dict)
    google_calendar_access_token: str = ""
    google_calendar_refresh_token: str = ""
    google_calendar_client_id: str = ""
    google_calendar_client_secret: str = ""
    google_calendar_id: str = DEFAULT_GOOGLE_CALENDAR_ID
    google_calendar_api_base: str = DEFAULT_GOOGLE_CALENDAR_API_BASE
    google_calendar_token_uri: str = DEFAULT_GOOGLE_CALENDAR_TOKEN_URI
    reports_dir: Path = Path("./reports")
    ics_dir: Path = Path("./data/calendar")
    # [7] 저장소·호스팅
    db_path: Path = Path("./data/talkbridge.db")
    seed_sample_data: bool = True
    http_timeout: int = DEFAULT_HTTP_TIMEOUT
    user_agent: str = DEFAULT_USER_AGENT
    watch_interval_sec: int = DEFAULT_WATCH_INTERVAL_SEC

    # ---- 파생 상태 ----
    def line_configured(self) -> bool:
        return bool(self.line_channel_access_token)

    def x_oauth1_configured(self) -> bool:
        return bool(
            self.x_consumer_key
            and self.x_consumer_secret
            and self.x_access_token
            and self.x_access_token_secret
        )

    def x_configured(self) -> bool:
        return bool(self.x_bearer_token or self.x_oauth1_configured())

    def kakao_skill_configured(self) -> bool:
        """오픈빌더 스킬 서버용 식별자(봇 ID·채널 ID)가 있는지 — 스킬 응답만 쓸 때는 딜러사 키가 없어도 된다."""
        return bool(self.kakao_bot_id or self.kakao_channel_id)

    def kakao_outbound_configured(self) -> bool:
        """상담톡/알림톡 딜러사 아웃바운드 발송 자격증명이 갖춰졌는지."""
        provider = (self.kakao_provider or "").lower()
        if provider not in KAKAO_PROVIDERS:
            return False
        if not self.kakao_api_key:
            return False
        if provider == "generic":
            return bool(self.kakao_base_url)
        if provider == "solapi":
            return bool(self.kakao_api_secret and self.kakao_sender_key)
        return bool(self.kakao_sender_key and self.kakao_sender_phone)

    def kakao_configured(self) -> bool:
        return self.kakao_outbound_configured() or self.kakao_skill_configured()

    def platform_configured(self, platform: str) -> bool:
        p = str(platform).lower()
        if p == "line":
            return self.line_configured()
        if p == "x":
            return self.x_configured()
        if p == "kakao_biz":
            return self.kakao_configured()
        return False

    def platform_missing(self, platform: str) -> list[str]:
        p = str(platform).lower()
        if p == "line":
            need = [("TALKBRIDGE_LINE_CHANNEL_ACCESS_TOKEN", self.line_channel_access_token)]
        elif p == "x":
            if self.x_bearer_token or self.x_oauth1_configured():
                return []
            need = [("TALKBRIDGE_X_BEARER_TOKEN (or OAuth1: TALKBRIDGE_X_CONSUMER_KEY/SECRET + ACCESS_TOKEN/SECRET)", "")]
        elif p == "kakao_biz":
            if self.kakao_configured():
                return []
            need = [
                (
                    "TALKBRIDGE_KAKAO_BOT_ID · TALKBRIDGE_KAKAO_CHANNEL_ID (오픈빌더 스킬) 또는 "
                    "TALKBRIDGE_KAKAO_PROVIDER + TALKBRIDGE_KAKAO_API_KEY + TALKBRIDGE_KAKAO_SENDER_KEY (딜러사 아웃바운드)",
                    "",
                )
            ]
        else:
            return []
        return [name for name, value in need if not value]

    def configured_platforms(self) -> list[str]:
        return [p for p in PLATFORMS if self.platform_configured(p)]

    def llm_provider(self) -> str | None:
        """현재 사용할 LLM 제공자 — openai | gemini | None."""
        pref = (self.llm_provider_pref or "auto").lower()
        if pref == "off":
            return None
        if pref == "openai":
            return "openai" if self.openai_api_key else None
        if pref == "gemini":
            return "gemini" if self.gemini_api_key else None
        if self.openai_api_key:
            return "openai"
        if self.gemini_api_key:
            return "gemini"
        return None

    # Google Calendar 자격증명 — 환경변수/자격증명 번들에서 해석
    def _gcal_cred_field(self, key: str) -> str:
        return str(self.google_calendar_credentials.get(key) or "").strip()

    def google_calendar_configured(self) -> bool:
        if self.google_calendar_access_token or self._gcal_cred_field("access_token"):
            return True
        if self.google_calendar_refresh_token or self._gcal_cred_field("refresh_token"):
            return bool(
                (self.google_calendar_client_id or self._gcal_cred_field("client_id"))
                and (self.google_calendar_client_secret or self._gcal_cred_field("client_secret"))
            )
        return bool(self.google_calendar_credentials.get("access_token") or self.google_calendar_credentials.get("refresh_token"))

    def google_calendar_access_token_value(self) -> str:
        return (
            self.google_calendar_access_token
            or self._gcal_cred_field("access_token")
            or self._gcal_cred_field("token")
        )

    def google_calendar_refresh_token_value(self) -> str:
        return self.google_calendar_refresh_token or self._gcal_cred_field("refresh_token")

    def google_calendar_client_id_value(self) -> str:
        return self.google_calendar_client_id or self._gcal_cred_field("client_id")

    def google_calendar_client_secret_value(self) -> str:
        return self.google_calendar_client_secret or self._gcal_cred_field("client_secret")

    def google_calendar_calendar_id(self) -> str:
        return (
            self.google_calendar_id
            or self._gcal_cred_field("calendar_id")
            or DEFAULT_GOOGLE_CALENDAR_ID
        )

    # ---- 킬 스위치·게이트 ----
    def stop_file_active(self) -> bool:
        try:
            return bool(self.stop_file and Path(self.stop_file).exists())
        except OSError:
            return False

    def env_live_blocked_reason(self, platform: str | None = None) -> str | None:
        """환경변수·STOP 파일만 보는 실발송 게이트(DB 킬 스위치는 guard 에서 추가 검사)."""
        if self.kill_switch:
            return "TALKBRIDGE_KILL_SWITCH=1 (킬 스위치)"
        if self.stop_file_active():
            return f"STOP 파일 존재 ({self.stop_file})"
        if self.offline:
            return "TALKBRIDGE_OFFLINE=1"
        if not self.enable_live:
            return "TALKBRIDGE_ENABLE_LIVE=0 (실발송 게이트 꺼짐 — 드라이런)"
        if platform == "line" and not self.line_configured():
            return "LINE 자격증명 미설정 (TALKBRIDGE_LINE_CHANNEL_ACCESS_TOKEN)"
        if platform == "x" and not self.x_configured():
            return "X API 자격증명 미설정 (TALKBRIDGE_X_BEARER_TOKEN 또는 OAuth 1.0a 4종)"
        if platform == "kakao_biz" and not self.kakao_configured():
            return "카카오 비즈니스 자격증명 미설정 (TALKBRIDGE_KAKAO_BOT_ID·CHANNEL_ID 또는 TALKBRIDGE_KAKAO_PROVIDER·API_KEY·SENDER_KEY)"
        return None

    def live_ready(self, platform: str | None = None) -> bool:
        """실 API 호출(발송/조회)이 가능한가."""
        return self.env_live_blocked_reason(platform) is None

    def public_view(self) -> dict[str, Any]:
        """비밀 값을 제외한 설정 요약(키·토큰·시크릿 원문 미포함)."""
        return {
            "platforms": {
                "line": {
                    "configured": self.line_configured(),
                    "channel_secret_set": bool(self.line_channel_secret),
                    "missing": self.platform_missing("line"),
                },
                "x": {
                    "configured": self.x_configured(),
                    "bearer_set": bool(self.x_bearer_token),
                    "oauth1_configured": self.x_oauth1_configured(),
                    "bot_user_id_set": bool(self.x_bot_user_id),
                    "auth_mode": self.x_auth_mode,
                    "missing": self.platform_missing("x"),
                },
                "kakao_biz": {
                    "configured": self.kakao_configured(),
                    "skill_configured": self.kakao_skill_configured(),
                    "outbound_configured": self.kakao_outbound_configured(),
                    "provider": (self.kakao_provider or None),
                    "bot_id_set": bool(self.kakao_bot_id),
                    "channel_id_set": bool(self.kakao_channel_id),
                    "sender_key_set": bool(self.kakao_sender_key),
                    "webhook_secret_set": bool(self.kakao_webhook_secret),
                    "missing": self.platform_missing("kakao_biz"),
                },
            },
            "llm": {
                "provider": self.llm_provider(),
                "provider_pref": self.llm_provider_pref,
                "openai_key_set": bool(self.openai_api_key),
                "gemini_key_set": bool(self.gemini_api_key),
                "openai_model": self.openai_model,
                "gemini_model": self.gemini_model,
                "timeout_sec": self.llm_timeout,
            },
            "google_calendar": {
                "configured": self.google_calendar_configured(),
                "calendar_id": self.google_calendar_calendar_id(),
                "has_access_token": bool(self.google_calendar_access_token_value()),
                "has_refresh_token": bool(self.google_calendar_refresh_token_value()),
            },
            "guard": {
                "enable_live": self.enable_live,
                "auto_reply": self.auto_reply,
                "kill_switch_env": self.kill_switch,
                "offline": self.offline,
                "stop_file": str(self.stop_file) if self.stop_file else None,
                "stop_file_active": self.stop_file_active(),
                "x_daily_budget_usd": self.x_daily_budget_usd,
                "max_consecutive_auto_replies": self.max_consecutive_auto_replies,
                "max_auto_replies_per_user_per_day": self.max_auto_replies_per_user_per_day,
                "cooldown_sec": self.cooldown_sec,
                "unanswered_escalate_after": self.unanswered_escalate_after,
                "escalation_ack_enabled": self.escalation_ack_enabled,
                "escalate_on_no_faq": self.escalate_on_no_faq,
                "live_ready": self.live_ready(),
                "env_live_blocked_reason": self.env_live_blocked_reason(),
            },
            "delay": {
                "x_delay_min_s": self.x_delay_min_s,
                "x_delay_max_s": self.x_delay_max_s,
                "line_delay_min_s": self.line_delay_min_s,
                "line_delay_max_s": self.line_delay_max_s,
                "kakao_delay_min_s": self.kakao_delay_min_s,
                "kakao_delay_max_s": self.kakao_delay_max_s,
                "typing_cps": self.typing_cps,
                "line_reply_token_safe_max_s": self.line_reply_token_safe_max_s,
                "test_no_sleep": self.test_no_sleep,
            },
            "http_timeout": self.http_timeout,
            "user_agent": self.user_agent,
            "db_path": str(self.db_path),
            "seed_sample_data": self.seed_sample_data,
            "reports_dir": str(self.reports_dir),
            "ics_dir": str(self.ics_dir),
            "watch_interval_sec": self.watch_interval_sec,
        }


def _ordered_bounds(min_s: float, max_s: float) -> tuple[float, float]:
    """지연 경계 정리 — 음수는 0, min > max 이면 교환."""
    lo = max(0.0, float(min_s))
    hi = max(0.0, float(max_s))
    if hi < lo:
        lo, hi = hi, lo
    return lo, hi


def get_settings(env: dict[str, str] | None = None) -> Settings:
    env = load_env() if env is None else env
    env_file: str | None = None
    for candidate in env_file_candidates(env):
        if candidate.is_file():
            env_file = str(candidate)
            break

    def _path(suffix: str) -> Path | None:
        raw = _raw(env, suffix)
        return Path(raw).expanduser() if raw else None

    db_raw = _raw(env, "DB_PATH")
    db_path = Path(db_raw).expanduser() if db_raw else Path("./data/talkbridge.db")
    stop_file = _path("STOP_FILE") or (db_path.parent / "STOP")

    provider_pref = (_raw(env, "LLM_PROVIDER") or "auto").lower()
    if provider_pref not in LLM_PROVIDERS:
        provider_pref = "auto"

    auth_mode = (_raw(env, "X_AUTH_MODE") or "auto").lower()
    if auth_mode not in X_AUTH_MODES:
        auth_mode = "auto"

    x_min, x_max = _ordered_bounds(
        _float(env, "X_DELAY_MIN_S", DEFAULT_X_DELAY_MIN_S),
        _float(env, "X_DELAY_MAX_S", DEFAULT_X_DELAY_MAX_S),
    )
    l_min, l_max = _ordered_bounds(
        _float(env, "LINE_DELAY_MIN_S", DEFAULT_LINE_DELAY_MIN_S),
        _float(env, "LINE_DELAY_MAX_S", DEFAULT_LINE_DELAY_MAX_S),
    )
    k_min, k_max = _ordered_bounds(
        _float(env, "KAKAO_DELAY_MIN_S", DEFAULT_KAKAO_DELAY_MIN_S),
        _float(env, "KAKAO_DELAY_MAX_S", DEFAULT_KAKAO_DELAY_MAX_S),
    )
    kakao_provider = (_raw(env, "KAKAO_PROVIDER") or "").lower()
    if kakao_provider not in KAKAO_PROVIDERS:
        kakao_provider = ""
    typing_cps = _float(env, "TYPING_CPS", DEFAULT_TYPING_CPS)
    if typing_cps <= 0:
        typing_cps = DEFAULT_TYPING_CPS
    safe_max = _float(env, "LINE_REPLY_TOKEN_SAFE_MAX_S", DEFAULT_LINE_REPLY_TOKEN_SAFE_MAX_S)
    if safe_max <= 0:
        safe_max = DEFAULT_LINE_REPLY_TOKEN_SAFE_MAX_S

    creds = _load_google_credentials(env)
    gcal_access = _raw_any(env, "GOOGLE_CALENDAR_ACCESS_TOKEN")
    gcal_refresh = _raw_any(env, "GOOGLE_CALENDAR_REFRESH_TOKEN")
    gcal_client_id = _raw_any(env, "GOOGLE_CALENDAR_CLIENT_ID")
    gcal_client_secret = _raw_any(env, "GOOGLE_CALENDAR_CLIENT_SECRET")
    gcal_id = _raw_any(env, "GOOGLE_CALENDAR_ID") or DEFAULT_GOOGLE_CALENDAR_ID
    gcal_api_base = _raw_any(env, "GOOGLE_CALENDAR_API_BASE") or DEFAULT_GOOGLE_CALENDAR_API_BASE
    gcal_token_uri = _raw_any(env, "GOOGLE_CALENDAR_TOKEN_URI") or DEFAULT_GOOGLE_CALENDAR_TOKEN_URI

    return Settings(
        env_file=env_file,
        line_channel_access_token=_raw(env, "LINE_CHANNEL_ACCESS_TOKEN"),
        line_channel_secret=_raw(env, "LINE_CHANNEL_SECRET"),
        line_base_url=(_raw(env, "LINE_BASE_URL") or DEFAULT_LINE_BASE_URL).rstrip("/"),
        x_bearer_token=_raw(env, "X_BEARER_TOKEN"),
        x_consumer_key=_raw(env, "X_CONSUMER_KEY"),
        x_consumer_secret=_raw(env, "X_CONSUMER_SECRET"),
        x_access_token=_raw(env, "X_ACCESS_TOKEN"),
        x_access_token_secret=_raw(env, "X_ACCESS_TOKEN_SECRET"),
        x_bot_user_id=_raw(env, "X_BOT_USER_ID"),
        x_bot_username=_raw(env, "X_BOT_USERNAME"),
        x_api_base=(_raw(env, "X_API_BASE") or DEFAULT_X_API_BASE).rstrip("/"),
        x_auth_mode=auth_mode,
        kakao_bot_id=_raw(env, "KAKAO_BOT_ID"),
        kakao_channel_id=_raw(env, "KAKAO_CHANNEL_ID"),
        kakao_provider=kakao_provider,
        kakao_api_key=_raw(env, "KAKAO_API_KEY"),
        kakao_api_secret=_raw(env, "KAKAO_API_SECRET"),
        kakao_sender_key=_raw(env, "KAKAO_SENDER_KEY"),
        kakao_sender_phone=_raw(env, "KAKAO_SENDER_PHONE"),
        kakao_template_code=_raw(env, "KAKAO_TEMPLATE_CODE"),
        kakao_base_url=(_raw(env, "KAKAO_BASE_URL") or "").rstrip("/"),
        kakao_webhook_secret=_raw(env, "KAKAO_WEBHOOK_SECRET"),
        openai_api_key=_raw(env, "OPENAI_API_KEY"),
        openai_model=_raw(env, "OPENAI_MODEL") or DEFAULT_OPENAI_MODEL,
        openai_base_url=(_raw(env, "OPENAI_BASE_URL") or DEFAULT_OPENAI_BASE_URL).rstrip("/"),
        gemini_api_key=_raw(env, "GEMINI_API_KEY"),
        gemini_model=_raw(env, "GEMINI_MODEL") or DEFAULT_GEMINI_MODEL,
        gemini_base_url=(_raw(env, "GEMINI_BASE_URL") or DEFAULT_GEMINI_BASE_URL).rstrip("/"),
        llm_provider_pref=provider_pref,
        llm_timeout=max(1, _int(env, "LLM_TIMEOUT", DEFAULT_LLM_TIMEOUT)),
        enable_live=_flag(env, "ENABLE_LIVE", False),
        auto_reply=_flag(env, "AUTO_REPLY", True),
        kill_switch=_flag(env, "KILL_SWITCH", False),
        offline=_flag(env, "OFFLINE", False),
        stop_file=stop_file,
        x_daily_budget_usd=max(0.0, _float(env, "X_DAILY_BUDGET_USD", DEFAULT_X_DAILY_BUDGET_USD)),
        max_consecutive_auto_replies=max(
            0,
            _int_raw(
                _raw_first(env, ["MAX_CONSECUTIVE_AUTO_REPLIES", "MAX_CONSECUTIVE_BOT_REPLIES"]),
                DEFAULT_MAX_CONSECUTIVE_AUTO_REPLIES,
            ),
        ),
        max_auto_replies_per_user_per_day=max(0, _int(env, "MAX_AUTO_REPLIES_PER_USER_PER_DAY", DEFAULT_MAX_AUTO_REPLIES_PER_USER_PER_DAY)),
        cooldown_sec=max(0, _int_raw(_raw_first(env, ["COOLDOWN_SEC", "COOLDOWN_S"]), DEFAULT_COOLDOWN_SEC)),
        unanswered_escalate_after=max(0, _int(env, "UNANSWERED_ESCALATE_AFTER", DEFAULT_UNANSWERED_ESCALATE_AFTER)),
        escalation_ack_enabled=_flag(env, "ESCALATION_ACK_ENABLED", True),
        escalate_on_no_faq=_flag(env, "ESCALATE_ON_NO_FAQ", True),
        x_delay_min_s=x_min,
        x_delay_max_s=x_max,
        line_delay_min_s=l_min,
        line_delay_max_s=l_max,
        kakao_delay_min_s=k_min,
        kakao_delay_max_s=k_max,
        typing_cps=typing_cps,
        line_reply_token_safe_max_s=safe_max,
        test_no_sleep=_flag(env, "TEST_NO_SLEEP", False),
        google_calendar_credentials=creds,
        google_calendar_access_token=gcal_access,
        google_calendar_refresh_token=gcal_refresh,
        google_calendar_client_id=gcal_client_id,
        google_calendar_client_secret=gcal_client_secret,
        google_calendar_id=gcal_id,
        google_calendar_api_base=gcal_api_base.rstrip("/"),
        google_calendar_token_uri=gcal_token_uri,
        reports_dir=_path("REPORTS_DIR") or Path("./reports"),
        ics_dir=_path("ICS_DIR") or Path("./data/calendar"),
        db_path=db_path,
        seed_sample_data=_flag(env, "SEED_SAMPLE_DATA", True) if _raw(env, "SEED_SAMPLE_DATA") != "" else _flag(env, "SEED_SAMPLE", True),
        http_timeout=max(1, _int(env, "HTTP_TIMEOUT", DEFAULT_HTTP_TIMEOUT)),
        user_agent=_raw(env, "USER_AGENT") or DEFAULT_USER_AGENT,
        watch_interval_sec=max(30, _int(env, "WATCH_INTERVAL_SEC", DEFAULT_WATCH_INTERVAL_SEC)),
    )
