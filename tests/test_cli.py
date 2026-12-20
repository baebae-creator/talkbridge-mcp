"""CLI(--check, --list-tools) · MCP stdio 프로토콜 실연결 · 워커 CLI(--once) 테스트."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _env(tmp_path, extra: dict | None = None) -> dict[str, str]:
    env = dict(os.environ)
    for k in list(env):
        if k.startswith(("TALKBRIDGE_", "GOOGLE_CALENDAR_")):
            env.pop(k, None)
    env.update(
        {
            "TALKBRIDGE_ENV_FILE": str(tmp_path / ".env.test-isolated"),
            "TALKBRIDGE_DB_PATH": str(tmp_path / "data" / "talkbridge.db"),
            "TALKBRIDGE_ICS_DIR": str(tmp_path / "data" / "calendar"),
            "TALKBRIDGE_REPORTS_DIR": str(tmp_path / "reports"),
            "TALKBRIDGE_TEST_NO_SLEEP": "1",
            "TALKBRIDGE_COOLDOWN_SEC": "0",
            "PYTHONPATH": str(REPO_ROOT / "src") + os.pathsep + env.get("PYTHONPATH", ""),
        }
    )
    env.update(extra or {})
    return env


def test_cli_check_and_list_tools(tmp_path):
    env = _env(tmp_path, {"TALKBRIDGE_AUTH_TOKEN": "super-secret-token-xyz"})
    res = subprocess.run([sys.executable, "-m", "talkbridge_mcp.server", "--check"], cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=90)
    assert res.returncode == 0, res.stderr[-1000:]
    data = json.loads(res.stdout)
    assert data["ok"] is True
    assert data["server"] == "talkbridge-mcp" and data["version"] == "0.2.0"
    assert data["tool_count"] == 26 and data["required_count"] == 14 and data["extra_count"] == 12
    assert data["missing_required_tools"] == []
    assert set(data["extra_tools"]) == {"get_talkbridge_status", "get_channel_status", "list_concept_presets", "list_contact_memory", "delete_contact_memory", "set_appointment_goal", "finalize_appointment", "list_appointments", "export_calendar_ics", "summarize_conversation_report", "learn_style_profile", "clone_my_style"}
    assert data["sample"]["ok"] is True and all(data["sample"]["checks"].values())
    assert data["sample"]["sample_line_events"] == 6 and data["sample"]["sample_x_events"] == 4
    assert data["sample"]["sample_conversations"] == 3 and data["sample"]["sample_messages"] == 6
    assert data["sample"]["faq_rules"] == 6 and data["sample"]["personas"] == 1
    assert data["sample"]["db_counts"]["open_escalations"] == 1
    assert data["delay_defaults"]["x_delay_min_s"] == 5.0 and data["delay_defaults"]["x_delay_max_s"] == 25.0
    assert data["delay_defaults"]["line_delay_min_s"] == 1.5 and data["delay_defaults"]["line_delay_max_s"] == 8.0
    assert data["delay_defaults"]["typing_cps"] == 12.0 and data["delay_defaults"]["line_reply_token_safe_max_s"] == 20.0
    assert data["delay_defaults"]["test_no_sleep"] is True
    assert data["reply_speed"]["line"]["min_s"] == 1.5 and data["reply_speed"]["x"]["max_s"] == 25.0
    assert data["auto_reply_mode"] == "auto"
    assert data["live_gate"]["enable_live"] is False and data["live_gate"]["line_live"] is False
    assert data["x_budget"]["daily_budget_usd"] == 50.0 and data["x_budget"]["spent_today_usd"] == 0.0
    assert data["settings"]["guard"]["max_consecutive_auto_replies"] == 0 and data["settings"]["guard"]["cooldown_sec"] == 0
    assert "super-secret-token-xyz" not in res.stdout  # 토큰 비노출
    assert "auth_token" not in res.stdout

    res2 = subprocess.run([sys.executable, "-m", "talkbridge_mcp.server", "--list-tools"], cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=60)
    assert res2.returncode == 0
    tools = json.loads(res2.stdout)["tools"]
    assert len(tools) == 26
    for t in (
        "get_status", "list_conversations", "get_conversation_history", "send_reply", "configure_persona", "upsert_faq_rule",
        "list_faq_rules", "simulate_reply", "process_incoming_event", "list_escalations", "resolve_escalation",
        "set_auto_reply_mode", "set_kill_switch", "get_cost_report", "get_talkbridge_status", "set_appointment_goal",
        "finalize_appointment", "list_appointments", "export_calendar_ics", "summarize_conversation_report",
        "learn_style_profile", "clone_my_style", "get_channel_status", "list_concept_presets", "list_contact_memory", "delete_contact_memory",
    ):
        assert t in tools

    res3 = subprocess.run([sys.executable, "-m", "talkbridge_mcp.server", "--check", "--transport", "bogus"], cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=60)
    assert res3.returncode != 0


def test_mcp_stdio_protocol_end_to_end(tmp_path):
    """MCP stdio(newline-delimited JSON-RPC) 실연결 — initialize → tools/list → 전 도구 tools/call."""
    env = _env(tmp_path)
    proc = subprocess.Popen(
        [sys.executable, "-m", "talkbridge_mcp.server"],
        cwd=str(tmp_path),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    def send(msg: dict) -> None:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def recv() -> dict:
        assert proc.stdout is not None
        line = proc.stdout.readline()
        assert line.strip(), "no response line: " + (proc.stderr.read()[:500] if proc.poll() is not None else "")
        return json.loads(line)

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "talkbridge-stdio-test", "version": "0.1"}}})
        init = recv()
        assert init["id"] == 1
        assert init["result"]["serverInfo"]["name"] == "talkbridge"
        assert init["result"]["serverInfo"]["version"] == "0.2.0"
        assert "tools" in init["result"]["capabilities"]
        assert "TalkBridge" in init["result"]["instructions"] and "charming" in init["result"]["instructions"]
        assert "set_appointment_goal" in init["result"]["instructions"] and "summarize_conversation_report" in init["result"]["instructions"]

        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools_resp = recv()
        tools = tools_resp["result"]["tools"]
        assert len(tools) == 26
        names = {t["name"] for t in tools}
        assert {"simulate_reply", "process_incoming_event", "set_appointment_goal", "finalize_appointment", "summarize_conversation_report", "learn_style_profile", "clone_my_style"} <= names

        def schema(tool_name: str) -> dict:
            return next(t for t in tools if t["name"] == tool_name)["inputSchema"]["properties"]

        assert {"tone_preset", "delay_min_s", "delay_max_s", "typing_cps", "banned_words", "clear_style_profile"} <= set(schema("configure_persona"))
        assert {"samples", "persona_id", "tone_preset"} <= set(schema("learn_style_profile"))
        assert {"samples", "persona_id", "tone_preset"} <= set(schema("clone_my_style"))
        assert {"event_json", "delay_override"} <= set(schema("process_incoming_event"))
        assert {"platform", "text", "conversation_id", "delay_override"} <= set(schema("simulate_reply"))
        assert {"conversation_id", "platform", "user_id", "title", "date", "time_start", "location"} <= set(schema("set_appointment_goal"))
        assert {"appointment_id", "conversation_id", "date", "start_time", "send_confirmation"} <= set(schema("finalize_appointment"))
        assert "conversation_id" in schema("summarize_conversation_report")

        call_id = 100

        def call(name: str, arguments: dict | None = None) -> dict:
            nonlocal call_id
            call_id += 1
            send({"jsonrpc": "2.0", "id": call_id, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}})
            resp = recv()
            assert resp["id"] == call_id
            assert resp["result"].get("isError") is not True, resp
            return json.loads(resp["result"]["content"][0]["text"])

        st = call("get_status")
        assert st["ok"] is True and st["live_gate"]["dry_run"] is True
        assert st["reply_speed"]["line"]["min_s"] == 1.5 and st["counts"]["conversations"] == 3

        convs = call("list_conversations")
        assert convs["ok"] is True and convs["count"] == 3

        hist = call("get_conversation_history", {"conversation_id": "line:Uline_sample_001"})
        assert hist["ok"] is True and hist["message_count"] == 2 and hist["is_sample"] is True

        faqs = call("list_faq_rules")
        assert faqs["ok"] is True and faqs["count"] == 6

        # simulate_reply — charming 톤 + 랜덤 지연
        sim = call("simulate_reply", {"platform": "line", "text": "운영시간이 언제인가요?"})
        assert sim["ok"] is True and sim["decision"] == "auto_reply" and sim["reply_source"] == "faq"
        assert sim["tone_preset"] == "charming" and 1.5 <= sim["delay_s"] <= 8.0
        assert sim["scheduled_delay_s"] == sim["delay_s"] and sim["reply_speed"]["min_s"] == 1.5
        assert "😊" in sim["reply_text"] or "✨" in sim["reply_text"] or "🙂" in sim["reply_text"] or sim["reply_text"].startswith("오,")

        sim_esc = call("simulate_reply", {"platform": "line", "text": "환불해주세요"})
        assert sim_esc["decision"] == "escalate" and sim_esc["reply_source"] == "escalation_ack"

        sim_x = call("simulate_reply", {"platform": "x", "text": "가격이 얼마예요?"})
        assert 5.0 <= sim_x["delay_s"] <= 25.0 and sim_x["faq_id"] == "faq-price"

        # configure_persona — 톤 프리셋 + 속도 프로파일
        fr = call("configure_persona", {"tone_preset": "friendly"})
        assert fr["ok"] is True and fr["persona"]["tone_preset"] == "friendly"
        assert fr["reply_speed"]["line"]["min_s"] == 1.5 and 1.5 <= fr["sample_delay_s"]["line"] <= 8.0

        sp = call("configure_persona", {"tone_preset": "charming", "delay_min_s": 2.0, "delay_max_s": 5.0, "typing_cps": 20.0})
        assert sp["ok"] is True and sp["reply_speed"]["line"]["min_s"] == 2.0 and sp["reply_speed"]["line"]["max_s"] == 5.0
        assert sp["reply_speed"]["line"]["typing_cps"] == 20.0 and 2.0 <= sp["sample_delay_s"]["line"] <= 5.0
        assert sp["reply_speed"]["x"]["min_s"] == 2.0 and sp["reply_speed"]["x"]["max_s"] == 5.0  # default 페르소나 → 두 채널
        rst = call("configure_persona", {"reset_speed_profile": True})
        assert rst["reply_speed"]["line"]["min_s"] == 1.5 and rst["reply_speed"]["line"]["max_s"] == 8.0

        # FAQ 규칙 upsert
        up = call("upsert_faq_rule", {"rule_json": {"name": "주차 안내", "keywords": ["주차"], "reply": "주차는 2시간 무료입니다."}})
        assert up["ok"] is True and up["created"] is True and up["rule"]["faq_id"].startswith("faq-")
        bad = call("upsert_faq_rule", {"rule_json": {"name": "x"}})
        assert bad["ok"] is False and bad["error"] == "InvalidFaqRule"
        assert call("list_faq_rules")["count"] == 7

        # process_incoming_event — FAQ 자동응답 드라이런
        res1 = call("process_incoming_event", {"event_json": {"platform": "line", "event_id": "stdio-evt-1", "event_type": "message", "user_id": "Ustdio_001", "text": "운영시간이 언제인가요?", "reply_token": "rt-stdio-1"}})
        r1 = res1["results"][0]
        assert res1["count"] == 1 and r1["action"] == "dry_run" and r1["reply"]["faq_id"] == "faq-hours"
        assert 1.5 <= r1["scheduled_delay_s"] <= 8.0 and r1["delay"]["min_s"] == 1.5
        assert r1["reply"]["status"] == "dry_run" and r1["send"]["gate"]["live"] is False

        # 에스컬레이션(환불)
        res2 = call("process_incoming_event", {"event_json": {"platform": "line", "event_id": "stdio-evt-2", "event_type": "message", "user_id": "Ustdio_002", "text": "결제 오류가 있어요 환불해주세요", "reply_token": "rt-stdio-2"}})
        r2 = res2["results"][0]
        assert r2["action"] == "escalated" and "refund" in r2["escalation"]["triggers"]
        assert r2["reply"]["source"] == "escalation_ack"
        esc_id = r2["escalation"]["escalation_id"]

        escs = call("list_escalations")
        assert escs["ok"] is True and escs["count"] >= 2
        assert any(e["escalation_id"] == esc_id for e in escs["escalations"])

        resolved = call("resolve_escalation", {"escalation_id": esc_id, "resolution_note": "처리 완료"})
        assert resolved["ok"] is True and resolved["escalation"]["status"] == "resolved"

        # 운영자 답장 (드라이런) — 지연 정보 반영
        sent = call("send_reply", {"conversation_id": "line:Ustdio_001", "text": "담당자입니다! 이어서 안내드릴게요 😊"})
        assert sent["ok"] is True and sent["action"] == "dry_run" and sent["role"] == "operator"
        assert 1.5 <= sent["delay_s"] <= 8.0 and sent["reply_speed"]["platform"] == "line"

        # 모드 제어
        off = call("set_auto_reply_mode", {"mode": "off", "reason": "stdio 테스트"})
        assert off["ok"] is True and off["mode"] == "off"
        res3 = call("process_incoming_event", {"event_json": {"platform": "line", "event_id": "stdio-evt-3", "event_type": "message", "user_id": "Ustdio_003", "text": "운영시간이 언제인가요?"}})
        assert res3["results"][0]["action"] == "skipped" and res3["results"][0]["reason"] == "auto_reply_mode_off"
        assert call("set_auto_reply_mode", {"mode": "auto"})["ok"] is True

        # 킬 스위치
        ks = call("set_kill_switch", {"enabled": True, "reason": "stdio 비상"})
        assert ks["ok"] is True and ks["kill_switch"]["active"] is True
        res4 = call("process_incoming_event", {"event_json": {"platform": "line", "event_id": "stdio-evt-4", "event_type": "message", "user_id": "Ustdio_004", "text": "운영시간이 언제인가요?"}})
        assert res4["results"][0]["action"] == "blocked" and res4["results"][0]["reason"] == "kill_switch"
        assert call("set_kill_switch", {"enabled": False})["kill_switch"]["active"] is False

        # 약속 목표 → 확정 → ICS → 보고서
        goal = call("set_appointment_goal", {"platform": "line", "user_id": "Ustdio_appt", "title": "매장 방문 상담", "date": "2026-12-22", "time_start": "15:00", "duration_minutes": 90, "location": "스타벅스 창원역점", "memo": "시연 포함"})
        assert goal["ok"] is True and goal["appointment"]["status"] == "proposed"
        appt_id = goal["appointment"]["appointment_id"]
        assert goal["appointment"]["start_ts"] == "2026-12-22T15:00:00+09:00" and goal["acceptance_detection"]["enabled"] is True

        fin = call("finalize_appointment", {"conversation_id": "line:Ustdio_appt"})
        assert fin["ok"] is True and fin["confirmed"] is True and fin["appointment"]["status"] == "confirmed"
        assert Path(fin["calendar"]["ics_path"]).is_file()
        assert fin["calendar"]["google"]["provider"] == "ics_only" and fin["calendar"]["google"]["event_payload"]["summary"] == "매장 방문 상담"
        assert fin["reply"]["source"] == "appointment_confirmation" and fin["reply"]["status"] == "dry_run"
        assert "2026-12-22 (화)" in fin["reply"]["text"] and "15:00~16:30" in fin["reply"]["text"] and "스타벅스 창원역점" in fin["reply"]["text"]
        assert 1.5 <= fin["scheduled_delay_s"] <= 8.0

        la = call("list_appointments", {"status": "confirmed"})
        assert la["ok"] is True and la["count"] == 1 and la["appointments"][0]["appointment_id"] == appt_id
        exp = call("export_calendar_ics", {"appointment_id": appt_id})
        assert exp["ok"] is True and exp["count"] == 1 and "BEGIN:VCALENDAR" in exp["exports"][0]["ics_content"]
        assert "DTSTART;TZID=Asia/Seoul:20261222T150000" in exp["exports"][0]["ics_content"]

        rep = call("summarize_conversation_report", {"conversation_id": "line:Ustdio_appt"})
        assert rep["ok"] is True and Path(rep["report_path"]).is_file()
        assert "매장 방문 상담" in rep["markdown"] and "스타벅스 창원역점" in rep["markdown"] and "## 3. 확정된 약속" in rep["markdown"] and "## 2. 상대 정보 메모 (contact_memory)" in rep["markdown"]

        cost = call("get_cost_report", {"days": 7})
        assert cost["ok"] is True and cost["total_usd"] == 0.0 and cost["x_budget"]["daily_budget_usd"] == 50.0

        diag = call("get_talkbridge_status")
        assert diag["ok"] is True and diag["counts"]["appointments"] == 1 and diag["counts"]["confirmed_appointments"] == 1

        # 내 말투 복제(Style Clone) — 실제 샘플 → 말투 지문·Few-shot 추출 → simulate_reply 반영
        style_samples = "안녕하세요! 오늘 날씨 진짜 좋네요ㅋㅋ\n저는 커피 좋아해요 ㅋㅋ\n이번 주말에 시간 돼요?\nㅎㅎ 그럼 이따 연락 주세요~~\n진짜 궁금한 거 있으면 편하게 물어보세요 ㅋㅋ"
        style = call("learn_style_profile", {"samples": style_samples})
        assert style["ok"] is True and style["tone_preset"] == "my_style"
        assert style["style_profile"]["laugh"]["dominant"] == "ㅋㅋ" and style["style_profile"]["formality"] == "존댓말"
        assert 5 <= len(style["few_shot_examples"]) <= 10
        sim_style = call("simulate_reply", {"platform": "line", "text": "운영시간이 언제인가요?"})
        assert sim_style["tone_preset"] == "my_style" and sim_style["has_style_profile"] is True and sim_style["style_clone"] is True
        assert "ㅋㅋ" in sim_style["reply_text"] and "운영시간은 평일 09:00~18:00" in sim_style["reply_text"]
        clone = call("clone_my_style", {"samples": style_samples, "tone_preset": "charming"})
        assert clone["ok"] is True and clone["tone_preset"] == "charming" and clone["overlay"] is True
        sim_overlay = call("simulate_reply", {"platform": "line", "text": "운영시간이 언제인가요?"})
        assert sim_overlay["tone_preset"] == "charming" and "ㅋㅋ" in sim_overlay["reply_text"]

        # 알 수 없는 도구 → JSON-RPC 오류 또는 isError (프로세스는 살아 있어야 함)
        send({"jsonrpc": "2.0", "id": 999, "method": "tools/call", "params": {"name": "no_such_tool", "arguments": {}}})
        err_resp = recv()
        assert err_resp["id"] == 999 and ("error" in err_resp or err_resp.get("result", {}).get("isError") is True)

        again = call("get_status")
        assert again["ok"] is True
    finally:
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def test_worker_cli_once_sample_and_duplicates(tmp_path):
    env = _env(tmp_path)
    res = subprocess.run([sys.executable, "-m", "talkbridge_mcp.worker", "--once"], cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stderr[-1000:]
    data = json.loads(res.stdout)
    assert data["ok"] is True and data["is_sample"] is True and data["mode"] == "dry_run"
    steps = data["steps"]
    assert steps["poll"]["source"] == "sample_events" and steps["poll"]["count"] == 4 and steps["poll"]["is_sample"] is True
    assert any("TALKBRIDGE_ENABLE_LIVE=0" in r for r in steps["poll"]["reasons"])
    assert any("자격증명" in r for r in steps["poll"]["reasons"])
    assert steps["process"]["total"] == 4 and steps["process"]["failed"] == 0
    assert steps["process"]["actions"] == {"dry_run": 2, "escalated": 2}
    assert steps["process"]["replies"] == 4
    assert len(steps["process"]["delays"]) == 4
    for d in steps["process"]["delays"]:
        assert 5.0 <= d["scheduled_delay_s"] <= 25.0  # X 랜덤 지연 [5, 25]
    assert steps["cost"]["today_usd"] == 0.0 and steps["cost"]["x_budget"]["daily_budget_usd"] == 50.0
    assert steps["escalations"]["open"] == 3  # 샘플 1 + 신규 refund·no_faq_match 2
    assert data["summary"]["processed"] == 4 and data["summary"]["escalations"] == 2
    assert data["kill_switch"]["active"] is False

    # 두 번째 실행: 같은 샘플 이벤트 ID → 중복 무시
    res2 = subprocess.run([sys.executable, "-m", "talkbridge_mcp.worker", "--once", "--sample"], cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=120)
    assert res2.returncode == 0
    data2 = json.loads(res2.stdout)
    assert data2["steps"]["process"]["total"] == 4 and data2["steps"]["process"]["actions"] == {"ignored": 4}
    assert data2["steps"]["escalations"]["open"] == 3  # 새 에스컬레이션 없음
    assert data2["summary"]["replies"] == 0


def test_worker_cli_once_kill_switch_and_auto_off(tmp_path):
    kill_dir = tmp_path / "kill"
    kill_dir.mkdir()
    env = _env(kill_dir, {"TALKBRIDGE_KILL_SWITCH": "1"})
    res = subprocess.run([sys.executable, "-m", "talkbridge_mcp.worker", "--once"], cwd=str(kill_dir), env=env, capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stderr[-800:]
    data = json.loads(res.stdout)
    assert data["blocked"] == "kill_switch" and data["kill_switch"]["active"] is True
    assert data["steps"]["poll"]["skipped"] is True and data["summary"]["processed"] == 0

    off_dir = tmp_path / "off"
    off_dir.mkdir()
    env2 = _env(off_dir, {"TALKBRIDGE_AUTO_REPLY": "0"})
    res2 = subprocess.run([sys.executable, "-m", "talkbridge_mcp.worker", "--once"], cwd=str(off_dir), env=env2, capture_output=True, text=True, timeout=120)
    assert res2.returncode == 0, res2.stderr[-800:]
    data2 = json.loads(res2.stdout)
    assert data2["auto_reply_mode"] == "off"
    assert data2["steps"]["process"]["actions"] == {"skipped": 4}
    assert data2["steps"]["escalations"]["open"] == 1  # 시드 샘플만
