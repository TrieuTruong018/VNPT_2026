"""Context compactor: Observation Masking + Image Sliding Window + v-flash summarization hook.

Owner: Lac Anh Doan Tran (Lead) — branch: feat/core-loop
Giải quyết trực tiếp bài toán `d1` đốt 496,762 token trong `terminus-2` (prompt phình 1.2K -> 46K):
- Chỉ giữ nguyên văn N tool output gần nhất (`keep_recent=4`).
- Output cũ dài hơn `max_old_chars` được thay bằng 1 dòng tombstone ngắn gọn (hỗ trợ cả str và list[dict]).
- Chỉ giữ tối đa `keep_recent_images=3` ảnh base64 trong lịch sử (tránh tràn 64K token trên GUI task).
- Khi vượt ngưỡng token, thực hiện masking lũy tiến rồi gọi summarizer (`v-flash`) theo từng turn trọn vẹn.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

_IMAGE_TOKEN_ESTIMATE = 1_500
_SUMMARY_BLOCK_RE = re.compile(
    r"\n*\[CONTEXT SUMMARY\]\n.*?\n\[/CONTEXT SUMMARY\]\n*",
    re.DOTALL,
)
_SUMMARY_CONTENT_RE = re.compile(
    r"\[CONTEXT SUMMARY\]\n(.*?)\n\[/CONTEXT SUMMARY\]",
    re.DOTALL,
)


def _clone_message(msg: dict[str, Any]) -> dict[str, Any]:
    """Shallow structural clone that avoids deep-copying multi-MB base64 strings."""
    cloned = dict(msg)
    content = msg.get("content")
    if isinstance(content, list):
        cloned["content"] = [dict(part) if isinstance(part, dict) else part for part in content]
    tool_calls = msg.get("tool_calls")
    if isinstance(tool_calls, list):
        cloned["tool_calls"] = [dict(tc) if isinstance(tc, dict) else tc for tc in tool_calls]
    return cloned


def _extract_combined_text(content: list[Any]) -> str:
    parts: list[str] = []
    for item in content:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, dict) and item.get("type") == "text":
            parts.append(str(item.get("text", "")))
    return "\n".join(parts)


def mask_old_observations(
    messages: list[dict[str, Any]],
    *,
    keep_recent: int = 4,
    max_old_chars: int = 1_500,
) -> list[dict[str, Any]]:
    """Replace verbose older tool outputs with concise tombstones without mutating input."""
    cloned = [_clone_message(m) for m in messages]
    tool_indices = [i for i, m in enumerate(cloned) if m.get("role") == "tool"]
    protected = set(tool_indices[-keep_recent:]) if keep_recent > 0 else set()

    for idx in tool_indices:
        if idx in protected:
            continue
        content = cloned[idx].get("content")
        if isinstance(content, str):
            if len(content) > max_old_chars:
                lines = content.splitlines()
                first_line = next((ln.strip()[:120] for ln in lines if ln.strip()), "")
                cloned[idx]["content"] = (
                    f"[omitted earlier tool output: {len(content)} chars | head: {first_line}]"
                )
        elif isinstance(content, list):
            combined = _extract_combined_text(content)
            if len(combined) > max_old_chars:
                lines = combined.splitlines()
                first_line = next((ln.strip()[:120] for ln in lines if ln.strip()), "")
                cloned[idx]["content"] = (
                    f"[omitted earlier tool output: {len(combined)} chars | head: {first_line}]"
                )
    return cloned


def prune_old_images(
    messages: list[dict[str, Any]],
    *,
    keep_recent_images: int = 3,
) -> list[dict[str, Any]]:
    """Keep only the most recent `keep_recent_images` inline base64 images in conversation."""
    keep = max(0, keep_recent_images)
    cloned = [_clone_message(m) for m in messages]
    image_slots: list[tuple[int, int]] = []
    for mi, msg in enumerate(cloned):
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for pi, part in enumerate(content):
            if isinstance(part, dict) and part.get("type") == "image_url":
                image_slots.append((mi, pi))

    if len(image_slots) <= keep:
        return cloned

    to_drop = image_slots[: len(image_slots) - keep]
    for mi, pi in to_drop:
        cloned[mi]["content"][pi] = {
            "type": "text",
            "text": "[earlier screenshot omitted to save context budget]",
        }
    return cloned


def _estimate_single_message_tokens(msg: dict[str, Any]) -> int:
    image_count = 0
    char_count = len(str(msg.get("role", "")))

    name = msg.get("name")
    if name:
        char_count += len(str(name))

    content = msg.get("content")
    if isinstance(content, str):
        char_count += len(content)
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, str):
                char_count += len(part)
            elif isinstance(part, dict):
                ptype = part.get("type")
                if ptype == "image_url":
                    image_count += 1
                elif ptype == "text":
                    char_count += len(str(part.get("text", "")))
                else:
                    char_count += len(json.dumps(part, ensure_ascii=False))
    elif content is not None:
        char_count += len(json.dumps(content, ensure_ascii=False))

    tool_calls = msg.get("tool_calls")
    if tool_calls:
        char_count += len(json.dumps(tool_calls, ensure_ascii=False))

    return (image_count * _IMAGE_TOKEN_ESTIMATE) + int(char_count / 2.5)


def estimate_messages_tokens(
    messages: list[dict[str, Any]],
    *,
    last_prompt_tokens: int = 0,
    last_msg_count: int = 0,
) -> int:
    """Estimate prompt token count without ever counting raw base64 image payload strings."""
    if last_prompt_tokens > 0 and 0 < last_msg_count <= len(messages):
        delta = sum(_estimate_single_message_tokens(m) for m in messages[last_msg_count:])
        return last_prompt_tokens + delta
    return sum(_estimate_single_message_tokens(m) for m in messages)


def _group_turns(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group messages from index 2 onward into atomic turns (never split tool_calls/tool)."""
    turns: list[list[dict[str, Any]]] = []
    i = 2
    n = len(messages)
    while i < n:
        msg = messages[i]
        if msg.get("role") == "assistant":
            turn = [msg]
            i += 1
            while i < n and messages[i].get("role") == "tool":
                turn.append(messages[i])
                i += 1
            while i < n and messages[i].get("role") == "user":
                turn.append(messages[i])
                i += 1
            turns.append(turn)
        else:
            turns.append([msg])
            i += 1
    return turns


