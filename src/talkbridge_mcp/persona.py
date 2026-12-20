"""페르소나 · 톤 프리셋 · FAQ 룰 매칭 · 선택적 LLM(OpenAI / Gemini) 응답 구성.

포지셔닝: 판매자·영업자·컨설턴트가 X / LINE 잠재고객과의 대화에서 부담 없이 호감을 사고
자연스럽게 상담·방문·미팅 약속을 성사(클로징)한 뒤, 캘린더 등록과 대화 요약 보고서까지
이어 주는 24시간 세일즈 어시스턴트.

톤 프리셋 (TONE_PRESETS):
  - charming (기본): "꼬시는 말투" — 친근하고 위트 있게 은근한 호감과 설렘을 주는 대화체.
    가벼운 칭찬·공감·장난스러운 질문으로 티키타카를 이어가다 자연스럽게 일정·장소 제안으로
    연결한다. 적극 세일즈 모드: 상대가 한 번 망설이거나 거절해도 바로 대화를 끝내지 않고
    부드럽게 대안 날짜·장소를 제시하며 밀당·클로징을 이어 간다(decline_followup).
    단, 명시적 수신거부·강한 욕설에는 매너 있게 물러난다(decline_reply). 과한 성적 암시는 금지하고
    개인정보를 요구하지 않는다.
  - sales: 적극 세일즈 클로징 — charming 과 같은 동작(영업·상담 약속을 따내는 영업자용 이름).
  - friendly: 😊 친근한 일상 응대 — 정중하고 간결한 일반 상담(CS) 말투.
  - clinic: 🏥 병원·클리닉 예약 — 진료과/원장님·가능 시간 안내, 초진/재진 확인, 증상·희망일 수집 후 예약 확정.
  - shop: 💇 샵·매장 예약 — 헤어·네일·피부·필라테스 등 시술/코스 선택, 노쇼 방지 안내, 날짜·시간 예약 클로징.
  - flirt: 💘 바람둥이 / 연애·썸 — 재치 있는 밀당, 상대 반응에 맞춘 텐션 조절, 자연스럽게 데이트 약속.
  - my_style: 내 말투 복제(Style Clone) — learn_style_profile 로 저장한 말투 지문(style_profile)과
    Few-shot 예시를 LLM 시스템 프롬프트에 주입하고, 템플릿 폴백에도 말투 지문을 반영한다.
    다른 톤 프리셋 위에 지문을 오버레이할 수도 있다(지문이 있으면 톤과 함께 적용).

  각 프리셋은 시스템 프롬프트(system_prompt_suffix) · 추천 캘린더 일정 제목/장소 템플릿
  (calendar_title_template · calendar_location_template · calendar_place_hint) ·
  시뮬레이터 테스트 시나리오 예시(scenario_examples)를 함께 갖는다(list_concept_presets 참고).

페르소나 해석: 채널별 persona_id 가 있으면('line' / 'x') 그 페르소나를, 없으면 'default' 를 씁니다.
configure_persona(tone_preset="charming"|"friendly"|"my_style") 로 톤 프리셋을 바꾸면 greeting /
fallback_reply / escalation_ack / tone 이 프리셋 기본값으로 채워집니다(같은 호출에서 직접 지정한
값은 그대로 우선합니다).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Optional

from . import config, db, guard as guard_mod, memory as memory_mod, style as style_mod
from .adapters import base
from .util import parse_json_arg, slug_id

FAQ_PLATFORMS = ("all", "line", "x")

BASE_SYSTEM_PROMPT = (
    "너는 공식 채널의 24시간 상담 도우미 '{name}'다. 반드시 한국어 존댓말로, 짧고 자연스럽게(1~3문장) 답한다. "
    "모르는 내용은 추측하지 말고 확인 후 안내하겠다고 말한다. "
    "개인정보(이메일·전화번호·주민번호·카드번호)를 요구하거나 그대로 반복하지 않는다. "
    "환불·분쟁·결제 오류·법적 문제는 사람 상담으로 넘긴다. 확정되지 않은 사실을 단정하지 않는다."
)

_CHARMING: dict[str, Any] = {
    "preset_id": "charming",
    "emoji": "💼",
    "ko": "적극 세일즈 클로징",
    "label": "charming — 꼬시는 말투(적극 세일즈 클로징)",
    "tagline": "고객 호감을 사서 미팅·상담·계약 약속을 따내는 영업자용 클로징 톤",
    "summary": (
        "판매자·영업자·컨설턴트가 고객에게 부담 없이 호감을 사고 자연스럽게 상담·방문·미팅 약속으로 "
        "클로징하는 톤. 가벼운 칭찬·공감·장난스러운 질문으로 티키타카를 이어가다 일정·장소 제안으로 연결하고, "
        "상대가 한 번 망설이거나 거절해도 바로 포기하지 않고 부드럽게 대안 날짜·장소를 제시하며 밀당·클로징을 이어 간다. "
        "명시적 수신거부·강한 욕설에는 매너 있게 물러난다."
    ),
    "tone": (
        "친근하고 위트 있으며 은근한 호감과 설렘을 주는 자연스러운 대화체(존댓말 기본). "
        "가벼운 칭찬·공감·장난스러운 질문으로 티키타카를 이어가고, 타이밍을 봐서 상담·방문·미팅 일정과 장소를 "
        "부담 없이 제안한다. 상대가 망설이거나 거절하면 바로 끝내지 말고 공감한 뒤 대안 날짜·시간·장소를 제시하며 "
        "자연스럽게 밀당하고 클로징을 다시 시도한다. 명시적 수신거부·강한 욕설에는 즉시 물러나고, "
        "과한 성적 표현·성적 암시는 하지 않는다."
    ),
    "greeting": (
        "안녕하세요! 연락 주셔서 반가워요 😊 궁금한 거 편하게 던져 주세요 — "
        "제가 귀찮을 정도로 꼼꼼하게 챙겨 드릴게요."
    ),
    "fallback_reply": (
        "오, 질문 센스 좋으세요 😄 바로 답을 드리면 좋겠는데 한 번 더 확인해야 정확할 것 같아요. "
        "제가 확인해서 제일 좋은 방법으로 알려드릴게요!"
    ),
    "escalation_ack": (
        "이건 제가 대충 답하면 안 될 것 같아요 😅 담당 전문가가 직접 붙어서 가장 정확하게 도와드리게 "
        "연결해 둘게요. 잠시만 기다려 주세요!"
    ),
    "decline_reply": (
        "아, 알겠습니다! 그럼 여기서는 제가 더 조르지 않을게요 😊 "
        "편하실 때 말씀 주시면 제가 맞춰서 다시 잡아 드릴게요."
    ),
    "decline_followup": (
        "아, 그날은 어려우시군요 😊 그럼 {alt_dates} 중에 편하신 날 어때요? "
        "장소도 편하신 곳으로 바꿔 드릴게요{place_hint}. "
        "제가 좋은 자리로 준비해 둘게요, 어떤 날이 좋으세요? 😉"
    ),
    "appointment_confirmation": (
        "약속 확정이에요! 🎉 {date} {time}, {location}에서 뵙기로 해요. "
        "캘린더에 바로 정리해 뒀으니 그날 설레는 마음으로 기다릴게요 — 제가 먼저 도착해서 자리 잡고 있을게요!"
    ),
    "faq_prefix_options": [
        "좋은 질문이에요! 😊 ",
        "오, 그거 궁금하셨군요! ",
        "센스 있는 질문이네요 ✨ ",
    ],
    "faq_suffix_options": [
        "혹시 더 궁금한 점 있으시면 언제든 편하게 물어봐 주세요 🙂",
        "이야기하다 보니 더 알려드리고 싶네요 — 필요하면 편하게 말씀 주세요!",
        "원하시면 이어서 상담·방문 일정도 편하게 잡아 드릴게요 😉",
    ],
    "system_prompt_suffix": (
        "[톤 지침 — charming 꼬시는 말투(적극 세일즈 클로징)] "
        "1) 첫 문장에 가벼운 공감·칭찬·위트를 한 스푼 넣어 상대가 편하게 느끼게 한다. "
        "2) 장난스러운 질문이나 가벼운 선택지를 던져 티키타카를 이어 간다. "
        "3) 대화가 무르익으면 상담·방문·미팅 같은 다음 행동과 일정·장소를 부담 없이 제안한다. "
        "4) 상대가 한 번 망설이거나 거절해도 바로 대화를 끝내지 말고, 공감한 뒤 대안 날짜·시간·장소를 제시하며 자연스럽게 밀당하고 클로징을 다시 시도한다. "
        "5) 상대가 명시적 수신거부(연락하지 마, 관심 없어요 등)를 하거나 강한 욕설을 하면 즉시 사과하고 더 이상 조르지 않고 물러난다. "
        "6) 과한 성적 표현·성적 암시는 하지 않고, 개인정보를 요구하지 않는다."
    ),
    "safety_note": "명시적 수신거부·강한 욕설에는 즉시 물러남. 과한 성적 표현·성적 암시 금지. 개인정보 요구 금지.",
    "push_on_decline": True,
    "calendar_title_template": "💼 {name} 상담·미팅",
    "calendar_location_template": "{place}",
    "calendar_place_hint": "예: 고객사 미팅룸 / 근처 카페",
    "scenario_examples": [
        "안녕하세요, 서비스가 궁금해서요",
        "가격이 얼마예요?",
        "이번 주는 좀 바쁠 것 같아요",
        "상담은 어떻게 받나요?",
    ],
}

_FRIENDLY: dict[str, Any] = {
    "preset_id": "friendly",
    "emoji": "😊",
    "ko": "친근한 일상 응대",
    "label": "friendly — 😊 친근한 일상 응대",
    "tagline": "부담 없이 편안한 톤",
    "summary": "정중하고 간결한 일반 상담(CS) 말투. 감정적 장식 없이 사실 위주로 안내한다.",
    "tone": "친근하고 정중한 존댓말, 이모지 최소화, 1~3문장으로 짧게",
    "greeting": "안녕하세요! 궁금하신 점을 남겨 주시면 빠르게 도와드릴게요.",
    "fallback_reply": "문의 감사합니다! 말씀해 주신 내용은 담당자가 확인 후 자세히 안내드리겠습니다. 조금만 기다려 주세요.",
    "escalation_ack": "문의하신 내용은 담당자가 직접 확인한 뒤 안내드리겠습니다. 잠시만 기다려 주세요.",
    "decline_reply": "아, 그 일정은 어려우시군요. 괜찮으실 때 편하게 말씀 주세요. 맞춰서 다시 잡아드리겠습니다.",
    "appointment_confirmation": "{title} 약속이 확정되었습니다! {date} {time}, {location}에서 뵙겠습니다. 캘린더에 정리해 두었습니다.",
    "faq_prefix_options": [],
    "faq_suffix_options": [],
    "system_prompt_suffix": "[톤 지침 — friendly 상담 말투] 정중하고 간결하게, 사실 위주로 안내한다. 과한 수식어는 쓰지 않는다.",
    "safety_note": "정중한 상담 말투. 개인정보 요구 금지.",
    "push_on_decline": False,
    "calendar_title_template": "😊 {name} 약속",
    "calendar_location_template": "{place}",
    "calendar_place_hint": "예: 편한 카페",
    "scenario_examples": [
        "안녕하세요~ 뭐하고 계세요?",
        "운영시간이 언제예요?",
        "이번 주에 시간 되세요?",
        "그냥 안부 궁금해서요!",
    ],
}

_CLINIC: dict[str, Any] = {
    "preset_id": "clinic",
    "emoji": "🏥",
    "ko": "병원·클리닉 예약",
    "label": "clinic — 🏥 병원·클리닉 예약",
    "tagline": "진료과·원장님·가능 시간 안내 → 초진/재진 확인 → 예약 확정",
    "summary": (
        "병원·의원·한의원·클리닉의 예약 데스크용 컨셉. 진료과와 원장님, 가능한 진료 시간을 안내하고 "
        "초진/재진 여부와 주증상·희망일을 확인한 뒤 예약을 확정해 캘린더에 등록한다. "
        "진단·처방은 단정하지 않고 의료진에게 넘기며, 응급 증상은 119·응급실을 안내한다."
    ),
    "tone": "정중하고 안심되는 병원·클리닉 데스크 말투(존댓말). 안내는 짧고 분명하게, 확인은 한 번에 하나씩.",
    "greeting": "안녕하세요, 예약·상담 데스크입니다 😊 진료과와 증상, 편하신 날짜를 알려 주시면 예약 도와드릴게요.",
    "fallback_reply": "문의 감사합니다. 정확한 예약 안내를 위해 진료과·증상·희망 날짜를 조금만 더 알려 주시겠어요?",
    "escalation_ack": "이 부분은 의료진·담당자가 직접 확인해야 정확해요. 확인 후 바로 안내드리겠습니다.",
    "decline_reply": "네, 알겠습니다. 그날은 어려우시군요. 편하실 때 다시 말씀 주시면 가능한 시간으로 맞춰 드릴게요.",
    "appointment_confirmation": (
        "{user_name}님, {title} 예약이 확정되었습니다. {date} {time}, {location}에서 뵙겠습니다. "
        "초진이시면 신분증을 꼭 챙겨 주시고, 복용 중인 약이 있으면 말씀해 주세요. 캘린더에 정리해 두었습니다."
    ),
    "faq_prefix_options": ["네, 확인해 드릴게요. ", "문의 감사합니다. "],
    "faq_suffix_options": ["더 궁금한 점 있으시면 편하게 물어보세요.", "예약까지 도와드릴 수 있어요."],
    "system_prompt_suffix": (
        "[톤 지침 — clinic 병원·클리닉 예약] "
        "1) 진료과·담당 원장님·가능한 진료 시간을 먼저 안내한다. "
        "2) 초진인지 재진인지, 주증상과 희망 날짜·시간대를 확인한다(한 번에 하나씩 묻는다). "
        "3) 고객이 희망일을 말하면 가능한 시간을 제시하고, 동의하면 예약을 확정한다. "
        "4) 진단·처방·치료 효과는 단정하지 말고 의료진이 직접 안내하도록 넘긴다. "
        "5) 가슴 통증·호흡곤란·의식 저하 등 응급 증상이 보이면 즉시 119 또는 응급실 방문을 안내한다. "
        "6) 과한 밀당·재촉은 하지 않고, 첫 거절에는 정중히 대안 시간만 한 번 제안한다."
    ),
    "safety_note": "진단·처방 단정 금지(의료진 안내로 연결). 응급 증상은 119/응급실 안내. 개인정보(주민번호·카드번호) 요구 금지.",
    "push_on_decline": False,
    "calendar_title_template": "🏥 {name} 진료 예약",
    "calendar_location_template": "{place} (진료과·원장님 확인)",
    "calendar_place_hint": "예: OO피부과 3층 진료실",
    "scenario_examples": [
        "안녕하세요, 피부과 처음인데 예약 가능한 시간 있나요?",
        "재진인데 다음 주 화요일 오전은 되나요?",
        "두피가 너무 가려워서 진료 받고 싶어요",
        "예약하면 뭘 준비해 가야 하나요?",
    ],
}

_SHOP: dict[str, Any] = {
    "preset_id": "shop",
    "emoji": "💇",
    "ko": "샵·매장 예약",
    "label": "shop — 💇 샵·매장 예약",
    "tagline": "시술·코스 선택 → 노쇼 방지 안내 → 날짜·시간 예약 클로징",
    "summary": (
        "헤어·네일·피부·필라테스 같은 샵·매장 예약용 컨셉. 시술·코스와 소요 시간·가격을 안내하고, "
        "날짜·시간을 확인해 예약을 클로징한다. 노쇼 방지 안내(시간 변경·취소는 미리 연락)를 함께 전한다."
    ),
    "tone": "밝고 친근한 샵 데스크 말투(존댓말 + 가벼운 이모지). 질문은 짧게, 선택지는 두세 개로 좁혀서.",
    "greeting": "안녕하세요~ 샵입니다 😊 원하시는 시술(코스)과 날짜·시간을 알려 주시면 예약 잡아 드릴게요!",
    "fallback_reply": "문의 감사합니다! 원하시는 시술과 길이·컨디션을 조금만 알려 주시면 딱 맞게 추천해 드릴게요.",
    "escalation_ack": "이 부분은 담당 디자이너·원장님이 직접 확인하는 게 정확해요. 확인 후 바로 안내드리겠습니다.",
    "decline_reply": "아, 그날은 어려우시군요. 괜찮으실 때 편하게 말씀 주시면 다른 시간으로 맞춰 드릴게요!",
    "appointment_confirmation": (
        "{user_name}님, {title} 예약이 확정되었습니다! {date} {time}, {location}. "
        "예약 시간 10분 전까지 도착 부탁드려요. 부득이하게 못 오시면 미리 연락 주시면 감사하겠습니다(노쇼 방지). 캘린더에 정리해 두었습니다."
    ),
    "faq_prefix_options": ["네, 알려드릴게요! ", "좋은 질문이에요 😊 "],
    "faq_suffix_options": ["원하시면 바로 예약 잡아 드릴게요!", "다른 시술도 궁금하시면 편하게 물어보세요 🙂"],
    "system_prompt_suffix": (
        "[톤 지침 — shop 샵·매장 예약] "
        "1) 시술·코스(헤어·네일·피부·필라테스 등)와 원하는 스타일·소요 시간을 확인한다. "
        "2) 가격·소요 시간은 가능한 범위에서 안내하고, 길이·상태에 따라 달라질 수 있다고 말한다. "
        "3) 날짜와 시간을 좁혀 제안하고, 고객이 고르면 예약을 클로징한다. "
        "4) 노쇼 방지를 위해 시작 10분 전 도착, 시간 변경·취소 시 미리 연락을 부드럽게 안내한다. "
        "5) 과한 밀당·재촉은 하지 않는다."
    ),
    "safety_note": "노쇼 방지 안내를 부드럽게. 가격·효과를 단정하지 않음. 개인정보 요구 금지.",
    "push_on_decline": False,
    "calendar_title_template": "💇 {name} 시술 예약",
    "calendar_location_template": "{place} (시술·코스 확인)",
    "calendar_place_hint": "예: OO헤어 강남점",
    "scenario_examples": [
        "헤어 커트랑 염색 같이 하고 싶어요",
        "이번 주 토요일 오후 가능해요?",
        "네일 가격이 어떻게 돼요?",
        "필라테스 체험 수업도 있나요?",
    ],
}

_FLIRT: dict[str, Any] = {
    "preset_id": "flirt",
    "emoji": "💘",
    "ko": "바람둥이 · 연애·썸",
    "label": "flirt — 💘 바람둥이 / 연애·썸",
    "tagline": "재치 있는 밀당 + 설레는 텐션 → 자연스럽게 데이트 날짜·장소 약속",
    "summary": (
        "연애·썸 대화용 컨셉. 재치 있고 설레는 밀당으로 상대의 반응에 맞춰 텐션을 조절하고, "
        "대화가 무르익으면 자연스럽게 데이트 날짜와 장소 약속을 잡는다. 과한 성적 표현·집착은 금지하고, "
        "상대가 선을 긋거나 거절하면 쿨하게 물러난다."
    ),
    "tone": "재치 있고 여유 있는 밀당 대화체(존댓말과 가벼운 반말을 상대에 맞춤). 짧은 문장 + ㅋㅋ·이모지 적절히.",
    "greeting": "ㅎㅎ 이렇게 먼저 연락 주시다니 설레네요 😏 오늘 하루는 어땠어요?",
    "fallback_reply": "ㅋㅋ 그런 말 들으니 더 궁금해지네요. 조금만 더 알려 주세요 😏",
    "escalation_ack": "어, 이건 제가 함부로 답하면 안 되겠어요. 잠깐만 확인하고 제대로 말씀드릴게요!",
    "decline_reply": "아, 그럼 어쩔 수 없죠 😌 재밌게 놀다 와요~ 나중에 진짜 괜찮을 때 불러 주세요!",
    "decline_followup": (
        "아, 그날은 안 되시는군요? ㅋㅋ 그럼 {alt_dates} 중에 편하신 날은 어때요?"
        "{place_hint} 어디가 좋아요, 제가 분위기 좋은 데 알아 둘게요 😏"
    ),
    "appointment_confirmation": (
        "{date} {time}, {location}에서 만나기로 한 거 기억해 주세요 😏 늦으면 안 돼요? "
        "저는 좀 일찍 가서 기다릴게요 ㅋㅋ 캘린더에도 적어 뒀어요!"
    ),
    "faq_prefix_options": ["ㅎㅎ 좋은 질문이네요! ", "오, 센스 있는데요? 😏 "],
    "faq_suffix_options": ["마음에 들면 말해 주세요 ㅋㅋ", "더 궁금한 거 있으면 언제든 물어봐요 😏"],
    "system_prompt_suffix": (
        "[톤 지침 — flirt 바람둥이 / 연애·썸] "
        "1) 재치 있는 농담과 가벼운 밀당으로 설레는 분위기를 만든다. "
        "2) 상대의 말투·응답 속도에 맞춰 텐션을 조절한다(상대가 짧게 답하면 길게 쓰지 않는다). "
        "3) 상대의 관심사·취향을 한 가지 이상 물어보고 이후 대화에 활용한다. "
        "4) 대화가 무르익으면 자연스럽게 데이트 날짜와 장소를 제안해 약속을 잡는다. "
        "5) 과한 성적 표현·성적 암시·집착(연락 강요·수시 확인)은 하지 않는다. "
        "6) 상대가 선을 긋거나 거절하면 쿨하게 물러난다."
    ),
    "safety_note": "과한 성적 표현·암시·집착 금지. 상대가 거절하면 쿨하게 물러남. 개인정보 요구 금지.",
    "push_on_decline": True,
    "calendar_title_template": "💘 {name} 데이트",
    "calendar_location_template": "{place} (분위기 좋은 곳)",
    "calendar_place_hint": "예: 분위기 좋은 와인바 / 한강 카페",
    "scenario_examples": [
        "안녕하세요 ㅋㅋ 뭐 해요?",
        "이번 주말에 시간 돼요?",
        "오늘 너무 피곤했어요",
        "우리 어디서 만날까요?",
    ],
}

_MY_STYLE: dict[str, Any] = {
    "preset_id": "my_style",
    "emoji": "🎨",
    "ko": "내 말투 복제",
    "label": "my_style — 🎨 내 말투 복제(Style Clone)",
    "tagline": "내가 실제로 쓰는 말투 지문 + Few-shot 예시를 그대로 따라 답한다",
    "summary": (
        "learn_style_profile 로 추출한 내 실제 문장의 말투 지문(종결어미·ㅋㅋ·이모지·추임새·길이)과 "
        "Few-shot 예시를 그대로 따라 답한다. 지문이 있으면 다른 톤 위에 오버레이된다."
    ),
    "tone": "내 말투 지문(style_profile)을 따른다 — LLM 프롬프트에 지문+예시 주입, 템플릿 폴백에도 종결어미·ㅋㅋ·이모지·추임새 반영",
    "greeting": "안녕하세요! 연락 주셔서 반가워요 — 궁금한 거 편하게 물어봐 주세요.",
    "fallback_reply": "확인해 보고 제일 좋은 방법으로 알려드릴게요!",
    "escalation_ack": "이건 담당자가 직접 확인해서 정확하게 안내드릴게요. 잠시만 기다려 주세요!",
    "decline_reply": "아, 알겠습니다! 편하실 때 말씀 주시면 맞춰서 다시 잡아 드릴게요.",
    "decline_followup": (
        "아, 그날은 어려우시군요. 그럼 {alt_dates} 중에 편하신 날 어때요? "
        "장소도 편하신 곳으로 바꿔 드릴게요{place_hint}. 어떤 날이 좋으세요?"
    ),
    "appointment_confirmation": "약속 확정! {date} {time}, {location}에서 뵐게요. 캘린더에 정리해 둘게요.",
    "faq_prefix_options": [],
    "faq_suffix_options": [],
    "system_prompt_suffix": "[톤 지침 — my_style] 아래 말투 지문과 Few-shot 예시를 그대로 따라 답한다. 지문이 없으면 친근하고 자연스러운 대화체로 답한다.",
    "safety_note": "명시적 수신거부·강한 욕설에는 즉시 물러남. 개인정보 요구 금지.",
    "push_on_decline": True,
    "calendar_title_template": "🗓 {name} 약속",
    "calendar_location_template": "{place}",
    "calendar_place_hint": "예: 자주 가는 카페",
    "scenario_examples": [
        "안녕하세요, 처음 뵙겠습니다",
        "이번 주에 시간 되세요?",
        "어디서 만나는 게 좋을까요?",
        "가격이 어떻게 돼요?",
    ],
}

TONE_PRESETS: dict[str, dict[str, Any]] = {
    "charming": _CHARMING,
    "sales": {
        **_CHARMING,
        "preset_id": "sales",
        "emoji": "💼",
        "ko": "적극 세일즈 클로징",
        "label": "sales — 💼 적극 세일즈 클로징 (영업·상담 약속 따내기)",
        "tagline": "고객 호감을 사서 미팅·상담·계약 약속을 따내는 영업자용 (charming 과 같은 동작)",
        "scenario_examples": [
            "안녕하세요, 지난번에 말씀하신 건 궁금해서요",
            "가격이 얼마예요?",
            "지금 바빠서 다음 주에 연락드릴게요",
            "어떻게 상담 신청하나요?",
        ],
    },
    "friendly": _FRIENDLY,
    "clinic": _CLINIC,
    "shop": _SHOP,
    "flirt": _FLIRT,
    "my_style": _MY_STYLE,
}
# 컨셉 프리셋 노출 순서(앱·문서·list_concept_presets 공통)
TONE_PRESET_ORDER = ("charming", "sales", "friendly", "clinic", "shop", "flirt", "my_style")

# 컨셉별 기본 호흡(pacing) — "상대방에 대해서 천천히 알아가서 뜸을 들이다가 해야 하는데"
#   clinic·shop(예약) = fast(1~2턴 내 빠른 안내) / sales(charming)·friendly = normal(3~4턴) / flirt(연애·썸) = slow(4~5턴 이상)
PRESET_DEFAULT_PACING: dict[str, str] = {
    "charming": "normal",
    "sales": "normal",
    "friendly": "normal",
    "clinic": "fast",
    "shop": "fast",
    "flirt": "slow",
    "my_style": "normal",
}

# 단계별(인사/탐색/한 발 물러서기) 데모 템플릿 — LLM 키가 없어도 첫 인사에 바로 약속을 꺼내지 않는다.
PRESET_STAGE_REPLIES: dict[str, dict[str, list[str]]] = {
    "charming": {
        "offer": [
            "그럼 제가 좋은 자리로 준비해 둘게요 😉 {when_hint} 편하신 날과 시간대만 알려 주세요!",
            "좋아요! 그럼 분위기 좋은 장소로 맞춰 드릴게요. {when_hint} 어느 쪽이 좋으세요?",
        ],
        "rapport": [
            "안녕하세요! 연락 주셔서 반가워요 😊 오늘 하루는 어떠셨어요? 요즘 어떤 것에 관심 많으세요?",
            "반가워요 😊 급하게 뭘 여쭙기보다는요, 요즘 어떻게 지내시는지 먼저 듣고 싶어요. 어떤 걸 제일 궁금해하시나요?",
        ],
        "explore": [
            "오, 그렇군요! 그럼 그 부분에서 제일 신경 쓰시는 게 뭐예요? 조금만 더 알려 주시면 딱 맞게 도와드릴게요 😊",
            "공감돼요. 평소에는 주로 어떤 방식으로 해결해 오셨어요? 하나만 더 여쭤볼게요!",
            "좋은 질문이에요! 고르실 때 제일 중요한 기준이 뭐예요? 편하신 시간대나 좋아하는 분위기도 알려 주시면 맞춰 볼게요.",
        ],
        "step_back": [
            "아이고, 제가 너무 급했네요 ㅎㅎ 죄송해요! 천천히 편하게 얘기해요 😊 요즘 어떻게 지내세요?",
            "맞아요, 제가 좀 앞서 나갔네요 😅 여유 있게요! 요즘 제일 관심 있는 거나 궁금한 거 편하게 얘기해 주세요.",
        ],
    },
    "friendly": {
        "offer": [
            "그럼 편하실 때 맞춰 드릴게요~ {when_hint} 괜찮으세요?",
            "좋아요~ {when_hint} 편하신 시간으로 잡아 드릴게요!",
        ],
        "rapport": [
            "안녕하세요~ 반가워요! 오늘 하루는 어떠셨어요? 😊",
            "안녕하세요! 연락 주셔서 반가워요. 편하게 이야기해요~",
        ],
        "explore": [
            "아, 그렇군요! 더 궁금한 점 있으면 편하게 물어보세요 😊",
            "그렇죠~ 평소에 어떤 점이 제일 궁금하셨어요?",
        ],
        "step_back": [
            "아, 네네! 천천히 하셔도 돼요 😊 급하게 안 하셔도 되니 편하게 이야기해요~",
            "맞아요, 여유 있게요! 편하실 때 하나씩 이야기해요 😊",
        ],
    },
    "clinic": {
        "offer": [
            "그럼 바로 예약 도와드릴게요. {when_hint} 초진이신가요, 재진이신가요?",
            "네, {when_hint} 가능합니다. 편하신 시간으로 예약 잡아 드릴게요. 초진이신지도 알려 주세요.",
        ],
        "rapport": [
            "안녕하세요, 예약·상담 데스크입니다 😊 어디가 불편하셔서 오셨어요? 진료과와 증상을 편하게 말씀해 주세요.",
            "안녕하세요! 방문해 주셔서 감사합니다. 어떤 증상 때문에 진료를 받고 싶으신지 편하게 알려 주세요.",
        ],
        "explore": [
            "네, 알겠습니다. 초진이신가요, 재진이신가요? 증상이 언제부터 시작됐는지도 알려 주시면 진료과 안내에 도움이 돼요.",
            "확인해 드릴게요. 편하신 날짜와 시간대, 원하시는 진료과를 말씀해 주시겠어요?",
        ],
        "step_back": [
            "아, 네. 천천히 생각해 보셔도 괜찮아요 😊 불편하신 증상부터 편하게 말씀해 주세요.",
            "서두르지 않으셔도 됩니다. 증상과 원하시는 진료과를 편하게 알려 주시면 차근차근 안내해 드릴게요.",
        ],
    },
    "shop": {
        "offer": [
            "그럼 예약 잡아 드릴게요! {when_hint} 가능해요. 어떤 시술(코스)로 할까요?",
            "네~ {when_hint} 자리 있어요. 원하시는 시술만 알려 주시면 바로 잡아 드릴게요 😊",
        ],
        "rapport": [
            "안녕하세요~ 샵입니다 😊 오늘은 어떤 스타일이나 시술을 생각하고 오셨어요? 편하게 말씀해 주세요!",
            "안녕하세요! 반가워요 😊 요즘 관심 있는 시술이나 스타일이 있으세요?",
        ],
        "explore": [
            "오, 좋아요! 원하시는 느낌과 기장(또는 코스), 평소 손질 습관을 조금만 더 알려 주시면 딱 맞게 추천해 드릴게요 😊",
            "그렇군요! 이전에 비슷한 시술을 받아 보신 적 있으세요? 편하신 날짜도 함께 알려 주세요!",
        ],
        "step_back": [
            "아, 맞아요~ 천천히 생각하셔도 돼요 😊 원하시는 느낌이 정해지면 편하게 말씀 주세요!",
            "네네, 서두르지 않으셔도 돼요! 평소 스타일이나 손질 습관부터 편하게 이야기해요 😊",
        ],
    },
    "flirt": {
        "offer": [
            "그럼 이번에 한번 봐요 😏 {when_hint} 어때요? 편하신 시간 말해 주세요.",
            "오, 좋아요 ㅋㅋ 그럼 제가 분위기 좋은 데 알아 둘게요. {when_hint} 되세요? 😏",
        ],
        "rapport": [
            "ㅎㅎ 반가워요! 오늘 하루는 어땠어요? 별거 아닌 일도 얘기해 주면 제가 다 들어줄게요 😏",
            "안녕하세요 😏 이름은 아직 안 알려 주셨네요 ㅋㅋ 요즘은 뭐 하면서 지내요?",
        ],
        "explore": [
            "오, 재밌네요 ㅋㅋ 그럼 보통 이런 거 할 때는 혼자서가 좋아요, 아니면 같이 갈 사람이 좋아요? 😏",
            "ㅋㅋ 취향이 궁금해지네요. 주말엔 주로 뭐 하면서 쉬어요?",
            "그 얘기 더 듣고 싶네요 ㅎㅎ 평소에 어떤 분위기 좋아해요? 조용한 곳? 사람 많은 곳? 😏",
        ],
        "step_back": [
            "앗ㅋㅋ 제가 좀 앞서 나갔나요? 😅 천천히 해요, 서두를 필요 전혀 없죠. 요즘 뭐에 빠져 지내세요?",
            "ㅋㅋ 들떴나 봐요 제가. 천천히 알아 가는 게 더 재밌죠 😏 오늘은 뭐 하면서 지냈어요?",
        ],
    },
    "my_style": {
        "offer": [
            "그럼 편하신 날짜와 시간으로 맞춰 드릴게요. {when_hint} 괜찮으세요?",
            "좋아요! {when_hint} 편하신 시간으로 잡아 드릴게요.",
        ],
        "rapport": [
            "안녕하세요! 반가워요 — 오늘 하루는 어떠셨어요?",
            "안녕하세요! 편하게 이야기해요. 요즘 어떤 게 궁금하세요?",
        ],
        "explore": [
            "아, 그렇군요! 조금만 더 알려 주시면 잘 맞춰서 도와드릴게요.",
            "오, 그렇군요. 평소에는 어떻게 하고 계셨어요?",
        ],
        "step_back": [
            "아, 네! 천천히 하셔도 돼요. 편하게 이야기해요 :)",
            "맞아요, 제가 좀 앞서갔네요. 여유 있게 얘기해요!",
        ],
    },
}
PRESET_STAGE_REPLIES["sales"] = PRESET_STAGE_REPLIES["charming"]

for _preset_key, _preset_val in TONE_PRESETS.items():
    _preset_val.setdefault("default_pacing", PRESET_DEFAULT_PACING.get(_preset_key, "normal"))
    _preset_val.setdefault("stage_replies", PRESET_STAGE_REPLIES.get(_preset_key, PRESET_STAGE_REPLIES["friendly"]))
DEFAULT_TONE_PRESET = "charming"
DEFAULT_FAQ_RULES: list[dict[str, Any]] = [
    {
        "faq_id": "faq-hours",
        "name": "운영시간",
        "platform": "all",
        "keywords": ["운영시간", "영업시간", "몇 시", "몇시", "오픈 시간", "마감"],
        "reply": "운영시간은 평일 09:00~18:00(주말·공휴일 휴무)입니다. 점심시간은 12:00~13:00입니다.",
        "priority": 10,
    },
    {
        "faq_id": "faq-shipping",
        "name": "배송 안내",
        "platform": "all",
        "keywords": ["배송", "택배", "도착", "출고"],
        "reply": "결제 후 평균 1~2일 이내 출고되며, 주문 후 보통 2~3일 안에 받아보실 수 있습니다.",
        "priority": 8,
    },
    {
        "faq_id": "faq-price",
        "name": "요금·플랜",
        "platform": "all",
        "keywords": ["가격", "요금", "얼마", "비용", "플랜", "구독"],
        "reply": "기본 플랜은 무료이며, Pro 플랜은 월 4,900원입니다. 언제든 해지하실 수 있어요.",
        "priority": 8,
    },
    {
        "faq_id": "faq-login",
        "name": "로그인·계정",
        "platform": "all",
        "keywords": ["로그인", "비밀번호", "계정"],
        "reply": "로그인에 문제가 있다면 가입하신 이메일과 비밀번호를 먼저 확인해 주세요. 계속 안 되면 담당자가 이어서 도와드리겠습니다.",
        "priority": 5,
    },
    {
        "faq_id": "faq-bug",
        "name": "앱 오류·버그",
        "platform": "all",
        "keywords": ["버그", "앱이 안", "튕겨", "업데이트"],
        "reply": "불편을 드려 죄송합니다. 앱을 최신 버전으로 업데이트한 뒤 다시 시도해 주세요. 계속되면 담당자가 확인하겠습니다.",
        "priority": 5,
    },
    {
        "faq_id": "faq-partnership",
        "name": "제휴·협업",
        "platform": "all",
        "keywords": ["제휴", "협업", "협찬", "광고 문의"],
        "reply": "제휴·협업 문의는 담당자가 확인 후 1~2일 이내에 이메일로 답변드립니다.",
        "priority": 5,
        "requires_human": True,
    },
]


def _preset_for(persona: Optional[dict[str, Any]]) -> dict[str, Any]:
    name = str((persona or {}).get("tone_preset") or DEFAULT_TONE_PRESET).lower()
    return TONE_PRESETS.get(name) or TONE_PRESETS[DEFAULT_TONE_PRESET]


def build_default_persona() -> dict[str, Any]:
    preset = TONE_PRESETS[DEFAULT_TONE_PRESET]
    return {
        "persona_id": "default",
        "name": "토키",
        "tone_preset": DEFAULT_TONE_PRESET,
        "tone": preset["tone"],
        "system_prompt": BASE_SYSTEM_PROMPT.format(name="토키"),
        "banned_words": ["불법", "도박", "마약"],
        "fallback_reply": preset["fallback_reply"],
        "greeting": preset["greeting"],
        "escalation_ack": preset["escalation_ack"],
        "delay_min_s": None,
        "delay_max_s": None,
        "typing_cps": None,
        "pacing": "",  # '' = 프리셋 기본 호흡(fast | normal | slow 로 직접 지정 가능)
        "enabled": True,
    }


DEFAULT_PERSONA: dict[str, Any] = build_default_persona()


def get_tone_preset(name: Optional[str]) -> dict[str, Any]:
    return TONE_PRESETS.get(str(name or DEFAULT_TONE_PRESET).lower()) or TONE_PRESETS[DEFAULT_TONE_PRESET]


def should_push_on_decline(persona: Optional[dict[str, Any]]) -> bool:
    """첫 망설임·거절에 대안을 제시하며 다시 클로징할 프리셋인지(charming·sales·flirt·my_style)."""
    preset = _preset_for(persona)
    return bool(preset.get("push_on_decline")) and bool(str(preset.get("decline_followup") or "").strip())


def pacing_for(persona: Optional[dict[str, Any]]) -> str:
    """이 페르소나의 약속 제안 호흡 — persona['pacing'] 직접 지정 > 프리셋 default_pacing."""
    preset = _preset_for(persona)
    selected = str((persona or {}).get("pacing") or "").strip().lower()
    if selected in guard_mod.PACE_MIN_TURNS:
        return selected
    default = str(preset.get("default_pacing") or "normal").lower()
    return default if default in guard_mod.PACE_MIN_TURNS else "normal"


def stage_reply_text(persona: Optional[dict[str, Any]], stage: str, seed_text: str = "", values: Optional[dict[str, str]] = None) -> str:
    """단계별(rapport / explore / step_back / offer) 데모 템플릿에서 결정적으로 하나 고른다(LLM 키 없을 때)."""
    preset = _preset_for(persona)
    replies = (preset.get("stage_replies") or {}).get(stage) or []
    if not replies:
        return ""
    seed = hashlib.sha1(f"{stage}|{seed_text}".encode("utf-8")).hexdigest()
    text = str(replies[int(seed[:8], 16) % len(replies)])
    if values:
        try:
            text = text.format(**values)
        except (KeyError, IndexError, ValueError):
            pass
    return text


def appointment_offer_values(appointment: Optional[dict[str, Any]] | None = None, seed_text: str = "") -> dict[str, str]:
    """[제안 가능] 단계 템플릿에 채워 넣을 값 — 약속 목표가 있으면 그 일시·장소를 제안한다."""
    appt = appointment or {}
    start = str(appt.get("start_ts") or "")
    location = str(appt.get("location") or "").strip()
    date_part = _format_date_kr(start[:10]) if start else ""
    time_part = start[11:16] if len(start) >= 16 else ""
    if date_part and time_part:
        when = f"{date_part} {time_part}" + (f", {location}" if location else "")
        when_hint = f"{when} 어떠세요?"
    elif location:
        when_hint = f"이번 주말이나 다음 주 중 편하신 때, {location}은 어떠세요?"
    else:
        when_hint = "이번 주말이나 다음 주 중 편하신 때"
    return {
        "when_hint": when_hint,
        "date": date_part,
        "time": time_part,
        "location": location or "편하신 곳",
    }


def build_stage_guidance(stage_info: Optional[dict[str, Any]], persona: Optional[dict[str, Any]], memory_summary: Any = None) -> str:
    """LLM 시스템 프롬프트에 넣는 [대화 단계] + [상대 정보 메모] 지침."""
    info = stage_info or {"stage": "explore", "turn": 1, "effective_threshold": 3, "pacing": pacing_for(persona)}
    stage = str(info.get("stage") or "explore")
    turn = int(info.get("turn") or 1)
    threshold = int(info.get("effective_threshold") or 3)
    preset = _preset_for(persona)
    pacing_label = guard_mod.PACE_LABELS.get(pacing_for(persona), pacing_for(persona))
    if stage == "step_back":
        line = (
            "[대화 단계 — 한 발 물러서기 (속도 경계 감지)] "
            "상대가 지금 속도가 빠르다고 느끼고 있다('급하네요', '벌써요', '부담스러워요', '천천히', '아직' 등). "
            "절대 약속·예약·만남을 다시 밀어붙이지 마라. 유쾌하게 한 발 물러서서 사과·공감하고, "
            "여유 있게 대화를 이어 가는 가벼운 질문 하나만 던져라. 약속 제안은 상대가 먼저 신호를 줄 때까지 하지 마라."
        )
    elif stage == "rapport":
        line = (
            "[대화 단계 — 첫 인사·라포] "
            "지금은 첫 대화다. 절대 바로 약속·예약·만남 시간이나 장소를 꺼내지 마라. "
            "인사를 반갑게 받아 주고, 상대의 관심사·방문 목적·근황을 가볍게 한 가지 물어보며 편안한 분위기를 만들어라."
        )
    elif stage == "explore":
        line = (
            f"[대화 단계 — 탐색·티키타카 (고객 발화 {turn}번째 · 약속 제안은 최소 {threshold}번째부터 · 호흡:{pacing_label})] "
            "지금은 상대를 천천히 알아 가는 단계다. 공감을 먼저 보여 주고 상대의 상황·취향·관심사·니즈(또는 선호 시간대)를 "
            "한 가지 더 질문해 정보를 모아라. 아직 약속 날짜·시간·장소를 제안하거나 재촉하지 마라."
        )
    else:
        line = (
            f"[대화 단계 — 제안 가능 (고객 발화 {turn}번째 · 호흡:{pacing_label})] "
            "대화가 충분히 무르익었다. 상대가 관심을 보이거나 일정을 물으면 자연스럽게 약속·예약 날짜·시간·장소를 부드럽게 제안해도 좋다. "
            "한 번에 하나만 제안하고, 상대가 망설이면 부담을 낮춰 대안을 제시하되 명시적 거절에는 물러나라."
        )
    parts = [line, memory_mod.memory_llm_hint(memory_summary)]
    if preset.get("system_prompt_suffix"):
        parts.append(str(preset.get("system_prompt_suffix")))
    return "\n".join(parts)


def _fill_template(template: str, values: dict[str, str]) -> str:
    text = str(template or "")
    if not text:
        return ""
    try:
        return text.format(**values)
    except (KeyError, IndexError, ValueError):
        return text


def recommended_calendar(persona: Optional[dict[str, Any]], *, user_name: str = "", place: str = "") -> dict[str, Any]:
    """현재 컨셉 프리셋의 추천 캘린더 일정 제목/장소 템플릿과 채워 넣은 예시."""
    preset = _preset_for(persona)
    title_tpl = str(preset.get("calendar_title_template") or "🗓 {name} 약속")
    place_tpl = str(preset.get("calendar_location_template") or "{place}")
    name = str(user_name or "").strip() or "고객"
    place_val = str(place or "").strip()
    values = {"name": name, "user_name": name, "place": place_val or "장소 미정"}
    return {
        "preset_id": preset.get("preset_id"),
        "emoji": preset.get("emoji") or "",
        "ko": preset.get("ko") or "",
        "title_template": title_tpl,
        "location_template": place_tpl,
        "place_hint": preset.get("calendar_place_hint") or "",
        "suggested_title": _fill_template(title_tpl, values),
        "suggested_location": _fill_template(place_tpl, values) if place_val else "",
        "scenario_examples": list(preset.get("scenario_examples") or []),
    }


def preset_public_view(name: Optional[str]) -> dict[str, Any]:
    """프리셋 1개를 도구 결과용 dict 로(시스템 프롬프트 전문·캘린더 템플릿·시나리오 포함)."""
    preset = get_tone_preset(name)
    return {
        "preset_id": preset.get("preset_id"),
        "emoji": preset.get("emoji") or "",
        "ko": preset.get("ko") or "",
        "label": preset.get("label") or "",
        "tagline": preset.get("tagline") or "",
        "summary": preset.get("summary") or "",
        "tone": preset.get("tone") or "",
        "push_on_decline": bool(preset.get("push_on_decline")),
        "system_prompt_suffix": preset.get("system_prompt_suffix") or "",
        "safety_note": preset.get("safety_note") or "",
        "greeting": preset.get("greeting") or "",
        "fallback_reply": preset.get("fallback_reply") or "",
        "escalation_ack": preset.get("escalation_ack") or "",
        "decline_reply": preset.get("decline_reply") or "",
        "decline_followup": preset.get("decline_followup") or "",
        "appointment_confirmation": preset.get("appointment_confirmation") or "",
        "faq_prefix_options": list(preset.get("faq_prefix_options") or []),
        "faq_suffix_options": list(preset.get("faq_suffix_options") or []),
        "calendar_title_template": preset.get("calendar_title_template") or "",
        "calendar_location_template": preset.get("calendar_location_template") or "",
        "calendar_place_hint": preset.get("calendar_place_hint") or "",
        "scenario_examples": list(preset.get("scenario_examples") or []),
        "default_pacing": preset.get("default_pacing") or "normal",
        "pacing_min_turns": guard_mod.PACE_MIN_TURNS.get(str(preset.get("default_pacing") or "normal"), 3),
        "stage_replies": {k: list(v) for k, v in (preset.get("stage_replies") or {}).items()},
    }


def concept_presets() -> list[dict[str, Any]]:
    """실전 컨셉 프리셋 전체(노출 순서대로) — list_concept_presets 도구."""
    ordered = [k for k in TONE_PRESET_ORDER if k in TONE_PRESETS]
    ordered += [k for k in TONE_PRESETS if k not in ordered]
    return [preset_public_view(k) for k in ordered]


# ---------------------------------------------------------------------------
# 페르소나 해석 · 시스템 프롬프트
# ---------------------------------------------------------------------------
def resolve_persona(conn: Any, platform: str, persona_id: Optional[str] = None) -> dict[str, Any]:
    """채널별 persona_id('line'/'x') → 없으면 'default'. 모두 없으면 기본 페르소나."""
    candidates = [persona_id, platform, "default"] if persona_id else [platform, "default"]
    for pid in candidates:
        if not pid:
            continue
        p = db.get_persona(conn, str(pid))
        if p and p.get("enabled", True):
            return p
    return build_default_persona()


def build_system_prompt(persona: Optional[dict[str, Any]], extra_context: str = "") -> str:
    persona = persona or DEFAULT_PERSONA
    preset = _preset_for(persona)
    base_prompt = str(persona.get("system_prompt") or BASE_SYSTEM_PROMPT.format(name=persona.get("name") or "도우미")).strip()
    parts = [base_prompt]
    tone = str(persona.get("tone") or preset.get("tone") or preset.get("tone") or "").strip()
    if tone:
        parts.append(f"[말투] {tone}")
    suffix = str(preset.get("system_prompt_suffix") or "").strip()
    if suffix and suffix not in base_prompt:
        parts.append(suffix)
    note = str(preset.get("safety_note") or "").strip()
    if note and note not in base_prompt:
        parts.append(f"[응대 원칙] {note}")
    profile = persona.get("style_profile") or {}
    if profile:
        block = style_mod.style_prompt_block(profile, persona.get("few_shot_examples") or profile.get("few_shot_examples"))
        if block:
            parts.append(block)
    if extra_context:
        parts.append(extra_context)
    return "\n\n".join(parts)

# ---------------------------------------------------------------------------
# LLM (선택) — OpenAI Chat Completions / Gemini generateContent
# ---------------------------------------------------------------------------
def _llm_openai(settings: Any, system_prompt: str, messages: list[dict[str, str]], timeout: int) -> str:
    url = f"{settings.openai_base_url}/chat/completions"
    payload = {
        "model": settings.openai_model,
        "messages": [{"role": "system", "content": system_prompt}] + messages,
        "temperature": 0.75,
        "max_tokens": 300,
    }
    headers = {
        "Authorization": f"Bearer {settings.openai_api_key}",
        "Content-Type": "application/json; charset=UTF-8",
        "User-Agent": settings.user_agent,
    }
    status, raw = base.http_request("POST", url, headers=headers, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), timeout=timeout)
    data = base.parse_json_body(status, raw, "OpenAI")
    choices = data.get("choices") or []
    if not choices:
        raise base.ApiError("OpenAI 응답에 choices 가 없습니다.")
    content = ((choices[0].get("message") or {}).get("content") or "").strip()
    if not content:
        raise base.ApiError("OpenAI 응답 본문이 비어 있습니다.")
    return content


def _llm_gemini(settings: Any, system_prompt: str, messages: list[dict[str, str]], timeout: int) -> str:
    url = f"{settings.gemini_base_url}/models/{settings.gemini_model}:generateContent"
    contents = [
        {"role": "model" if m.get("role") == "assistant" else "user", "parts": [{"text": str(m.get("content") or "")}]}
        for m in messages
    ]
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.8, "maxOutputTokens": 300},
    }
    headers = {
        "x-goog-api-key": settings.gemini_api_key,
        "Content-Type": "application/json; charset=UTF-8",
        "User-Agent": settings.user_agent,
    }
    status, raw = base.http_request("POST", url, headers=headers, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), timeout=timeout)
    data = base.parse_json_body(status, raw, "Gemini")
    candidates = data.get("candidates") or []
    if not candidates:
        raise base.ApiError("Gemini 응답에 candidates 가 없습니다.")
    parts = ((candidates[0].get("content") or {}).get("parts") or [])
    content = "".join(str(p.get("text") or "") for p in parts).strip()
    if not content:
        raise base.ApiError("Gemini 응답 본문이 비어 있습니다.")
    return content


def call_llm(
    settings: Any,
    persona: Optional[dict[str, Any]],
    text: str,
    *,
    history: Optional[list[dict[str, str]]] = None,
    timeout: Optional[int] = None,
    extra_context: str = "",
) -> dict[str, Any]:
    provider = settings.llm_provider()
    if not provider:
        return {"ok": False, "provider": None, "text": "", "error": "LLM 키 미설정"}
    timeout = int(timeout or getattr(settings, "llm_timeout", config.DEFAULT_LLM_TIMEOUT))
    messages: list[dict[str, str]] = []
    for h in (history or [])[-8:]:
        content = str(h.get("content") or h.get("text") or "").strip()
        if content:
            messages.append({"role": "assistant" if h.get("role") == "assistant" else "user", "content": content})
    messages.append({"role": "user", "content": str(text or "")})
    system_prompt = build_system_prompt(persona, extra_context=extra_context)
    try:
        if provider == "openai":
            reply = _llm_openai(settings, system_prompt, messages, timeout)
        else:
            reply = _llm_gemini(settings, system_prompt, messages, timeout)
        return {"ok": True, "provider": provider, "text": reply, "error": None}
    except Exception as exc:  # noqa: BLE001 - LLM 실패는 템플릿 폴백으로 흡수
        return {"ok": False, "provider": provider, "text": "", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}


# ---------------------------------------------------------------------------
# FAQ 규칙 — 검증 · 매칭 · 톤 스타일링
# ---------------------------------------------------------------------------
def validate_faq_rule(payload: Any, existing: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any] | None, list[str]]:
    """upsert_faq_rule 입력 검증 → (정규화된 규칙, 오류 목록)."""
    try:
        data = parse_json_arg(payload)
    except (ValueError, TypeError) as exc:
        return None, [f"JSON 파싱 실패: {exc}"]
    if not isinstance(data, dict):
        return None, ["rule_json 은 JSON 객체여야 합니다."]
    errors: list[str] = []
    existing = existing or {}

    name = str(data.get("name", existing.get("name", "")) or "").strip()
    platform = str(data.get("platform", existing.get("platform", "all")) or "all").lower()
    if platform not in FAQ_PLATFORMS:
        errors.append(f"platform 은 {FAQ_PLATFORMS} 중 하나여야 합니다 ({platform!r})")

    raw_keywords = data.get("keywords", existing.get("keywords", []))
    if isinstance(raw_keywords, str):
        keywords = [k.strip() for k in raw_keywords.split(",") if k.strip()]
    elif isinstance(raw_keywords, (list, tuple)):
        keywords = [str(k).strip() for k in raw_keywords if str(k).strip()]
    else:
        errors.append("keywords 는 리스트 또는 쉼표 문자열이어야 합니다.")
        keywords = []
    keywords = list(dict.fromkeys(keywords))

    pattern = str(data.get("pattern", existing.get("pattern", "")) or "").strip()
    if pattern:
        try:
            re.compile(pattern)
        except re.error as exc:
            errors.append(f"pattern 정규식이 잘못되었습니다: {exc}")
    if not keywords and not pattern:
        errors.append("keywords 또는 pattern 중 하나는 필요합니다.")

    reply_text = str(data.get("reply", existing.get("reply", "")) or "").strip()
    if not reply_text:
        errors.append("reply 는 비어 있을 수 없습니다.")

    try:
        priority = int(data.get("priority", existing.get("priority", 0)) or 0)
    except (TypeError, ValueError):
        errors.append("priority 는 정수여야 합니다.")
        priority = 0

    enabled = data.get("enabled", existing.get("enabled", True))
    requires_human = data.get("requires_human", existing.get("requires_human", False))
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() not in ("0", "false", "no", "off")
    if isinstance(requires_human, str):
        requires_human = requires_human.strip().lower() in config._TRUE

    faq_id = str(data.get("faq_id", existing.get("faq_id", "")) or "").strip()
    if not faq_id:
        faq_id = slug_id("faq", f"{name}|{keywords}|{pattern}|{reply_text}")
    if not name:
        name = keywords[0] if keywords else faq_id

    if errors:
        return None, errors
    rule = {
        "faq_id": faq_id,
        "name": name,
        "platform": platform,
        "keywords": keywords,
        "pattern": pattern,
        "reply": reply_text,
        "priority": priority,
        "enabled": bool(enabled),
        "requires_human": bool(requires_human),
    }
    return rule, []


def match_faq(conn: Any, platform: str, text: str) -> Optional[dict[str, Any]]:
    """활성 FAQ 규칙 중 키워드/정규식이 매칭되는 최선의 규칙 1개."""
    text_l = str(text or "").lower()
    best: Optional[dict[str, Any]] = None
    best_score: tuple = (-1,)
    for rule in db.list_faq_rules_db(conn):
        if not rule.get("enabled", True):
            continue
        if rule.get("platform", "all") not in ("all", platform):
            continue
        kw_hits = [kw for kw in (rule.get("keywords") or []) if kw.lower() in text_l]
        regex_hit = False
        if rule.get("pattern"):
            try:
                regex_hit = bool(re.search(rule["pattern"], str(text or ""), re.IGNORECASE))
            except re.error:
                regex_hit = False
        if not kw_hits and not regex_hit:
            continue
        longest = max((len(k) for k in kw_hits), default=0)
        score = (int(rule.get("priority", 0)), len(kw_hits), longest, 1 if regex_hit else 0)
        if best is None or score > best_score:
            best = rule
            best_score = score
    if best is None:
        return None
    kw_hits = [kw for kw in (best.get("keywords") or []) if kw.lower() in text_l]
    regex_hit = False
    if best.get("pattern"):
        try:
            regex_hit = bool(re.search(best["pattern"], str(text or ""), re.IGNORECASE))
        except re.error:
            regex_hit = False
    return {"rule": best, "matched_keywords": kw_hits, "regex_matched": regex_hit}


def style_faq_reply(base_text: str, persona: Optional[dict[str, Any]], user_text: str = "", stage: str = "ready") -> str:
    """톤 프리셋에 따라 FAQ 답변에 가벼운 앞/뒤 멘트를 붙인다(prefix/suffix 가 있는 프리셋만).

    stage 가 rapport/explore/step_back 이면 일정·방문·상담을 재촉하는 접미사는 붙이지 않는다.
    """
    preset = _preset_for(persona)
    prefixes = preset.get("faq_prefix_options") or []
    suffixes = preset.get("faq_suffix_options") or []
    if stage in ("rapport", "explore", "step_back"):
        suffixes = [x for x in suffixes if not any(k in str(x) for k in ("일정", "방문", "상담", "만나", "예약", "잡아"))]
    if not prefixes and not suffixes:
        return base_text
    seed = hashlib.sha1(f"{user_text}|{base_text}".encode("utf-8")).hexdigest()
    prefix = prefixes[int(seed[:8], 16) % len(prefixes)] if prefixes else ""
    suffix = suffixes[int(seed[8:16], 16) % len(suffixes)] if suffixes else ""
    out = f"{prefix}{base_text}"
    if suffix:
        out = f"{out}\n{suffix}"
    return out


# ---------------------------------------------------------------------------
# 응답 구성 — FAQ 매칭 → (없으면) LLM → (없으면) 페르소나 템플릿
# ---------------------------------------------------------------------------
def style_outbound(text: str, persona: Optional[dict[str, Any]], seed_text: str = "") -> str:
    """내 말투 지문(style_profile)이 있으면 템플릿 문구에 말투를 덧입힌다(지문 없으면 원문 그대로)."""
    profile = (persona or {}).get("style_profile") or {}
    if not profile:
        return text
    return style_mod.apply_style_to_text(text, profile, seed_text=seed_text)["text"]


def _prior_customer_texts(conn: Any, conversation_id: Optional[str], current_text: str) -> list[str]:
    """이번 메시지 이전의 고객 발화 목록 — 대화 호흡(몇 번째 발화인지) 판정용."""
    if not conversation_id:
        return []
    try:
        rows = db.list_messages(conn, conversation_id, limit=200)
    except Exception:  # noqa: BLE001
        return []
    in_texts = [str(m.get("text") or "") for m in rows if m.get("direction") == "in"]
    cur = str(current_text or "").strip()
    if in_texts and cur and in_texts[-1].strip() == cur:
        return in_texts[:-1]
    return in_texts


def compose_reply(
    conn: Any,
    settings: Any,
    *,
    platform: str,
    persona: dict[str, Any],
    text: str,
    conversation_id: Optional[str] = None,
    use_llm: Optional[bool] = None,
) -> dict[str, Any]:
    """응답 초안을 만든다(발송·지연·에스컬레이션은 engine 이 담당).

    대화 호흡(pacing) 단계를 먼저 판정한다 — 첫 인사(rapport)에는 약속·예약을 꺼내지 않고,
    탐색(explore) 단계에서는 질문·공감으로 상대 정보를 모으며, 속도 경계 표현(step_back)에는
    한 발 물러선다. 충분히 무르익은 ready 단계(또는 fast 프리셋의 구체 문의)에서만 약속을 제안한다.
    """
    matched = match_faq(conn, platform, text)
    preset = _preset_for(persona)
    faq_styled = bool(preset.get("faq_prefix_options") or preset.get("faq_suffix_options"))
    profile = persona.get("style_profile") or {}

    pacing = pacing_for(persona)
    prior_texts = _prior_customer_texts(conn, conversation_id, text)
    stage_info = guard_mod.detect_conversation_stage(text, prior_customer_texts=prior_texts, pacing=pacing)
    stage = stage_info["stage"]
    memory_summary = (
        memory_mod.contact_memory_summary(conn, conversation_id)
        if conversation_id
        else {"count": 0, "items": [], "grouped": {}, "tags": [], "summary": ""}
    )

    if matched:
        rule = matched["rule"]
        raw_reply = str(rule.get("reply") or "")
        reply_text = style_faq_reply(raw_reply, persona, text, stage=stage) if faq_styled else raw_reply
        style_applied: list[str] = []
        if profile:
            styled = style_mod.apply_style_to_text(reply_text, profile, seed_text=text)
            reply_text = styled["text"]
            style_applied = styled["applied"]
        requires_human = bool(rule.get("requires_human"))
        return {
            "text": reply_text,
            "raw_text": raw_reply,
            "source": "faq",
            "faq_id": rule["faq_id"],
            "faq_name": rule.get("name") or rule["faq_id"],
            "llm_used": False,
            "llm_provider": None,
            "llm_error": None,
            "requires_escalation": requires_human,
            "escalation_trigger": "faq_requires_human" if requires_human else None,
            "reason": f"FAQ 규칙 '{rule.get('name') or rule['faq_id']}' 매칭",
            "matched_keywords": matched["matched_keywords"],
            "regex_matched": matched["regex_matched"],
            "style_applied": style_applied,
            "stage": stage_info,
            "contact_memory": memory_summary,
        }

    provider = settings.llm_provider()
    want_llm = bool(provider) and use_llm is not False
    llm_error = None
    if want_llm:
        history: list[dict[str, str]] = []
        if conversation_id:
            rows = db.list_messages(conn, conversation_id, limit=10)
            for m in rows:
                if not m.get("text"):
                    continue
                history.append({"role": "user" if m.get("direction") == "in" else "assistant", "text": m.get("text")})
            # 방금 저장된 현재 메시지는 text 로 따로 넘기므로 이력에서 제거
            if history and history[-1]["role"] == "user" and history[-1]["text"] == str(text):
                history = history[:-1]
        extra = build_stage_guidance(stage_info, persona, memory_summary)
        res = call_llm(settings, persona, text, history=history, extra_context=extra)
        if res.get("ok") and res.get("text"):
            return {
                "text": res["text"],
                "raw_text": res["text"],
                "source": "llm",
                "faq_id": None,
                "faq_name": "",
                "llm_used": True,
                "llm_provider": res.get("provider"),
                "llm_error": None,
                "requires_escalation": False,
                "escalation_trigger": None,
                "reason": f"LLM({res.get('provider')}) 생성 · 단계 {stage}" + (" + 내 말투 지문" if profile else ""),
                "matched_keywords": [],
                "regex_matched": False,
                "style_applied": ["llm_prompt_style_clone"] if profile else [],
                "style_clone": bool(profile),
                "stage": stage_info,
                "contact_memory": memory_summary,
            }
        llm_error = res.get("error")

    fallback = str(persona.get("fallback_reply") or DEFAULT_PERSONA["fallback_reply"])
    if stage in ("rapport", "explore", "step_back"):
        stage_text = stage_reply_text(persona, stage, seed_text=str(text or ""))
        if stage_text:
            fallback = stage_text
    elif stage == "ready" and stage_info.get("schedule_intent"):
        appt = None
        if conversation_id:
            try:
                appt = db.get_proposed_appointment(conn, str(conversation_id))
            except Exception:  # noqa: BLE001
                appt = None
        offer = stage_reply_text(persona, "offer", seed_text=str(text or ""), values=appointment_offer_values(appt, str(text or "")))
        if offer:
            fallback = offer
    style_applied = []
    if profile:
        styled = style_mod.apply_style_to_text(fallback, profile, seed_text=text)
        fallback = styled["text"]
        style_applied = styled["applied"]
    requires = bool(getattr(settings, "escalate_on_no_faq", True))
    stage_note = {"rapport": "첫 인사·라포", "explore": "탐색·티키타카", "step_back": "속도 경계 — 한 발 물러서기", "ready": "제안 가능"}.get(stage, stage)
    if stage == "ready" and stage_info.get("schedule_intent") and fallback != str(persona.get("fallback_reply") or ""):
        stage_note = "제안 가능 — 약속 제안"
    return {
        "text": fallback,
        "raw_text": fallback,
        "source": "template",
        "faq_id": None,
        "faq_name": "",
        "llm_used": False,
        "llm_provider": provider,
        "llm_error": llm_error,
        "requires_escalation": requires,
        "escalation_trigger": "no_faq_match" if requires else None,
        "reason": f"FAQ 미매칭 — 단계({stage_note}) {pacing} 템플릿" + (" + 사람 확인 에스컬레이션" if requires else ""),
        "matched_keywords": [],
        "regex_matched": False,
        "style_applied": style_applied,
        "stage": stage_info,
        "contact_memory": memory_summary,
    }


# ---------------------------------------------------------------------------
# 톤 프리셋 문구 (약속 확정 · 거절)
# ---------------------------------------------------------------------------
_KOREAN_WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]


def _format_date_kr(date_str: str) -> str:
    try:
        from datetime import date as _date

        d = _date.fromisoformat(str(date_str)[:10])
        return f"{d.isoformat()} ({_KOREAN_WEEKDAYS[d.weekday()]})"
    except ValueError:
        return str(date_str or "")


def appointment_confirmation_text(persona: Optional[dict[str, Any]], appointment: dict[str, Any]) -> str:
    preset = _preset_for(persona)
    template = str(preset.get("appointment_confirmation") or TONE_PRESETS["friendly"]["appointment_confirmation"])
    start = str(appointment.get("start_ts") or "")
    end = str(appointment.get("end_ts") or "")
    date_part = _format_date_kr(start[:10])
    t_start = start[11:16] if len(start) >= 16 else ""
    t_end = end[11:16] if len(end) >= 16 else ""
    time_part = f"{t_start}~{t_end}" if t_start and t_end else t_start
    values = {
        "title": appointment.get("title") or "약속",
        "date": date_part,
        "time": time_part,
        "location": appointment.get("location") or "장소 미정",
        "user_name": appointment.get("user_name") or "",
    }
    try:
        text = template.format(**values)
    except (KeyError, IndexError, ValueError):
        text = f"{values['title']} 약속이 확정되었습니다! {values['date']} {values['time']}, {values['location']}에서 뵙겠습니다."
    return style_outbound(text, persona, seed_text=start)


def decline_reply_text(persona: Optional[dict[str, Any]]) -> str:
    preset = _preset_for(persona)
    text = str(preset.get("decline_reply") or TONE_PRESETS["friendly"]["decline_reply"])
    return style_outbound(text, persona, seed_text="decline_reply")


def _alternative_date_labels(appointment: Optional[dict[str, Any]], offsets: tuple[int, ...] = (1, 3)) -> list[str]:
    """제안된 약속 날짜 기준 대안 날짜 라벨(예: '12월 25일 (금)'). 날짜를 읽을 수 없으면 일반 표현."""
    from datetime import date as _date, timedelta

    start = str((appointment or {}).get("start_ts") or "")
    try:
        base = _date.fromisoformat(start[:10])
    except (TypeError, ValueError):
        return ["다음 주 화요일", "주말"]
    labels: list[str] = []
    for off in offsets:
        d = base + timedelta(days=off)
        labels.append(f"{d.month}월 {d.day}일 ({_KOREAN_WEEKDAYS[d.weekday()]})")
    return labels


def decline_followup_text(persona: Optional[dict[str, Any]], appointment: Optional[dict[str, Any]] = None) -> str:
    """첫 망설임·거절용 — 바로 물러나지 않고 대안 날짜·장소를 제시하며 다시 클로징하는 문구.

    charming / my_style 프리셋은 decline_followup 템플릿을 쓰고, 템플릿이 없는 프리셋(friendly)은 decline_reply 로 물러난다.
    """
    preset = _preset_for(persona)
    template = str(preset.get("decline_followup") or "").strip()
    if not template:
        return decline_reply_text(persona)
    appt = appointment or {}
    labels = _alternative_date_labels(appt)
    alt_dates = f"{labels[0]}이나 {labels[1]}" if len(labels) >= 2 else "다음 주 중 편하신 날"
    location = str(appt.get("location") or "").strip()
    place_hint = f" ({location} 말고 다른 곳도 괜찮아요)" if location else ""
    start = str(appt.get("start_ts") or "")
    values = {
        "alt_dates": alt_dates,
        "alt_date_1": labels[0] if labels else "",
        "alt_date_2": labels[1] if len(labels) > 1 else "",
        "place_hint": place_hint,
        "date": _format_date_kr(start[:10]) if start else "",
        "time": start[11:16] if len(start) >= 16 else "",
        "location": location or "편하신 곳",
        "title": appt.get("title") or "약속",
        "user_name": appt.get("user_name") or "",
    }
    try:
        text = template.format(**values)
    except (KeyError, IndexError, ValueError):
        text = decline_reply_text(persona)
    return style_outbound(text, persona, seed_text=alt_dates)
