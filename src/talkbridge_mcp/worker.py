"""주기 워커 — X 멘션/DM 폴링 → 자동응답 평가·집행 + 비용/에스컬레이션 요약.

실행:
  python -m talkbridge_mcp.worker              # TALKBRIDGE_WATCH_INTERVAL_SEC(기본 300초) 주기 루프
  python -m talkbridge_mcp.worker --once       # 1회만 실행하고 JSON 요약 출력 후 종료
  python -m talkbridge_mcp.worker --once --sample   # 실 X API 없이 내장 샘플 이벤트로 1회 실행

- X 자격증명 + TALKBRIDGE_ENABLE_LIVE=1 + 예산 잔액이 있을 때만 실 X API (멘션/DM 폴링)를 호출한다.
  아니면 내장 샘플 이벤트(is_sample: true)로 파이프라인을 검증한다.
- 각 이벤트는 process_incoming_event 와 동일한 파이프라인(가드·랜덤 지연·드라이런/실발송·약속·에스컬레이션)을 탄다.
- LINE 은 웹훅(/webhooks/line) 기반이라 워커가 폴링하지 않는다.
- 킬 스위치가 켜져 있으면 폴링·처리를 모두 건너뛴다.
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
from typing import Any, Optional

from . import config, db, engine, guard as guard_mod
from .adapters import x as x_adapter
from .util import now_iso, today_str

logger = logging.getLogger("talkbridge_mcp.worker")


def load_sample_x_events() -> list[dict[str, Any]]:
    """data/sample_events.json 의 X 샘플 이벤트(멘션 + DM) → 정규화 이벤트 목록(is_sample=True)."""
    path = config.SAMPLE_EVENTS_PATH
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return x_adapter.parse_webhook(payload.get("x") or {}, is_sample=True)


def _x_poll_blockers(settings: Any, spent_today: float) -> list[str]:
    reasons: list[str] = []
    if settings.offline:
        reasons.append("TALKBRIDGE_OFFLINE=1")
    if not settings.enable_live:
        reasons.append("TALKBRIDGE_ENABLE_LIVE=0 (드라이런 — 실 X API 호출 안 함)")
    if not settings.x_configured():
        reasons.append("X API 자격증명 미설정 (TALKBRIDGE_X_BEARER_TOKEN 또는 OAuth 1.0a 4종)")
    if settings.x_daily_budget_usd <= 0:
        reasons.append("X API 일일 비용 상한이 0 입니다 (TALKBRIDGE_X_DAILY_BUDGET_USD)")
    elif spent_today >= settings.x_daily_budget_usd:
        reasons.append(f"X API 일일 비용 상한 소진 (${spent_today:.4f}/${settings.x_daily_budget_usd:.2f})")
    return reasons


def collect_x_events(settings: Any, *, use_sample: Optional[bool] = None, max_results: int = 20) -> dict[str, Any]:
    """X 이벤트 수집 — 실 폴링(멘션+DM) 또는 내장 샘플 이벤트."""
    with db.session(settings.db_path, settings) as conn:
        spent_today = db.cost_spent_on_day(conn, "x")
        last_mention_id = db.get_state(conn, "x_last_mention_id") or None
        last_dm_id = db.get_state(conn, "x_last_dm_id") or None
    blockers = _x_poll_blockers(settings, spent_today)
    want_live = use_sample is not True and (use_sample is False or not blockers)

    if not want_live:
        events = load_sample_x_events()
        return {
            "source": "sample_events",
            "is_sample": True,
            "count": len(events),
            "events": events,
            "reasons": blockers or ["--sample 로 샘플 이벤트 강제"],
            "cost_usd": 0.0,
        }

    mentions = x_adapter.fetch_mentions(settings, since_id=last_mention_id, max_results=max_results, timeout=settings.http_timeout)
    dms = x_adapter.fetch_dms(settings, since_id=last_dm_id, max_results=max_results, timeout=settings.http_timeout)
    m_events = mentions.get("events") or []
    d_events = dms.get("events") or []
    events = m_events + d_events
    cost = round(len(m_events) * x_adapter.UNIT_COSTS_USD["mention_read"] + len(d_events) * x_adapter.UNIT_COSTS_USD["dm_receive"], 6)
    with db.session(settings.db_path, settings) as conn:
        engine._register_x_cost(conn, settings, "mention_read", units=len(m_events), meta={"source": "worker_poll"})
        engine._register_x_cost(conn, settings, "dm_receive", units=len(d_events), meta={"source": "worker_poll"})
        newest_m = str((mentions.get("meta") or {}).get("newest_id") or "")
        newest_d = str((dms.get("meta") or {}).get("newest_id") or "")
        if newest_m:
            db.set_state(conn, "x_last_mention_id", newest_m)
        if newest_d:
            db.set_state(conn, "x_last_dm_id", newest_d)
    return {
        "source": "live_poll",
        "is_sample": False,
        "count": len(events),
        "events": events,
        "reasons": [],
        "cost_usd": cost,
        "mentions_fetched": len(m_events),
        "dms_fetched": len(d_events),
    }


def _save_last_run(settings: Any, result: dict[str, Any]) -> None:
    compact = {
        "time": result.get("time"),
        "ok": result.get("ok"),
        "mode": result.get("mode"),
        "is_sample": result.get("is_sample"),
        "blocked": result.get("blocked"),
        "summary": result.get("summary"),
    }
    try:
        with db.session(settings.db_path, settings) as conn:
            db.set_state(conn, "last_worker_run", json.dumps(compact, ensure_ascii=False, default=str))
    except Exception:  # noqa: BLE001
        pass


def run_once(
    settings: Any = None,
    *,
    use_sample: Optional[bool] = None,
    delay_override: Optional[float] = None,
    max_results: int = 20,
) -> dict[str, Any]:
    """워커 1회 실행: X 이벤트 수집 → 자동응답 파이프라인 → 비용/에스컬레이션/약속 요약."""
    settings = settings or config.get_settings()
    result: dict[str, Any] = {
        "ok": True,
        "time": now_iso(),
        "server": config.APP_NAME,
        "mode": "live" if settings.enable_live else "dry_run",
        "is_sample": False,
        "steps": {},
    }
    with db.session(settings.db_path, settings) as conn:
        kill = guard_mod.kill_switch_reasons(conn, settings)
        mode_info = engine.auto_reply_mode_info(conn, settings)
    result["auto_reply_mode"] = mode_info["mode"]
    result["kill_switch"] = {"active": bool(kill), "reasons": kill}
    if kill:
        result["blocked"] = "kill_switch"
        result["steps"]["poll"] = {"skipped": True, "reason": "kill_switch", "reasons": kill}
        result["summary"] = {"processed": 0, "actions": {}, "replies": 0, "escalations": 0, "delays": []}
        _save_last_run(settings, result)
        return result

    # 1) X 이벤트 수집
    try:
        poll = collect_x_events(settings, use_sample=use_sample, max_results=max_results)
        events = poll.get("events") or []
        result["is_sample"] = bool(poll.get("is_sample"))
        result["steps"]["poll"] = {k: v for k, v in poll.items() if k != "events"}
    except Exception as exc:  # noqa: BLE001
        result["ok"] = False
        result["steps"]["poll"] = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        events = []

    # 2) 자동응답 파이프라인
    results: list[dict[str, Any]] = []
    for ev in events:
        try:
            with db.session(settings.db_path, settings) as conn:
                r = engine.process_incoming_event(conn, settings, ev, delay_override=delay_override, source="worker")
                results.append(r)
        except Exception as exc:  # noqa: BLE001
            results.append({"ok": False, "event_id": ev.get("event_id"), "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
    ok_results = [r for r in results if r.get("ok")]
    summary = engine.summarize_results(ok_results)
    if any(not r.get("ok", True) for r in results):
        result["ok"] = False
    result["steps"]["process"] = {"total": len(results), "failed": len(results) - len(ok_results), **summary}

    # 3) 비용 · 에스컬레이션 · 약속 요약
    try:
        with db.session(settings.db_path, settings) as conn:
            cost = engine.get_cost_report(conn, settings, days=1)
            open_escs = db.list_escalations_db(conn, status="open", limit=50)
            counts = db.get_counts(conn)
            pending = db.list_appointments_db(conn, status="proposed", limit=50)
        result["steps"]["cost"] = {
            "day": today_str(),
            "today_usd": cost["today"]["total_usd"],
            "x_budget": cost["x_budget"],
            "by_operation": cost["by_operation"],
            "poll_cost_usd": float(result["steps"].get("poll", {}).get("cost_usd") or 0.0),
        }
        result["steps"]["escalations"] = {
            "open": len(open_escs),
            "open_ids": [e["escalation_id"] for e in open_escs],
            "triggers": {e["escalation_id"]: e.get("triggers") for e in open_escs},
        }
        result["steps"]["appointments"] = {
            "proposed": len(pending),
            "confirmed_total": int(counts.get("confirmed_appointments", 0)),
            "proposed_ids": [a["appointment_id"] for a in pending],
        }
    except Exception as exc:  # noqa: BLE001
        result["ok"] = False
        result["steps"]["summary_error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        open_escs = []
        cost = {"x_budget": {"spent_today_usd": 0.0, "daily_budget_usd": settings.x_daily_budget_usd}}

    result["summary"] = {
        **summary,
        "open_escalations": len(open_escs),
        "x_spent_today_usd": (cost.get("x_budget") or {}).get("spent_today_usd", 0.0),
        "is_sample": result["is_sample"],
    }
    _save_last_run(settings, result)
    return result


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog="talkbridge-worker", description="talkbridge-mcp 주기 워커(X 멘션/DM 폴링 → 자동응답 + 비용/에스컬레이션 요약)")
    parser.add_argument("--once", action="store_true", help="1회 실행 후 JSON 출력하고 종료")
    parser.add_argument("--interval", type=int, default=None, help="주기(초). 기본 TALKBRIDGE_WATCH_INTERVAL_SEC(300)")
    parser.add_argument("--sample", action="store_true", help="실 X API 없이 내장 샘플 이벤트로 실행")
    parser.add_argument("--delay-override", type=float, default=None, help="응답 지연 고정(초) — 테스트/데모용")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = config.get_settings()
    interval = max(30, int(args.interval or settings.watch_interval_sec or 300))

    if args.once:
        print(json.dumps(run_once(settings, use_sample=True if args.sample else None, delay_override=args.delay_override), ensure_ascii=False, indent=2, default=str))
        return

    stop = threading.Event()

    def _handle(signum: int, _frame: Any) -> None:  # noqa: ANN401
        logger.info("신호 %s 수신 — 워커 종료 준비", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)
    logger.info("talkbridge-mcp 워커 시작 — 주기 %ss, live_ready=%s, auto_reply=%s", interval, settings.live_ready(), args.sample or "auto")
    while not stop.is_set():
        try:
            res = run_once(settings, use_sample=True if args.sample else None, delay_override=args.delay_override)
            logger.info("워커 실행 완료: %s", json.dumps(res.get("summary", {}), ensure_ascii=False, default=str)[:400])
        except Exception as exc:  # noqa: BLE001
            logger.exception("워커 실행 실패: %s", exc)
        stop.wait(interval)
    logger.info("talkbridge-mcp 워커 종료")


if __name__ == "__main__":
    main()
