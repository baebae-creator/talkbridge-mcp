"""TalkBridge (talkbridge-mcp) — X(트위터) · LINE(공식계정) · 카카오톡 비즈니스 24시간 자동 대화 MCP 서버.

X API v2 + LINE Messaging API + 카카오톡 비즈니스(오픈빌더 스킬 서버 + 상담톡·알림톡 딜러사) 를 연결해
  - 채널별 페르소나 + FAQ 룰 + 선택적 LLM(OpenAI/Gemini)으로 24시간 자동 응답
  - 금칙어·PII 마스킹, 환불·분쟁·결제오류·욕설 에스컬레이션 큐
  - 무한루프 방지(자기 메시지 무시 · 연속 상한 · 쿨다운), X 일일 비용 상한, 킬 스위치
  - 사람처럼 자연스러운 랜덤 응답 지연(지터 + 타이핑 시간)
  - 약속 잡기 목표 설정 → 수락 감지/확정 → iCalendar(.ics)·Google Calendar 정리 → 대화 요약 보고서
를 제공합니다. API 키가 없어도 내장 샘플 대화/이벤트(is_sample: true)로 100% 동작하며,
실발송은 TALKBRIDGE_ENABLE_LIVE=1 게이트를 통과해야만 일어납니다.

"대화의 다리를 놓고, 약속까지 이어 주세요." — TalkBridge 는 LINE·X·카카오의 공식 제품이 아닙니다.
"""

__version__ = "0.2.0"
__all__ = ["__version__"]
