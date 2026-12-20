"""SQLite 저장소 — 대화(conversations) · 메시지(messages) · 페르소나(personas) ·
FAQ 규칙(faq_rules) · 에스컬레이션(escalations) · 비용 원장(cost_ledger) ·
약속(appointments) · 런타임 상태(runtime_state: 킬 스위치·자동응답 모드·워커 기록).

기본 경로: TALKBRIDGE_DB_PATH (기본 ./data/talkbridge.db)
첫 연결 시 기본 페르소나 1개 + 기본 FAQ 규칙 6개 + (TALKBRIDGE_SEED_SAMPLE=1 이면)
샘플 대화 3건·메시지·에스컬레이션 1건(is_sample=1)을 자동 시드합니다.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from .util import KST, now_iso, now_kst, today_str

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS conversations (
    conversation_id TEXT PRIMARY KEY,
    platform TEXT NOT NULL DEFAULT '',
    user_id TEXT NOT NULL DEFAULT '',
    user_name TEXT NOT NULL DEFAULT '',
    thread_id TEXT NOT NULL DEFAULT '',
    persona_id TEXT NOT NULL DEFAULT 'default',
    status TEXT NOT NULL DEFAULT 'open',               -- open / escalated / closed
    auto_reply_enabled INTEGER NOT NULL DEFAULT 1,
    consecutive_auto_replies INTEGER NOT NULL DEFAULT 0,
    last_auto_reply_ts TEXT NOT NULL DEFAULT '',
    last_message_ts TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_conversations_platform ON conversations(platform);
CREATE INDEX IF NOT EXISTS idx_conversations_user ON conversations(platform, user_id);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL DEFAULT 'in',             -- in / out
    role TEXT NOT NULL DEFAULT 'user',                -- user / assistant / operator / system
    user_id TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',                     -- 마스킹된 본문(원문 PII 미저장)
    external_id TEXT NOT NULL DEFAULT '',
    reply_to TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'received',           -- received / auto_replied / dry_run / sent / failed / skipped_* / blocked_*
    matched_faq_id TEXT NOT NULL DEFAULT '',
    escalation_id TEXT NOT NULL DEFAULT '',
    delay_s REAL,
    scheduled_delay_s REAL,
    is_sample INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);
CREATE INDEX IF NOT EXISTS idx_messages_ext ON messages(platform, external_id);
CREATE INDEX IF NOT EXISTS idx_messages_user ON messages(platform, user_id, ts);

CREATE TABLE IF NOT EXISTS personas (
    persona_id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    tone_preset TEXT NOT NULL DEFAULT 'charming',
    tone TEXT NOT NULL DEFAULT '',
    system_prompt TEXT NOT NULL DEFAULT '',
    banned_words_json TEXT NOT NULL DEFAULT '[]',
    fallback_reply TEXT NOT NULL DEFAULT '',
    greeting TEXT NOT NULL DEFAULT '',
    escalation_ack TEXT NOT NULL DEFAULT '',
    style_profile_json TEXT NOT NULL DEFAULT '{}',
    few_shot_json TEXT NOT NULL DEFAULT '[]',
    delay_min_s REAL,
    delay_max_s REAL,
    typing_cps REAL,
    pacing TEXT NOT NULL DEFAULT '',                  -- '' = 프리셋 기본 호흡 · fast | normal | slow
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS faq_rules (
    faq_id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT 'all',
    keywords_json TEXT NOT NULL DEFAULT '[]',
    pattern TEXT NOT NULL DEFAULT '',
    reply TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    requires_human INTEGER NOT NULL DEFAULT 0,
    hit_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS escalations (
    escalation_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    user_id TEXT NOT NULL DEFAULT '',
    message_id INTEGER,
    triggers_json TEXT NOT NULL DEFAULT '[]',
    reason TEXT NOT NULL DEFAULT '',
    original_text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',              -- open / resolved
    priority INTEGER NOT NULL DEFAULT 0,
    ack_message_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    resolved_at TEXT NOT NULL DEFAULT '',
    resolved_by TEXT NOT NULL DEFAULT '',
    resolution_note TEXT NOT NULL DEFAULT '',
    is_sample INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_escalations_status ON escalations(status);
CREATE INDEX IF NOT EXISTS idx_escalations_conv ON escalations(conversation_id);

CREATE TABLE IF NOT EXISTS cost_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT 'x',
    operation TEXT NOT NULL DEFAULT '',
    units REAL NOT NULL DEFAULT 1,
    unit_cost_usd REAL NOT NULL DEFAULT 0,
    amount_usd REAL NOT NULL DEFAULT 0,
    conversation_id TEXT NOT NULL DEFAULT '',
    message_id INTEGER,
    status TEXT NOT NULL DEFAULT 'recorded',
    is_estimate INTEGER NOT NULL DEFAULT 1,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_cost_day ON cost_ledger(platform, day);

CREATE TABLE IF NOT EXISTS appointments (
    appointment_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    user_id TEXT NOT NULL DEFAULT '',
    user_name TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    memo TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    start_ts TEXT NOT NULL DEFAULT '',
    end_ts TEXT NOT NULL DEFAULT '',
    timezone TEXT NOT NULL DEFAULT 'Asia/Seoul',
    status TEXT NOT NULL DEFAULT 'proposed',          -- proposed(목표) / confirmed / cancelled / completed / superseded
    source TEXT NOT NULL DEFAULT 'goal',              -- goal / finalize / conversation_acceptance
    calendar_event_id TEXT NOT NULL DEFAULT '',
    calendar_provider TEXT NOT NULL DEFAULT '',       -- google / ics_only / none
    calendar_link TEXT NOT NULL DEFAULT '',
    ics_path TEXT NOT NULL DEFAULT '',
    report_path TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    confirmed_at TEXT NOT NULL DEFAULT '',
    is_sample INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_appointments_conv ON appointments(conversation_id);
CREATE INDEX IF NOT EXISTS idx_appointments_status ON appointments(status);
CREATE INDEX IF NOT EXISTS idx_appointments_start ON appointments(start_ts);

CREATE TABLE IF NOT EXISTS runtime_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

-- 상대 정보 메모(contact_memory) — 대화 중 자동 추출한 직업·관심사·취향·선호 시간대·지역·니즈
CREATE TABLE IF NOT EXISTS contact_memory (
    memory_id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    user_id TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'note',
    value TEXT NOT NULL DEFAULT '',
    source_text TEXT NOT NULL DEFAULT '',
    mentions INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(conversation_id, category, value)
);
CREATE INDEX IF NOT EXISTS idx_contact_memory_conv ON contact_memory(conversation_id);
CREATE INDEX IF NOT EXISTS idx_contact_memory_category ON contact_memory(category);
"""

