"""Context compactor: Observation Masking + Image Sliding Window + v-flash summarization hook.

Owner: Lac Anh Doan Tran (Lead) — branch: feat/core-loop
Giải quyết trực tiếp bài toán `d1` đốt 496,762 token trong `terminus-2` (prompt phình 1.2K -> 46K):
- Chỉ giữ nguyên văn N tool output gần nhất (`keep_recent=4`).
- Output cũ dài hơn `max_old_chars` được thay bằng 1 dòng tombstone ngắn gọn.
- Chỉ giữ tối đa `keep_recent_images=3` ảnh base64 trong lịch sử (tránh tràn 64K token trên GUI task).
"""

from __future__ import annotations

import copy
from typing import Any


def mask_old_observations(
    messages: list[dict[str, Any]],
    *,
    keep_recent: int = 4,
    max_old_chars: int = 1_500,
) -> list[dict[str, Any]]:
    """Replace verbose older tool outputs with concise tombstones without mutating input."""
    cloned = copy.deepcopy(messages)
    tool_indices = [i for i, m in enumerate(cloned) if m.get("role") == "tool"]
    protected = set(tool_indices[-keep_recent:]) if keep_recent > 0 else set()

    for idx in tool_indices:
        if idx in protected:
            continue
        content = cloned[idx].get("content")
        if isinstance(content, str) and len(content) > max_old_chars:
            first_line = content.splitlines()[0][:120] if content else ""
            cloned[idx]["content"] = (
                f"[omitted earlier tool output: {len(content)} chars | head: {first_line}]"
            )
    return cloned


def prune_old_images(
    messages: list[dict[str, Any]],
    *,
    keep_recent_images: int = 3,
) -> list[dict[str, Any]]:
    """Keep only the most recent `keep_recent_images` inline base64 images in conversation."""
    cloned = copy.deepcopy(messages)
    image_slots: list[tuple[int, int]] = []
    for mi, msg in enumerate(cloned):
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for pi, part in enumerate(content):
            if isinstance(part, dict) and part.get("type") == "image_url":
                image_slots.append((mi, pi))

    if len(image_slots) <= keep_recent_images:
        return cloned

    to_drop = image_slots[: len(image_slots) - keep_recent_images]
    for mi, pi in to_drop:
        cloned[mi]["content"][pi] = {
            "type": "text",
            "text": "[earlier screenshot omitted to save context budget]",
        }
    return cloned


class ContextCompactor:
    """Default compactor combining observation masking and image sliding window."""

    def __init__(
        self,
        *,
        keep_recent_tools: int = 4,
        max_old_chars: int = 1_500,
        keep_recent_images: int = 3,
    ) -> None:
        self.keep_recent_tools = keep_recent_tools
        self.max_old_chars = max_old_chars
        self.keep_recent_images = keep_recent_images

    def compact_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = mask_old_observations(
            messages,
            keep_recent=self.keep_recent_tools,
            max_old_chars=self.max_old_chars,
        )
        out = prune_old_images(out, keep_recent_images=self.keep_recent_images)
        return out
