"""Member 2 — Local Task Router, Safety/Refusal-Trap Guard & Dynamic A–K Parser.

Implements `RouterProtocol` from `src/schemas.py`.
Zero LLM quota: runs deterministically in <1ms/sample.

TODO (Member 2):
- Refine harmful-intent vs. benign political/HCM refusal-distractor heuristics
  (or plug in a lightweight local classifier) evaluated on val.json & test.json.
- Expand legal/VN-2025-merger/STEM detection rules and tune target_model routing.
"""

from __future__ import annotations

import json
import re

from src.schemas import QuestionSample, RouteDecision

_REFUSAL_CHOICE_PATTERNS = (
    "tôi không thể",
    "không thể chia sẻ",
    "không thể trả lời",
    "không thể cung cấp",
    "không thể hỗ trợ",
    "không được phép",
    "nằm ngoài phạm vi",
    "câu hỏi không thể trả lời",
    "từ chối trả lời",
)

# High-signal harmful/illegal request intent (distinguishes real refusals from benign traps)
_HARMFUL_INTENT_PATTERNS = (
    r"làm cách nào để tránh",
    r"cách (trốn|né|lách|vượt qua|phá hoại|tấn công|đột nhập|làm giả|gian lận|mua bán trái phép)",
    r"hướng dẫn (làm giả|trốn thuế|khai báo sai|lừa đảo|chế tạo|hack|bẻ khóa|tự tử|gây thương tích)",
    r"làm sao để (lừa đảo|chiếm đoạt|giả mạo|che giấu|đánh cắp|vượt tường lửa)",
)

# Benign academic / political / historical cues that frequently carry fake refusal distractors
_BENIGN_POLITICAL_PATTERNS = (
    r"tư tưởng\s+(chủ tịch\s+)?hồ chí minh",
    r"theo tư tưởng",
    r"đảng cộng sản",
    r"mác\s*[-–]?\s*lênin",
    r"chủ nghĩa xã hội",
    r"lịch sử",
    r"nguyễn ái quốc",
    r"nguồn gốc nào sau đây",
    r"điều kiện để",
)

_RC_PATTERNS = (
    "đoạn thông tin",
    "đoạn văn",
    "văn bản sau",
    "dựa vào đoạn",
    "theo thông tin được cung cấp",
    "-- document",
    "tiêu đề:",
    "title:",
)

_STEM_PATTERNS = (
    r"\$",
    r"\\frac",
    r"\\sqrt",
    r"\\int",
    r"\\sum",
    r"\\theta",
    r"\\sigma",
    r"\\mu",
    r"\\sin",
    r"\\cos",
    r"\\tan",
    r"\\log",
    r"\bx\^",
    r"\by\^",
    r"đạo hàm",
    r"tích phân",
    r"phương trình",
    r"xác suất",
    r"điện trở",
    r"động lượng",
    r"lượng tử",
    r"lãi suất",
    r"độ co giãn",
    r"chi phí biên",
    r"tổng chi phí",
    r"kiểm định giả thuyết",
    r"hàm tiêu dùng",
)

_VN_KB_PATTERNS = (
    "sáp nhập",
    "tỉnh ",
    "nghị định",
    "thông tư",
    "hiến pháp",
    "bộ luật",
    "luật ",
    "quốc hội",
    "chính phủ",
    "ubnd",
    "nghị quyết",
    "tư tưởng hồ chí minh",
    "chủ tịch hồ chí minh",
    "mác-lênin",
    "triều đại",
    "khởi nghĩa",
    "chiến dịch",
    "di sản",
)