def _extract_previous_summary(user_msg: dict[str, Any]) -> str:
    """Extract existing `[CONTEXT SUMMARY]` content from Turn 0 user message, if any."""
    content = user_msg.get("content")
    text = _extract_combined_text(content) if isinstance(content, list) else str(content or "")
    matches = [m.strip() for m in _SUMMARY_CONTENT_RE.findall(text) if m.strip()]
    return "\n".join(matches)


def _render_turns_for_summary(turns: list[list[dict[str, Any]]], max_chars: int = 32_000) -> str:
    lines: list[str] = []
    for t_idx, turn in enumerate(turns, start=1):
        lines.append(f"--- Turn {t_idx} ---")
        for msg in turn:
            role = msg.get("role", "unknown")
            content = msg.get("content")
            if isinstance(content, list):
                text = _extract_combined_text(content)
                img_n = sum(
                    1 for p in content if isinstance(p, dict) and p.get("type") == "image_url"
                )
                if img_n:
                    text = f"{text} [+{img_n} image(s)]".strip()
            else:
                text = str(content or "")
            if role == "assistant" and msg.get("tool_calls"):
                calls = [
                    f"{tc.get('function', {}).get('name', '?')}({str(tc.get('function', {}).get('arguments', ''))[:160]})"
                    for tc in msg["tool_calls"]
                    if isinstance(tc, dict)
                ]
                lines.append(f"assistant: {text[:300]} | calls={'; '.join(calls)}")
            else:
                lines.append(f"{role}: {text[:600]}")
    joined = "\n".join(lines)
    if len(joined) > max_chars:
        marker = "\n...[middle turns truncated to preserve newest old turns]...\n"
        budget = max(0, max_chars - len(marker))
        head_len = budget // 4
        tail_len = budget - head_len
        if tail_len <= 0:
            return joined[-max_chars:]
        return joined[:head_len] + marker + joined[-tail_len:]
    return joined


