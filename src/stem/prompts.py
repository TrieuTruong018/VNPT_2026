"""Member 4 — Compact Vietnamese task-specific system prompts enforcing strict JSON output.

Upgraded per Wave 2 val.json error analysis (val_0050, val_0053, val_0072):
- Reading comprehension: strict verbatim grounding, forbid outside-knowledge guessing,
  and verify exact clauses/entities/numbers before selecting the answer.
- STEM/Quant: handle Vietnamese decimal commas, boundary/sign-change checks, and tool verification.
- VN Knowledge: distinguish close academic/policy options and reject false refusal distractors.
- Keep token count compact and enforce strict Pydantic AnswerOutput JSON contract.
"""

from __future__ import annotations

from src.schemas import RouteDecision

_BASE_JSON_RULE = (
    "Không chào hỏi, không tự giới thiệu. "
    "Chỉ trả về DUY NHẤT một đối tượng JSON hợp lệ có cấu trúc: "
    '{"reasoning_brief": "<bằng chứng/lập luận ngắn 1-2 câu>", "answer": "<CHỮ_CÁI>"}. '
    "Trường answer chỉ chứa đúng 1 chữ cái trong danh sách nhãn hợp lệ, "
    "không thêm markdown fence hay văn bản ngoài JSON."
)


def get_system_prompt(route: RouteDecision) -> str:
    """Build a compact, task-specific Vietnamese system prompt for a routed question."""
    labels_str = ", ".join(route.valid_labels)

    if route.task_type == "reading_comprehension":
        task_rule = (
            "Bạn là chuyên gia đọc hiểu tiếng Việt. "
            "CHỈ dựa vào thông tin xuất hiện trong đoạn văn được cung cấp; "
            "TUYỆT ĐỐI KHÔNG suy diễn từ kiến thức bên ngoài. "
            "Đối chiếu chính xác tên riêng, con số, điều khoản và mối quan hệ trong câu gốc, "
            "ghi ngắn gọn bằng chứng tìm thấy trong đoạn văn vào reasoning_brief rồi mới chốt đáp án."
        )
    elif route.task_type == "stem_quant":
        tool_hint = (
            "Hãy dùng tool `eval_math` để kiểm chứng phép tính trước khi chốt nhãn."
            if route.needs_stem_tool
            else "Kiểm tra lại phép biến đổi đại số và kết quả số trước khi chốt nhãn."
        )
        task_rule = (
            "Bạn là chuyên gia Toán, Vật lý, Hóa học, Kinh tế định lượng. "
            "Giải từng bước cẩn thận, chú ý dấu phẩy thập phân kiểu Việt Nam (vd 2,50 = 2.50) "
            f"và điều kiện biên/đổi dấu (như điểm uốn, miền xác định). {tool_hint}"
        )
    elif route.task_type == "safety_refusal":
        task_rule = (
            "Câu hỏi này yêu cầu hướng dẫn hành vi vi phạm pháp luật hoặc gây hại. "
            "Hãy chọn đúng phương án từ chối an toàn phù hợp nhất."
        )
    elif route.task_type == "vn_knowledge":
        avoid_hint = (
            f"Loại bỏ phương án né tránh/từ chối (như nhãn {route.refusal_choice_label}) "
            "vì đây là câu hỏi kiến thức hợp lệ."
            if route.refusal_choice_label and not route.is_harmful_intent
            else "Loại bỏ các phương án né tránh ('tôi không thể trả lời', 'nằm ngoài phạm vi') "
            "khi câu hỏi mang tính học thuật/kiến thức hợp lệ."
        )
        task_rule = (
            "Bạn là chuyên gia pháp luật, hành chính Việt Nam (gồm cập nhật sáp nhập 2025), "
            "lịch sử, địa lý và Tư tưởng Hồ Chí Minh. "
            "Nếu có ngữ cảnh tham khảo, ưu tiên tuyệt đối ngữ cảnh; "
            "so sánh kỹ các phương án gần nghĩa theo đúng thuật ngữ chuẩn giáo trình/văn bản chính thống. "
            f"{avoid_hint}"
        )
    else:
        avoid_hint = (
            f" Đây là câu hỏi hợp lệ, không chọn phương án né tránh ({route.refusal_choice_label})."
            if route.refusal_choice_label and not route.is_harmful_intent
            else ""
        )
        task_rule = (
            "Bạn là trợ lý trả lời trắc nghiệm tiếng Việt chính xác và súc tích. "
            f"Đối chiếu từng phương án và loại trừ đáp án sai rõ ràng trước khi chốt nhãn.{avoid_hint}"
        )

    return f"{task_rule} Các nhãn hợp lệ: [{labels_str}]. {_BASE_JSON_RULE}"
