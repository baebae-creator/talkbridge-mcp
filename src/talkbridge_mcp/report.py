"""대화 요약 보고서 — Markdown 문서 생성 (reports/{conversation_id}_{date}.md).

포함 내용:
  - 대화 상대·플랫폼·기간·메시지 수
  - 한 줄 요약 (LLM 키가 있으면 LLM 요약, 없으면 규칙 기반 요약)
  - 상대 정보 메모(contact_memory) — 대화 중 자동 추출한 직업·관심사·취향·선호 시간대·지역·니즈
  - 확정된 약속(일시·장소·캘린더 이벤트 ID/링크·.ics 경로) · 수락 대기 중인 약속 목표
  - 핵심 합의 사항 (FAQ 안내·약속 확정 등)
  - 주의·후속 사항 (열린 에스컬레이션·대기 약속·개인정보 마스킹 안내)
  - 대화 이력 요약
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from . import calendar as calendar_mod
from . import db, memory as memory_mod, persona as persona_mod
from .util import now_iso, parse_dt, safe_filename, today_str, truncate

REPORT_SYSTEM_PROMPT = (
    "너는 판매·상담 대화 요약 도우미다. 주어진 대화 이력을 한국어로 3~5줄로 간결하게 요약하고, "
    "핵심 합의 사항과 후속 조치를 짧게 정리하라. 날조하지 말고 대화에 있는 사실만 써라."
)


def _fmt_ts(ts: Any) -> str:
    dt = parse_dt(ts)
    if dt is None:
        return str(ts or "")
    return dt.strftime("%Y-%m-%d %H:%M")


def _fmt_dt_range(appt: dict[str, Any]) -> str:
    start = parse_dt(appt.get("start_ts"))
    end = parse_dt(appt.get("end_ts"))
    if start is None:
        return str(appt.get("start_ts") or "")
    s = start.strftime("%Y-%m-%d %H:%M")
    e = end.strftime("%H:%M") if end else ""
    tz = appt.get("timezone") or "Asia/Seoul"
    return f"{s} ~ {e} ({tz})" if e else f"{s} ({tz})"


def _calendar_line(appt: dict[str, Any]) -> str:
    parts: list[str] = []
    provider = str(appt.get("calendar_provider") or "")
    if appt.get("calendar_event_id"):
        link = appt.get("calendar_link") or ""
        parts.append(f"Google Calendar 등록됨 (event_id: `{appt['calendar_event_id']}`" + (f", {link}" if link else "") + ")")
    elif provider == "ics_only":
        parts.append("Google Calendar 미설정 — .ics 파일로 대체")
    if appt.get("ics_path"):
        parts.append(f".ics: `{appt['ics_path']}`")
    if not parts:
        parts.append("캘린더 미등록")
    return " · ".join(parts)


def _rule_based_summary(conv: dict[str, Any], messages: list[dict[str, Any]], appointments: list[dict[str, Any]], escalations: list[dict[str, Any]]) -> str:
    inbound = [m for m in messages if m.get("direction") == "in"]
    outbound = [m for m in messages if m.get("direction") == "out"]
    name = conv.get("user_name") or conv.get("user_id") or "상대방"
    lines: list[str] = []
    if inbound:
        first_q = truncate(str(inbound[0].get("text") or "").replace("\n", " "), 60)
        lines.append(f"{name}님과 {str(conv.get('platform') or '').upper()}에서 총 {len(messages)}건(수신 {len(inbound)}·발신 {len(outbound)})의 대화가 오갔습니다. 첫 문의는 “{first_q}”였습니다.")
    else:
        lines.append(f"{name}님과의 대화가 {len(messages)}건 기록되어 있습니다.")
    faq_names = []
    for m in outbound:
        fid = m.get("matched_faq_id")
        if fid and fid not in [f[0] for f in faq_names]:
            faq_names.append((fid, None))
    if faq_names:
        lines.append(f"FAQ 안내 {len(faq_names)}건이 제공되었습니다.")
    confirmed = [a for a in appointments if a.get("status") == "confirmed"]
    proposed = [a for a in appointments if a.get("status") == "proposed"]
    for a in confirmed:
        lines.append(f"약속이 확정되었습니다: {a.get('title') or '약속'} — {_fmt_dt_range(a)}, {a.get('location') or '장소 미정'}.")
    for a in proposed:
        lines.append(f"약속 목표({a.get('title') or '약속'} — {_fmt_dt_range(a)}, {a.get('location') or '장소 미정'})가 상대의 수락을 기다리고 있습니다.")
    open_escs = [e for e in escalations if e.get("status") == "open"]
    if open_escs:
        lines.append(f"사람 확인이 필요한 에스컬레이션 {len(open_escs)}건이 열려 있습니다.")
    return " ".join(lines)


def _llm_summary(settings: Any, transcript: str) -> Optional[str]:
    provider = settings.llm_provider()
    if not provider:
        return None
    try:
        if provider == "openai":
            return persona_mod._llm_openai(settings, REPORT_SYSTEM_PROMPT, [{"role": "user", "content": transcript}], int(settings.llm_timeout))
        return persona_mod._llm_gemini(settings, REPORT_SYSTEM_PROMPT, [{"role": "user", "content": transcript}], int(settings.llm_timeout))
    except Exception:  # noqa: BLE001 - LLM 실패 시 규칙 기반 요약 유지
        return None


def build_conversation_report(
    conn: Any,
    settings: Any,
    conversation_id: str,
    *,
    use_llm: Optional[bool] = None,
) -> dict[str, Any]:
    conv = db.get_conversation(conn, conversation_id)
    if conv is None:
        raise ValueError(f"대화를 찾을 수 없습니다: {conversation_id}")
    messages = db.list_messages(conn, conversation_id, limit=500)
    appointments = db.list_appointments_db(conn, conversation_id=conversation_id, limit=100)
    escalations = db.list_escalations_db(conn, status="all", conversation_id=conversation_id, limit=100)
    persona = persona_mod.resolve_persona(conn, conv.get("platform") or "", conv.get("persona_id") or None)
    memory_summary = memory_mod.contact_memory_summary(conn, conversation_id)

    confirmed = [a for a in appointments if a.get("status") == "confirmed"]
    proposed = [a for a in appointments if a.get("status") == "proposed"]
    open_escs = [e for e in escalations if e.get("status") == "open"]
    inbound = [m for m in messages if m.get("direction") == "in"]
    outbound = [m for m in messages if m.get("direction") == "out"]

    # 1) 한 줄 요약
    transcript = "\n".join(
        f"[{_fmt_ts(m.get('ts'))}] {'상대' if m.get('direction') == 'in' else '도우미'}: {truncate(str(m.get('text') or '').replace(chr(10), ' '), 200)}"
        for m in messages
    )
    summary_text: Optional[str] = None
    summary_source = "rule"
    if use_llm is not False:
        summary_text = _llm_summary(settings, transcript)
        if summary_text:
            summary_source = "llm"
    if not summary_text:
        summary_text = _rule_based_summary(conv, messages, appointments, escalations)

    # 2) 핵심 합의 사항
    agreements: list[str] = []
    seen_faq: set[str] = set()
    for m in outbound:
        fid = m.get("matched_faq_id") or ""
        if fid and fid not in seen_faq:
            seen_faq.add(fid)
            rule = db.get_faq_rule(conn, fid)
            rule_name = (rule or {}).get("name") or fid
            agreements.append(f"FAQ 「{rule_name}」 안내: {truncate(str(m.get('text') or '').replace(chr(10), ' '), 140)}")
    for a in confirmed:
        agreements.append(
            f"약속 확정 — {a.get('title') or '약속'}: {_fmt_dt_range(a)}, {a.get('location') or '장소 미정'}"
            + (f" (약속 ID `{a.get('appointment_id')}`)" if a.get("appointment_id") else "")
        )
    for a in proposed:
        agreements.append(f"약속 목표(수락 대기) — {a.get('title') or '약속'}: {_fmt_dt_range(a)}, {a.get('location') or '장소 미정'}")
    if not agreements:
        agreements.append("별도 합의 사항 없음")

    # 3) 주의 · 후속 사항
    follow_ups: list[str] = []
    for e in open_escs:
        triggers = ", ".join(str(t) for t in (e.get("triggers") or [])) or "unknown"
        follow_ups.append(f"열린 에스컬레이션 `{e.get('escalation_id')}` — 트리거: {triggers} / 사유: {truncate(str(e.get('reason') or e.get('original_text') or ''), 100)}")
    for a in proposed:
        follow_ups.append(f"약속 목표 `{a.get('appointment_id')}` 가 아직 확정되지 않았습니다 — 상대 수락 시 자동 확정 또는 finalize_appointment 로 확정하세요.")
    if any((m.get("meta") or {}).get("pii_masked") for m in inbound):
        follow_ups.append("개인정보(이메일·전화·주민번호·카드번호)가 포함된 메시지는 마스킹되어 저장되었습니다. 원문 확인이 필요하면 담당자가 상대에게 직접 문의하세요.")
    for a in confirmed:
        if not a.get("ics_path") and not a.get("calendar_event_id"):
            follow_ups.append(f"확정 약속 `{a.get('appointment_id')}` 의 캘린더(.ics/Google) 등록이 아직 없습니다 — export_calendar_ics 또는 finalize_appointment 로 정리하세요.")
    if not follow_ups:
        follow_ups.append("특이사항 없음")

    date_str = today_str()
    report_rel = Path(str(getattr(settings, "reports_dir", Path("./reports")))) / f"{safe_filename(conversation_id)}_{date_str}.md"
    generated_at = now_iso()

    # 4) Markdown 본문
    md: list[str] = []
    name = conv.get("user_name") or conv.get("user_id") or "상대방"
    md.append(f"# 대화 요약 보고서 — {name} ({str(conv.get('platform') or '').upper()})")
    md.append("")
    md.append(f"- **대화 ID**: `{conversation_id}`")
    md.append(f"- **상대**: {name} (user_id: `{conv.get('user_id')}`)")
    md.append(f"- **플랫폼**: {str(conv.get('platform') or '').upper()}")
    md.append(f"- **대화 기간**: {(messages[0].get('ts') if messages else '')} ~ {(messages[-1].get('ts') if messages else '')}")
    md.append(f"- **메시지 수**: 수신 {len(inbound)} · 발신 {len(outbound)} · 총 {len(messages)}")
    md.append(f"- **약속 상태**: 확정 {len(confirmed)}건 · 수락 대기 {len(proposed)}건")
    md.append(f"- **열린 에스컬레이션**: {len(open_escs)}건")
    md.append(f"- **보고서 생성**: {generated_at} (요약: {'LLM' if summary_source == 'llm' else '규칙 기반'})")
    md.append(f"- **톤 프리셋**: `{persona.get('tone_preset') or 'charming'}` · **약속 제안 호흡(pacing)**: `{persona_mod.pacing_for(persona)}`")
    md.append("")
    md.append("## 1. 한 줄 요약")
    md.append("")
    md.append(summary_text)
    md.append("")
    md.append("## 2. 상대 정보 메모 (contact_memory)")
    md.append("")
    if memory_summary.get("items"):
        md.append(f"- **한 줄 요약**: {memory_summary.get('summary')}")
        md.append("")
        for cat, label in memory_mod.CATEGORY_LABELS.items():
            vals = (memory_summary.get("grouped") or {}).get(cat) or []
            if vals:
                md.append(f"- **{label}**: {', '.join(vals)}")
    else:
        md.append("- 아직 추출된 상대 정보가 없습니다 (대화가 쌓이면 직업·관심사·취향·선호 시간대·지역·니즈를 자동으로 메모합니다).")
    md.append("")
    md.append("## 3. 확정된 약속")
    md.append("")
    if confirmed:
        for a in confirmed:
            md.append(f"### {a.get('title') or '약속'}")
            md.append(f"- **일시**: {_fmt_dt_range(a)}")
            md.append(f"- **장소**: {a.get('location') or '장소 미정'}")
            if a.get("memo"):
                md.append(f"- **메모**: {a.get('memo')}")
            md.append(f"- **상대**: {a.get('user_name') or a.get('user_id')} ({a.get('platform')})")
            md.append(f"- **캘린더**: {_calendar_line(a)}")
            md.append(f"- **약속 ID**: `{a.get('appointment_id')}` · 확정 시각: {a.get('confirmed_at') or '-'}")
            md.append("")
    else:
        md.append("- 확정된 약속 없음")
        md.append("")
    if proposed:
        md.append("### 수락 대기 중인 약속 목표")
        md.append("")
        for a in proposed:
            md.append(f"- `{a.get('appointment_id')}` **{a.get('title') or '약속'}** — {_fmt_dt_range(a)} · {a.get('location') or '장소 미정'}")
        md.append("")
    md.append("## 4. 핵심 합의 사항")
    md.append("")
    for item in agreements:
        md.append(f"- {item}")
    md.append("")
    md.append("## 5. 주의 · 후속 사항")
    md.append("")
    for item in follow_ups:
        md.append(f"- {item}")
    md.append("")
    md.append("## 6. 대화 이력 요약")
    md.append("")
    if messages:
        for m in messages:
            who = "상대" if m.get("direction") == "in" else ("도우미" if m.get("role") == "assistant" else "담당자")
            tag = ""
            if m.get("matched_faq_id"):
                tag = f" (FAQ: {m['matched_faq_id']})"
            if m.get("status") in ("dry_run",):
                tag += " [드라이런]"
            text = str(m.get("text") or "").replace("\n", " / ")
            md.append(f"- **{_fmt_ts(m.get('ts'))}** · {who}{tag}: {text}")
    else:
        md.append("- 메시지 없음")
    md.append("")
    md.append("---")
    md.append("")
    md.append("_이 보고서는 talkbridge-mcp 가 자동 생성했습니다. 개인정보는 마스킹된 상태로 기록됩니다._")
    md.append("")
    markdown = "\n".join(md)

    report_path = report_rel
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(markdown, encoding="utf-8")

    # 확정 약속 행에 report_path 기록
    for a in confirmed:
        try:
            db.update_appointment(conn, a["appointment_id"], report_path=str(report_path))
        except Exception:  # noqa: BLE001
            pass

    return {
        "ok": True,
        "conversation_id": conversation_id,
        "report_path": str(report_path),
        "abs_path": str(report_path.resolve()),
        "report_date": date_str,
        "bytes": len(markdown.encode("utf-8")),
        "summary_source": summary_source,
        "summary": {
            "overview": summary_text,
            "appointments_confirmed": [
                {
                    "appointment_id": a.get("appointment_id"),
                    "title": a.get("title"),
                    "start_ts": a.get("start_ts"),
                    "end_ts": a.get("end_ts"),
                    "location": a.get("location"),
                    "calendar_event_id": a.get("calendar_event_id"),
                    "calendar_link": a.get("calendar_link"),
                    "ics_path": a.get("ics_path"),
                }
                for a in confirmed
            ],
            "appointments_pending": [
                {"appointment_id": a.get("appointment_id"), "title": a.get("title"), "start_ts": a.get("start_ts"), "location": a.get("location")}
                for a in proposed
            ],
            "agreements": agreements,
            "follow_ups": follow_ups,
            "contact_memory": memory_summary,
            "open_escalations": [e.get("escalation_id") for e in open_escs],
            "message_count": len(messages),
        },
        "markdown": markdown,
    }