def _merge_summary_into_user_prompt(user_msg: dict[str, Any], summary_text: str) -> dict[str, Any]:
    """Fold/replace a `[CONTEXT SUMMARY]` block inside Turn 0 user message content."""
    block = f"\n\n[CONTEXT SUMMARY]\n{summary_text}\n[/CONTEXT SUMMARY]"
    content = user_msg.get("content")
    if isinstance(content, str):
        base = _SUMMARY_BLOCK_RE.sub("\n", content).rstrip()
        user_msg["content"] = base + block
        return user_msg
    if isinstance(content, list):
        parts = [dict(p) if isinstance(p, dict) else p for p in content]
        for part in parts:
            if isinstance(part, dict) and part.get("type") == "text":
                base = _SUMMARY_BLOCK_RE.sub("\n", str(part.get("text", ""))).rstrip()
                part["text"] = base + block
                user_msg["content"] = parts
                return user_msg
        parts.append({"type": "text", "text": block.strip()})
        user_msg["content"] = parts
        return user_msg
    user_msg["content"] = block.strip()
    return user_msg


class ContextCompactor:
    """Default compactor combining observation masking, image sliding window, and LLM summary."""

    def __init__(
        self,
        *,
        keep_recent_tools: int = 4,
        max_old_chars: int = 1_500,
        keep_recent_images: int = 3,
        summarize_threshold_tokens: int = 36_000,
    ) -> None:
        self.keep_recent_tools = keep_recent_tools
        self.max_old_chars = max_old_chars
        self.keep_recent_images = keep_recent_images
        self.summarize_threshold_tokens = summarize_threshold_tokens

    def compact_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = mask_old_observations(
            messages,
            keep_recent=self.keep_recent_tools,
            max_old_chars=self.max_old_chars,
        )
        out = prune_old_images(out, keep_recent_images=self.keep_recent_images)
        return out

    async def compact_with_llm(
        self,
        messages: list[dict[str, Any]],
        *,
        summarizer: Callable[[str], Awaitable[str]] | None = None,
        last_prompt_tokens: int = 0,
        last_msg_count: int = 0,
    ) -> list[dict[str, Any]]:
        out = self.compact_messages(messages)
        est = estimate_messages_tokens(
            out,
            last_prompt_tokens=last_prompt_tokens,
            last_msg_count=last_msg_count,
        )
        if est <= self.summarize_threshold_tokens:
            return out

        # Progressive masking pass A
        out = mask_old_observations(out, keep_recent=2, max_old_chars=800)
        out = prune_old_images(out, keep_recent_images=2)
        if estimate_messages_tokens(out) <= self.summarize_threshold_tokens:
            return out

        # Progressive masking pass B
        out = mask_old_observations(out, keep_recent=1, max_old_chars=500)
        out = prune_old_images(out, keep_recent_images=1)
        if (
            estimate_messages_tokens(out) <= self.summarize_threshold_tokens
            or summarizer is None
            or len(out) <= 2
        ):
            return out

        turns = _group_turns(out)
        if len(turns) <= 1:
            return out
        keep_turns = 2 if len(turns) > 2 else 1
        old_turns = turns[:-keep_turns]
        recent_turns = turns[-keep_turns:]
        while len(recent_turns) > 1 and recent_turns[0][0].get("role") != "assistant":
            old_turns.append(recent_turns.pop(0))
        if not recent_turns or recent_turns[0][0].get("role") != "assistant":
            return out

        turns_text = _render_turns_for_summary(old_turns)
        prev_summary = _extract_previous_summary(out[1])
        if prev_summary:
            turns_text = (
                f"=== PREVIOUS SUMMARY ===\n{prev_summary}\n\n=== NEWER TURNS ===\n{turns_text}"
            )
        try:
            summary = await summarizer(turns_text)
        except Exception:
            return out
        if not summary or not str(summary).strip():
            return out

        merged_user = _merge_summary_into_user_prompt(_clone_message(out[1]), str(summary).strip())
        reassembled = [_clone_message(out[0]), merged_user]
        for turn in recent_turns:
            reassembled.extend(turn)
        return reassembled