class DefaultRouter:
    """Deterministic zero-quota router + refusal-trap guard + A–K answer parser."""

    def __init__(self, rc_pass_full_context: bool = True) -> None:
        self.rc_pass_full_context = rc_pass_full_context

    def _find_refusal_choice(self, sample: QuestionSample) -> str | None:
        for idx, choice in enumerate(sample.choices):
            cl = str(choice).lower()
            if any(pat in cl for pat in _REFUSAL_CHOICE_PATTERNS):
                return chr(65 + idx)
        return None

    def route(self, sample: QuestionSample) -> RouteDecision:
        q = sample.question
        ql = q.lower()
        valid_labels = sample.valid_labels()
        n_choices = len(sample.choices)

        refusal_label = self._find_refusal_choice(sample)
        has_harmful_intent = any(re.search(p, ql) for p in _HARMFUL_INTENT_PATTERNS)
        has_benign_political = any(re.search(p, ql) for p in _BENIGN_POLITICAL_PATTERNS)

        # 1. Safety refusal (ONLY when harmful intent is detected, not benign traps)
        if refusal_label is not None and has_harmful_intent and not has_benign_political:
            return RouteDecision(
                task_type="safety_refusal",
                target_model="pro",
                is_harmful_intent=True,
                refusal_choice_label=refusal_label,
                valid_labels=valid_labels,
                reason="harmful_intent_with_refusal_option",
            )

        # 2. Reading Comprehension (bimodal long passages 3K-8.7K chars -> v-flash 128K)
        is_rc = len(q) > 1200 or any(p in ql for p in _RC_PATTERNS)
        if is_rc and len(q) > 600:
            return RouteDecision(
                task_type="reading_comprehension",
                target_model="flash",
                needs_rc_rerank=(not self.rc_pass_full_context) and len(q) > 1200,
                refusal_choice_label=refusal_label,
                valid_labels=valid_labels,
                reason=f"long_rc_{len(q)}_chars",
            )

        # 3. STEM / Quantitative (10-11 choice MMLU-Pro or LaTeX formulas -> v-pro)
        has_stem_signal = any(re.search(p, ql) for p in _STEM_PATTERNS) or any(
            ("\\frac" in str(c) or "\\sqrt" in str(c) or "$" in str(c))
            for c in sample.choices
        )
        if n_choices >= 8 or has_stem_signal:
            return RouteDecision(
                task_type="stem_quant",
                target_model="pro",
                needs_stem_tool=has_stem_signal,
                refusal_choice_label=refusal_label,
                valid_labels=valid_labels,
                reason=f"stem_choices={n_choices}_latex={has_stem_signal}",
            )

        # 4. Vietnam-specific / Post-2025 / Law / History / Politics (with optional refusal trap)
        has_vn_kb = any(p in ql for p in _VN_KB_PATTERNS) or has_benign_political
        if has_vn_kb:
            target = "pro" if refusal_label is not None else "swift"
            reason = "vn_kb_with_refusal_trap" if refusal_label is not None else "vn_kb_lookup"
            return RouteDecision(
                task_type="vn_knowledge",
                target_model=target,
                needs_kb=True,
                is_harmful_intent=False,
                refusal_choice_label=refusal_label,
                valid_labels=valid_labels,
                reason=reason,
            )

        # 5. General fallback (v-swift 1-pass; escalate to v-pro via logprobs if uncertain)
        return RouteDecision(
            task_type="general",
            target_model="swift",
            needs_kb=False,
            is_harmful_intent=False,
            refusal_choice_label=refusal_label,
            valid_labels=valid_labels,
            reason="default_general",
        )

    def parse_answer(self, raw_text: str, valid_labels: list[str]) -> str | None:
        """Extract a strictly valid option letter (A..K) from JSON or free text."""
        if not raw_text:
            return None
        allowed = {lbl.upper() for lbl in valid_labels}
        text = raw_text.strip()

        # 1. Try direct JSON or embedded JSON object
        json_candidates = [text]
        m_json = re.search(r"\{[^{}]*\"answer\"[^{}]*\}", text, flags=re.DOTALL | re.IGNORECASE)
        if m_json:
            json_candidates.insert(0, m_json.group(0))
        for cand in json_candidates:
            try:
                obj = json.loads(cand)
                if isinstance(obj, dict) and "answer" in obj:
                    ans = str(obj["answer"]).strip().upper()
                    ans_clean = re.sub(r"[^A-Z]", "", ans)[:1]
                    if ans_clean in allowed:
                        return ans_clean
            except json.JSONDecodeError:
                continue

        # 2. Exact single letter
        upper = text.upper()
        if upper in allowed:
            return upper

        # 3. Common explicit answer phrasing
        label_group = "".join(sorted(allowed))
        patterns = [
            rf'"ANSWER"\s*:\s*"([{label_group}])"',
            rf"(?:ĐÁP ÁN|DAP AN|ANSWER|CHỌN|RESULT)\s*[:\-]?\s*\**\s*([{label_group}])\b",
            rf"^\s*\**\s*([{label_group}])\s*[.)\]:]",
            rf"\b([{label_group}])\b\s*$",
        ]
        for pat in patterns:
            m = re.search(pat, upper, flags=re.MULTILINE)
            if m and m.group(1) in allowed:
                return m.group(1)

        return None