SEED_VERSION = "1"


def connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    init_db(conn)
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    """기존 DB 에 없는 컬럼을 ALTER TABLE 로 추가한다(경량 마이그레이션)."""
    try:
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}  # noqa: S608 - 고정 테이블명
    except sqlite3.Error:
        return
    if column not in cols:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")  # noqa: S608
        except sqlite3.Error:
            pass


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    # 기존 DB 마이그레이션 — 내 말투 복제(Style Clone) 지문·예시 컬럼
    _ensure_column(conn, "personas", "style_profile_json", "TEXT NOT NULL DEFAULT '{}'")
    _ensure_column(conn, "personas", "few_shot_json", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(conn, "personas", "pacing", "TEXT NOT NULL DEFAULT ''")
    conn.commit()


@contextmanager
def session(db_path: str | Path, settings: Any = None) -> Iterator[sqlite3.Connection]:
    """DB 세션 — 연결·스키마 초기화·기본 시드까지 보장한다."""
    conn = connect(db_path)
    try:
        if settings is None:
            from . import config

            settings = config.get_settings()
        ensure_seeded(conn, settings)
        yield conn
        conn.commit()
    finally:
        conn.close()


def _rows(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]


def _loads(text: Any, default: Any = None) -> Any:
    try:
        out = json.loads(text or "{}")
        return out
    except (TypeError, json.JSONDecodeError):
        return {} if default is None else default


def _dumps(value: Any) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


# ---------------------------------------------------------------------------
# 시드
# ---------------------------------------------------------------------------
def ensure_seeded(conn: sqlite3.Connection, settings: Any = None) -> bool:
    if get_state(conn, "seed_version") == SEED_VERSION:
        return False
    from . import persona as persona_mod

    seed_default_personas(conn, persona_mod.DEFAULT_PERSONA)
    seed_default_faq_rules(conn, persona_mod.DEFAULT_FAQ_RULES)
    if settings is not None and getattr(settings, "seed_sample_data", True):
        seed_sample_data(conn)
    set_state(conn, "seed_version", SEED_VERSION)
    conn.commit()
    return True


def seed_default_personas(conn: sqlite3.Connection, default_persona: dict[str, Any]) -> None:
    existing = conn.execute("SELECT persona_id FROM personas WHERE persona_id = ?", (default_persona["persona_id"],)).fetchone()
    if existing:
        return
    now = now_iso()
    conn.execute(
        """INSERT INTO personas(persona_id, name, tone_preset, tone, system_prompt, banned_words_json, fallback_reply, greeting,
                                escalation_ack, delay_min_s, delay_max_s, typing_cps, enabled, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            default_persona["persona_id"],
            default_persona.get("name", ""),
            default_persona.get("tone_preset", "charming"),
            default_persona.get("tone", ""),
            default_persona.get("system_prompt", ""),
            _dumps(default_persona.get("banned_words", [])),
            default_persona.get("fallback_reply", ""),
            default_persona.get("greeting", ""),
            default_persona.get("escalation_ack", ""),
            default_persona.get("delay_min_s"),
            default_persona.get("delay_max_s"),
            default_persona.get("typing_cps"),
            1 if default_persona.get("enabled", True) else 0,
            now,
            now,
        ),
    )


def seed_default_faq_rules(conn: sqlite3.Connection, rules: list[dict[str, Any]]) -> None:
    now = now_iso()
    for rule in rules or []:
        if conn.execute("SELECT faq_id FROM faq_rules WHERE faq_id = ?", (rule["faq_id"],)).fetchone():
            continue
        conn.execute(
            """INSERT INTO faq_rules(faq_id, name, platform, keywords_json, pattern, reply, priority, enabled,
                                     requires_human, hit_count, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,0,?,?)""",
            (
                rule["faq_id"],
                rule.get("name", ""),
                rule.get("platform", "all"),
                _dumps(rule.get("keywords", [])),
                rule.get("pattern", ""),
                rule.get("reply", ""),
                int(rule.get("priority", 0)),
                1 if rule.get("enabled", True) else 0,
                1 if rule.get("requires_human", False) else 0,
                now,
                now,
            ),
        )


def seed_sample_data(conn: sqlite3.Connection) -> int:
    """내장 샘플 대화·메시지·에스컬레이션(is_sample=1)을 넣는다."""
    from . import config

    path = config.SAMPLE_DATA_PATH
    if not path.is_file():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    now = now_iso()
    inserted = 0
    for c in data.get("conversations", []) or []:
        cid = str(c.get("conversation_id") or "")
        if not cid or get_conversation(conn, cid):
            continue
        conn.execute(
            """INSERT INTO conversations(conversation_id, platform, user_id, user_name, thread_id, persona_id, status,
                 auto_reply_enabled, consecutive_auto_replies, last_auto_reply_ts, last_message_ts, created_at, updated_at, meta_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                cid,
                c.get("platform", ""),
                c.get("user_id", ""),
                c.get("user_name", ""),
                c.get("thread_id", c.get("user_id", "")),
                c.get("persona_id", "default"),
                c.get("status", "open"),
                1 if c.get("auto_reply_enabled", True) else 0,
                int(c.get("consecutive_auto_replies", 0)),
                c.get("last_auto_reply_ts", ""),
                c.get("last_message_ts", c.get("updated_at", now)),
                c.get("created_at", now),
                c.get("updated_at", now),
                _dumps(c.get("meta", {})),
            ),
        )
        inserted += 1
        ext_ids: dict[str, int] = {}
        for m in c.get("messages", []) or []:
            mid = insert_message(
                conn,
                ts=m.get("ts", now),
                conversation_id=cid,
                platform=c.get("platform", ""),
                direction=m.get("direction", "in"),
                role=m.get("role", "user" if m.get("direction", "in") == "in" else "assistant"),
                user_id=c.get("user_id", ""),
                text=m.get("text", ""),
                external_id=m.get("external_id", ""),
                reply_to=m.get("reply_to", ""),
                status=m.get("status", "received"),
                matched_faq_id=m.get("matched_faq_id", ""),
                escalation_id=m.get("escalation_id", ""),
                delay_s=m.get("delay_s"),
                scheduled_delay_s=m.get("scheduled_delay_s"),
                is_sample=True,
                meta=m.get("meta"),
            )
            inserted += 1
            if m.get("external_id"):
                ext_ids[str(m["external_id"])] = mid
    for e in data.get("escalations", []) or []:
        eid = str(e.get("escalation_id") or "")
        if not eid or get_escalation(conn, eid):
            continue
        msg_id = None
        if e.get("message_external_id"):
            row = conn.execute("SELECT id FROM messages WHERE external_id = ?", (str(e["message_external_id"]),)).fetchone()
            msg_id = row["id"] if row else None
        conn.execute(
            """INSERT INTO escalations(escalation_id, conversation_id, platform, user_id, message_id, triggers_json,
                 reason, original_text, status, priority, ack_message_id, created_at, updated_at, is_sample)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                eid,
                e.get("conversation_id", ""),
                e.get("platform", ""),
                e.get("user_id", ""),
                msg_id,
                _dumps(e.get("triggers", [])),
                e.get("reason", ""),
                e.get("original_text", ""),
                e.get("status", "open"),
                int(e.get("priority", 0)),
                None,
                e.get("created_at", now),
                e.get("updated_at", e.get("created_at", now)),
                1,
            ),
        )
        if msg_id:
            conn.execute("UPDATE messages SET escalation_id = ? WHERE id = ?", (eid, msg_id))
        inserted += 1
    if inserted:
        conn.commit()
    return inserted


# ---------------------------------------------------------------------------
# runtime_state
# ---------------------------------------------------------------------------
def get_state(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM runtime_state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO runtime_state(key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, str(value), now_iso()),
    )


def get_counts(conn: sqlite3.Connection) -> dict[str, int]:
    out: dict[str, int] = {}
    for table in ("conversations", "messages", "personas", "faq_rules", "escalations", "cost_ledger", "appointments"):
        out[table] = int(conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"])  # noqa: S608 - 고정 테이블명
    out["open_escalations"] = int(conn.execute("SELECT COUNT(*) AS c FROM escalations WHERE status = 'open'").fetchone()["c"])
    out["confirmed_appointments"] = int(conn.execute("SELECT COUNT(*) AS c FROM appointments WHERE status = 'confirmed'").fetchone()["c"])
    out["proposed_appointments"] = int(conn.execute("SELECT COUNT(*) AS c FROM appointments WHERE status = 'proposed'").fetchone()["c"])
    out["sample_messages"] = int(conn.execute("SELECT COUNT(*) AS c FROM messages WHERE is_sample = 1").fetchone()["c"])
    out["sample_conversations"] = int(conn.execute("SELECT COUNT(*) AS c FROM conversations WHERE meta_json LIKE '%\"is_sample\": true%' OR conversation_id LIKE '%sample%'").fetchone()["c"])
    return out


# ---------------------------------------------------------------------------
# conversations
# ---------------------------------------------------------------------------
def conversation_out(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["auto_reply_enabled"] = bool(out.get("auto_reply_enabled", 1))
    out["meta"] = _loads(out.pop("meta_json", "{}"))
    out["is_sample"] = bool(out["meta"].get("is_sample", False))
    return out


def create_conversation(
    conn: sqlite3.Connection,
    conversation_id: str,
    platform: str,
    *,
    user_id: str = "",
    user_name: str = "",
    thread_id: str = "",
    persona_id: str = "default",
    status: str = "open",
    is_sample: bool = False,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = now_iso()
    m = dict(meta or {})
    if is_sample:
        m["is_sample"] = True
    conn.execute(
        """INSERT INTO conversations(conversation_id, platform, user_id, user_name, thread_id, persona_id, status,
             auto_reply_enabled, consecutive_auto_replies, last_auto_reply_ts, last_message_ts, created_at, updated_at, meta_json)
           VALUES (?,?,?,?,?,?,?,1,0,'',?,?,?,?)""",
        (
            conversation_id,
            platform,
            user_id,
            user_name,
            thread_id or user_id,
            persona_id,
            status,
            now,
            now,
            now,
            _dumps(m),
        ),
    )
    return get_conversation(conn, conversation_id) or {"conversation_id": conversation_id, "platform": platform}


def get_conversation(conn: sqlite3.Connection, conversation_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM conversations WHERE conversation_id = ?", (str(conversation_id),)).fetchone()
    return conversation_out(dict(row)) if row else None


def update_conversation(conn: sqlite3.Connection, conversation_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = now_iso()
    if "meta" in fields:
        merged = get_conversation(conn, conversation_id)
        meta = dict((merged or {}).get("meta") or {})
        meta.update(fields.pop("meta") or {})
        fields["meta_json"] = _dumps(meta)
    cols = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE conversations SET {cols} WHERE conversation_id = ?", list(fields.values()) + [str(conversation_id)])


def list_conversations(
    conn: sqlite3.Connection,
    *,
    platform: str | None = None,
    status: str | None = None,
    limit: int = 50,
    include_sample: bool = True,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM conversations WHERE 1=1"
    params: list[Any] = []
    if platform and platform != "all":
        sql += " AND platform = ?"
        params.append(platform)
    if status and status != "all":
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY COALESCE(NULLIF(last_message_ts, ''), updated_at) DESC, conversation_id ASC"
    rows = [_rows(conn.execute(sql, params).fetchall())]
    out: list[dict[str, Any]] = []
    for row in rows[0]:
        conv = conversation_out(row)
        if not include_sample and conv.get("is_sample"):
            continue
        last = conn.execute(
            "SELECT direction, role, text, status, ts FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT 1",
            (conv["conversation_id"],),
        ).fetchone()
        counts = conn.execute(
            "SELECT SUM(CASE WHEN direction='in' THEN 1 ELSE 0 END) AS inbound, SUM(CASE WHEN direction='out' THEN 1 ELSE 0 END) AS outbound FROM messages WHERE conversation_id = ?",
            (conv["conversation_id"],),
        ).fetchone()
        conv["message_counts"] = {"inbound": int(counts["inbound"] or 0), "outbound": int(counts["outbound"] or 0)}
        conv["last_message"] = (
            {"direction": last["direction"], "role": last["role"], "text": last["text"], "status": last["status"], "ts": last["ts"]} if last else None
        )
        conv["open_escalations"] = int(
            conn.execute("SELECT COUNT(*) AS c FROM escalations WHERE conversation_id = ? AND status = 'open'", (conv["conversation_id"],)).fetchone()["c"]
        )
        conv["proposed_appointments"] = int(
            conn.execute("SELECT COUNT(*) AS c FROM appointments WHERE conversation_id = ? AND status = 'proposed'", (conv["conversation_id"],)).fetchone()["c"]
        )
        conv["confirmed_appointments"] = int(
            conn.execute("SELECT COUNT(*) AS c FROM appointments WHERE conversation_id = ? AND status = 'confirmed'", (conv["conversation_id"],)).fetchone()["c"]
        )
        out.append(conv)
        if len(out) >= max(1, int(limit)):
            break
    return out


def find_latest_conversation_by_user(conn: sqlite3.Connection, platform: str, user_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM conversations WHERE platform = ? AND user_id = ? ORDER BY updated_at DESC, conversation_id DESC LIMIT 1",
        (platform, user_id),
    ).fetchone()
    return conversation_out(dict(row)) if row else None


# ---------------------------------------------------------------------------
# messages
# ---------------------------------------------------------------------------
def message_out(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["is_sample"] = bool(out.get("is_sample", 0))
    out["meta"] = _loads(out.pop("meta_json", "{}"))
    return out


def insert_message(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    platform: str,
    direction: str,
    role: str,
    ts: str | None = None,
    user_id: str = "",
    text: str = "",
    external_id: str = "",
    reply_to: str = "",
    status: str = "received",
    matched_faq_id: str = "",
    escalation_id: str = "",
    delay_s: float | None = None,
    scheduled_delay_s: float | None = None,
    is_sample: bool = False,
    meta: dict[str, Any] | None = None,
) -> int:
    cur = conn.execute(
        """INSERT INTO messages(ts, conversation_id, platform, direction, role, user_id, text, external_id, reply_to,
             status, matched_faq_id, escalation_id, delay_s, scheduled_delay_s, is_sample, meta_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            ts or now_iso(),
            conversation_id,
            platform,
            direction,
            role,
            user_id or "",
            text or "",
            external_id or "",
            reply_to or "",
            status or "received",
            matched_faq_id or "",
            escalation_id or "",
            delay_s,
            scheduled_delay_s,
            1 if is_sample else 0,
            _dumps(meta or {}),
        ),
    )
    return int(cur.lastrowid)


def get_message(conn: sqlite3.Connection, message_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM messages WHERE id = ?", (int(message_id),)).fetchone()
    return message_out(dict(row)) if row else None


def list_messages(conn: sqlite3.Connection, conversation_id: str, limit: int = 200, oldest_first: bool = True) -> list[dict[str, Any]]:
    rows = _rows(
        conn.execute(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
            (str(conversation_id), max(1, int(limit))),
        ).fetchall()
    )
    rows = [message_out(r) for r in rows]
    rows.reverse()
    if not oldest_first:
        rows.reverse()
    return rows


def find_message_by_external_id(conn: sqlite3.Connection, platform: str, external_id: str) -> dict[str, Any] | None:
    if not external_id:
        return None
    row = conn.execute(
        "SELECT * FROM messages WHERE platform = ? AND external_id = ? LIMIT 1", (str(platform), str(external_id))
    ).fetchone()
    return message_out(dict(row)) if row else None


def update_message(conn: sqlite3.Connection, message_id: int, **fields: Any) -> None:
    if not fields:
        return
    if "meta" in fields:
        existing = get_message(conn, message_id)
        meta = dict((existing or {}).get("meta") or {})
        meta.update(fields.pop("meta") or {})
        fields["meta_json"] = _dumps(meta)
    cols = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE messages SET {cols} WHERE id = ?", list(fields.values()) + [int(message_id)])


def count_user_auto_replies_since(conn: sqlite3.Connection, platform: str, user_id: str, since_iso: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM messages WHERE platform = ? AND user_id = ? AND direction = 'out' AND role = 'assistant' "
        "AND status IN ('auto_replied', 'dry_run') AND ts >= ?",
        (platform, user_id, since_iso),
    ).fetchone()
    return int(row["c"] or 0)


def count_unanswered_messages(conn: sqlite3.Connection, conversation_id: str) -> int:
    """마지막 발신(assistant/operator) 메시지 이후 쌓인 수신 메시지 수."""
    row = conn.execute("SELECT MAX(id) AS mid FROM messages WHERE conversation_id = ? AND direction = 'out'", (conversation_id,)).fetchone()
    after_id = int(row["mid"] or 0) if row else 0
    row2 = conn.execute(
        "SELECT COUNT(*) AS c FROM messages WHERE conversation_id = ? AND direction = 'in' AND id > ?",
        (conversation_id, after_id),
    ).fetchone()
    return int(row2["c"] or 0)


def last_auto_reply_ts_for_user(conn: sqlite3.Connection, platform: str, user_id: str) -> str:
    row = conn.execute(
        "SELECT MAX(ts) AS ts FROM messages WHERE platform = ? AND user_id = ? AND direction = 'out' AND role = 'assistant' "
        "AND status IN ('auto_replied', 'dry_run')",
        (platform, user_id),
    ).fetchone()
    return str(row["ts"] or "") if row and row["ts"] else ""


# ---------------------------------------------------------------------------
# personas
# ---------------------------------------------------------------------------
def persona_out(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["banned_words"] = _loads(out.pop("banned_words_json", "[]"), [])
    if not isinstance(out["banned_words"], list):
        out["banned_words"] = []
    out["enabled"] = bool(out.get("enabled", 1))
    out["tone_preset"] = out.get("tone_preset") or "charming"
    out["pacing"] = out.get("pacing") or ""
    style_profile = _loads(out.pop("style_profile_json", "{}"), {})
    out["style_profile"] = style_profile if isinstance(style_profile, dict) else {}
    few_shot = _loads(out.pop("few_shot_json", "[]"), [])
    out["few_shot_examples"] = few_shot if isinstance(few_shot, list) else []
    return out


def get_persona(conn: sqlite3.Connection, persona_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM personas WHERE persona_id = ?", (str(persona_id),)).fetchone()
    return persona_out(dict(row)) if row else None


def list_personas(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [persona_out(r) for r in _rows(conn.execute("SELECT * FROM personas ORDER BY persona_id ASC").fetchall())]


def upsert_persona(conn: sqlite3.Connection, persona: dict[str, Any]) -> dict[str, Any]:
    now = now_iso()
    existing = conn.execute("SELECT created_at FROM personas WHERE persona_id = ?", (persona["persona_id"],)).fetchone()
    created = existing["created_at"] if existing else now
    style_profile = persona.get("style_profile") or {}
    if not isinstance(style_profile, dict):
        style_profile = {}
    few_shot = persona.get("few_shot_examples")
    if not isinstance(few_shot, list):
        few_shot = style_profile.get("few_shot_examples") or []
    conn.execute(
        """INSERT INTO personas(persona_id, name, tone_preset, tone, system_prompt, banned_words_json, fallback_reply, greeting,
             escalation_ack, style_profile_json, few_shot_json, delay_min_s, delay_max_s, typing_cps, pacing, enabled, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(persona_id) DO UPDATE SET
             name = excluded.name, tone_preset = excluded.tone_preset, tone = excluded.tone,
             system_prompt = excluded.system_prompt,
             banned_words_json = excluded.banned_words_json, fallback_reply = excluded.fallback_reply,
             greeting = excluded.greeting, escalation_ack = excluded.escalation_ack,
             style_profile_json = excluded.style_profile_json, few_shot_json = excluded.few_shot_json,
             delay_min_s = excluded.delay_min_s, delay_max_s = excluded.delay_max_s, typing_cps = excluded.typing_cps,
             pacing = excluded.pacing,
             enabled = excluded.enabled, updated_at = excluded.updated_at""",
        (
            persona["persona_id"],
            persona.get("name", ""),
            persona.get("tone_preset", "charming"),
            persona.get("tone", ""),
            persona.get("system_prompt", ""),
            _dumps(persona.get("banned_words", [])),
            persona.get("fallback_reply", ""),
            persona.get("greeting", ""),
            persona.get("escalation_ack", ""),
            _dumps(style_profile),
            _dumps(few_shot),
            persona.get("delay_min_s"),
            persona.get("delay_max_s"),
            persona.get("typing_cps"),
            str(persona.get("pacing") or ""),
            1 if persona.get("enabled", True) else 0,
            created,
            now,
        ),
    )
    return get_persona(conn, persona["persona_id"]) or persona


# ---------------------------------------------------------------------------
# faq_rules
# ---------------------------------------------------------------------------
def faq_out(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["keywords"] = _loads(out.pop("keywords_json", "[]"), [])
    if not isinstance(out["keywords"], list):
        out["keywords"] = []
    out["enabled"] = bool(out.get("enabled", 1))
    out["requires_human"] = bool(out.get("requires_human", 0))
    return out


def get_faq_rule(conn: sqlite3.Connection, faq_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM faq_rules WHERE faq_id = ?", (str(faq_id),)).fetchone()
    return faq_out(dict(row)) if row else None


def list_faq_rules_db(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = _rows(conn.execute("SELECT * FROM faq_rules ORDER BY priority DESC, faq_id ASC").fetchall())
    return [faq_out(r) for r in rows]


def upsert_faq_rule_db(conn: sqlite3.Connection, rule: dict[str, Any]) -> dict[str, Any]:
    now = now_iso()
    existing = conn.execute("SELECT created_at, hit_count FROM faq_rules WHERE faq_id = ?", (rule["faq_id"],)).fetchone()
    created = existing["created_at"] if existing else now
    hit_count = int(existing["hit_count"]) if existing else 0
    conn.execute(
        """INSERT INTO faq_rules(faq_id, name, platform, keywords_json, pattern, reply, priority, enabled, requires_human, hit_count, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(faq_id) DO UPDATE SET name = excluded.name, platform = excluded.platform,
             keywords_json = excluded.keywords_json, pattern = excluded.pattern, reply = excluded.reply,
             priority = excluded.priority, enabled = excluded.enabled, requires_human = excluded.requires_human,
             updated_at = excluded.updated_at""",
        (
            rule["faq_id"],
            rule.get("name", ""),
            rule.get("platform", "all"),
            _dumps(rule.get("keywords", [])),
            rule.get("pattern", ""),
            rule.get("reply", ""),
            int(rule.get("priority", 0)),
            1 if rule.get("enabled", True) else 0,
            1 if rule.get("requires_human", False) else 0,
            hit_count,
            created,
            now,
        ),
    )
    return get_faq_rule(conn, rule["faq_id"]) or rule


def increment_faq_hit(conn: sqlite3.Connection, faq_id: str) -> None:
    conn.execute("UPDATE faq_rules SET hit_count = hit_count + 1, updated_at = ? WHERE faq_id = ?", (now_iso(), str(faq_id)))


# ---------------------------------------------------------------------------
# escalations
# ---------------------------------------------------------------------------
def escalation_out(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["triggers"] = _loads(out.pop("triggers_json", "[]"), [])
    if not isinstance(out["triggers"], list):
        out["triggers"] = []
    out["is_sample"] = bool(out.get("is_sample", 0))
    return out


def insert_escalation(conn: sqlite3.Connection, esc: dict[str, Any]) -> dict[str, Any]:
    now = now_iso()
    conn.execute(
        """INSERT INTO escalations(escalation_id, conversation_id, platform, user_id, message_id, triggers_json, reason,
             original_text, status, priority, ack_message_id, created_at, updated_at, is_sample)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            esc["escalation_id"],
            esc.get("conversation_id", ""),
            esc.get("platform", ""),
            esc.get("user_id", ""),
            esc.get("message_id"),
            _dumps(esc.get("triggers", [])),
            esc.get("reason", ""),
            esc.get("original_text", ""),
            esc.get("status", "open"),
            int(esc.get("priority", 0)),
            esc.get("ack_message_id"),
            esc.get("created_at", now),
            esc.get("updated_at", now),
            1 if esc.get("is_sample") else 0,
        ),
    )
    return get_escalation(conn, esc["escalation_id"]) or esc


def get_escalation(conn: sqlite3.Connection, escalation_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM escalations WHERE escalation_id = ?", (str(escalation_id),)).fetchone()
    return escalation_out(dict(row)) if row else None


def list_escalations_db(
    conn: sqlite3.Connection,
    *,
    status: str | None = "open",
    platform: str | None = None,
    conversation_id: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM escalations WHERE 1=1"
    params: list[Any] = []
    if status and status != "all":
        sql += " AND status = ?"
        params.append(status)
    if platform and platform != "all":
        sql += " AND platform = ?"
        params.append(platform)
    if conversation_id:
        sql += " AND conversation_id = ?"
        params.append(conversation_id)
    sql += " ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END, created_at DESC, rowid DESC LIMIT ?"
    params.append(max(1, int(limit)))
    return [escalation_out(r) for r in _rows(conn.execute(sql, params).fetchall())]


def find_open_escalation(conn: sqlite3.Connection, conversation_id: str, trigger: str) -> dict[str, Any] | None:
    rows = list_escalations_db(conn, status="open", conversation_id=conversation_id, limit=200)
    for esc in rows:
        if trigger in (esc.get("triggers") or []):
            return esc
    return None


def update_escalation(conn: sqlite3.Connection, escalation_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = now_iso()
    cols = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE escalations SET {cols} WHERE escalation_id = ?", list(fields.values()) + [str(escalation_id)])


# ---------------------------------------------------------------------------
# cost_ledger
# ---------------------------------------------------------------------------
def cost_out(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["is_estimate"] = bool(out.get("is_estimate", 1))
    out["meta"] = _loads(out.pop("meta_json", "{}"))
    return out


def insert_cost(
    conn: sqlite3.Connection,
    platform: str,
    operation: str,
    *,
    units: float = 1,
    unit_cost_usd: float = 0.0,
    amount_usd: float | None = None,
    conversation_id: str = "",
    message_id: int | None = None,
    status: str = "recorded",
    is_estimate: bool = True,
    meta: dict[str, Any] | None = None,
    day: str | None = None,
    ts: str | None = None,
) -> int:
    amount = float(amount_usd) if amount_usd is not None else round(float(units) * float(unit_cost_usd), 6)
    cur = conn.execute(
        """INSERT INTO cost_ledger(ts, day, platform, operation, units, unit_cost_usd, amount_usd, conversation_id, message_id, status, is_estimate, meta_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            ts or now_iso(),
            day or today_str(),
            platform,
            operation,
            float(units),
            float(unit_cost_usd),
            amount,
            conversation_id or "",
            message_id,
            status,
            (1 if is_estimate else 0),
            _dumps(meta or {}),
        ),
    )
    return int(cur.lastrowid)


def cost_spent_on_day(conn: sqlite3.Connection, platform: str, day: str | None = None) -> float:
    row = conn.execute(
        "SELECT COALESCE(SUM(amount_usd), 0) AS s FROM cost_ledger WHERE platform = ? AND day = ? AND status != 'void'",
        (platform, day or today_str()),
    ).fetchone()
    return round(float(row["s"] or 0.0), 6)


def list_cost_entries(conn: sqlite3.Connection, *, since_day: str | None = None, platform: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
    sql = "SELECT * FROM cost_ledger WHERE 1=1"
    params: list[Any] = []
    if since_day:
        sql += " AND day >= ?"
        params.append(since_day)
    if platform and platform != "all":
        sql += " AND platform = ?"
        params.append(platform)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, int(limit)))
    return [cost_out(r) for r in _rows(conn.execute(sql, params).fetchall())]


# ---------------------------------------------------------------------------
# appointments
# ---------------------------------------------------------------------------
def appointment_out(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["is_sample"] = bool(out.get("is_sample", 0))
    out["meta"] = _loads(out.pop("meta_json", "{}"))
    return out


def insert_appointment(conn: sqlite3.Connection, appt: dict[str, Any]) -> dict[str, Any]:
    now = now_iso()
    conn.execute(
        """INSERT INTO appointments(appointment_id, conversation_id, platform, user_id, user_name, title, memo, location,
             start_ts, end_ts, timezone, status, source, calendar_event_id, calendar_provider, calendar_link, ics_path,
             report_path, created_at, updated_at, confirmed_at, is_sample, meta_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            appt["appointment_id"],
            appt.get("conversation_id", ""),
            appt.get("platform", ""),
            appt.get("user_id", ""),
            appt.get("user_name", ""),
            appt.get("title", ""),
            appt.get("memo", ""),
            appt.get("location", ""),
            appt.get("start_ts", ""),
            appt.get("end_ts", ""),
            appt.get("timezone", "Asia/Seoul"),
            appt.get("status", "proposed"),
            appt.get("source", "goal"),
            appt.get("calendar_event_id", ""),
            appt.get("calendar_provider", ""),
            appt.get("calendar_link", ""),
            appt.get("ics_path", ""),
            appt.get("report_path", ""),
            appt.get("created_at", now),
            appt.get("updated_at", now),
            appt.get("confirmed_at", ""),
            1 if appt.get("is_sample") else 0,
            _dumps(appt.get("meta", {})),
        ),
    )
    return get_appointment(conn, appt["appointment_id"]) or appt


def get_appointment(conn: sqlite3.Connection, appointment_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM appointments WHERE appointment_id = ?", (str(appointment_id),)).fetchone()
    return appointment_out(dict(row)) if row else None


def update_appointment(conn: sqlite3.Connection, appointment_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = now_iso()
    if "meta" in fields:
        existing = get_appointment(conn, appointment_id)
        meta = dict((existing or {}).get("meta") or {})
        meta.update(fields.pop("meta") or {})
        fields["meta_json"] = _dumps(meta)
    cols = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE appointments SET {cols} WHERE appointment_id = ?", list(fields.values()) + [str(appointment_id)])


def list_appointments_db(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    conversation_id: str | None = None,
    platform: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM appointments WHERE 1=1"
    params: list[Any] = []
    if status and status != "all":
        sql += " AND status = ?"
        params.append(status)
    if conversation_id:
        sql += " AND conversation_id = ?"
        params.append(conversation_id)
    if platform and platform != "all":
        sql += " AND platform = ?"
        params.append(platform)
    sql += " ORDER BY start_ts ASC, created_at ASC LIMIT ?"
    params.append(max(1, int(limit)))
    return [appointment_out(r) for r in _rows(conn.execute(sql, params).fetchall())]


def get_proposed_appointment(conn: sqlite3.Connection, conversation_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM appointments WHERE conversation_id = ? AND status = 'proposed' ORDER BY updated_at DESC, created_at DESC LIMIT 1",
        (str(conversation_id),),
    ).fetchone()
    return appointment_out(dict(row)) if row else None


def get_latest_appointment(conn: sqlite3.Connection, conversation_id: str, status: str | None = None) -> dict[str, Any] | None:
    sql = "SELECT * FROM appointments WHERE conversation_id = ?"
    params: list[Any] = [str(conversation_id)]
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY updated_at DESC, created_at DESC LIMIT 1"
    row = conn.execute(sql, params).fetchone()
    return appointment_out(dict(row)) if row else None


# ---------------------------------------------------------------------------
# 상대 정보 메모 (contact_memory)
# ---------------------------------------------------------------------------
def upsert_contact_memory(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    platform: str,
    user_id: str,
    items: list[dict[str, Any]],
    source_text: str = "",
) -> list[dict[str, Any]]:
    """추출한 상대 메모를 저장(이미 있으면 mentions +1 · updated_at 갱신). 저장·갱신된 행 목록을 돌려준다."""
    now = now_iso()
    out: list[dict[str, Any]] = []
    for item in items or []:
        category = str(item.get("category") or "note")
        value = str(item.get("value") or "").strip()
        if not value:
            continue
        existed = conn.execute(
            "SELECT memory_id FROM contact_memory WHERE conversation_id = ? AND category = ? AND value = ?",
            (str(conversation_id), category, value),
        ).fetchone() is not None
        conn.execute(
            """INSERT INTO contact_memory(conversation_id, platform, user_id, category, value, source_text, mentions, created_at, updated_at)
               VALUES (?,?,?,?,?,?,1,?,?)
               ON CONFLICT(conversation_id, category, value) DO UPDATE SET
                 mentions = contact_memory.mentions + 1,
                 source_text = excluded.source_text,
                 updated_at = excluded.updated_at""",
            (str(conversation_id), str(platform), str(user_id), category, value, str(source_text or "")[:200], now, now),
        )
        row = conn.execute(
            "SELECT * FROM contact_memory WHERE conversation_id = ? AND category = ? AND value = ?",
            (str(conversation_id), category, value),
        ).fetchone()
        if row:
            d = dict(row)
            d["created"] = not existed
            out.append(d)
    conn.commit()
    return out


def list_contact_memory_db(
    conn: sqlite3.Connection,
    *,
    conversation_id: str | None = None,
    category: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM contact_memory WHERE 1=1"
    params: list[Any] = []
    if conversation_id:
        sql += " AND conversation_id = ?"
        params.append(str(conversation_id))
    if category:
        sql += " AND category = ?"
        params.append(str(category))
    sql += " ORDER BY CASE category WHEN 'job' THEN 1 WHEN 'preferred_time' THEN 2 WHEN 'location' THEN 3 WHEN 'interest' THEN 4 WHEN 'taste' THEN 5 WHEN 'pet' THEN 6 WHEN 'budget' THEN 7 WHEN 'concern' THEN 8 ELSE 9 END, mentions DESC, memory_id ASC LIMIT ?"
    params.append(max(1, min(500, int(limit or 200))))
    return _rows(conn.execute(sql, params).fetchall())


def get_contact_memory(conn: sqlite3.Connection, memory_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM contact_memory WHERE memory_id = ?", (int(memory_id),)).fetchone()
    return dict(row) if row else None


def delete_contact_memory_db(conn: sqlite3.Connection, memory_id: int) -> bool:
    cur = conn.execute("DELETE FROM contact_memory WHERE memory_id = ?", (int(memory_id),))
    conn.commit()
    return cur.rowcount > 0


def count_contact_memory(conn: sqlite3.Connection, conversation_id: str) -> int:
    row = conn.execute("SELECT COUNT(*) AS c FROM contact_memory WHERE conversation_id = ?", (str(conversation_id),)).fetchone()
    return int(row["c"]) if row else 0
