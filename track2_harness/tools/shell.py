"""Shell execution tool with head+tail truncation and timeout protection.

Owner: Phan Thanh Tâm (@tampth-de) — branch: feat/shell-verifier

Nhiệm vụ của module này:
- Thực thi lệnh bash/Python trong container qua `env.exec(command, timeout_sec=...)`.
- Tự động giới hạn output ≤ `max_output_chars` (mặc định 24,000 ký tự, giữ đầu + cuối) để không
  gây bùng nổ token như `d1` (496K token trong `terminus-2`).
- Trả kèm `exit_code`, đánh dấu `is_error=True` khi `exit_code != 0` hoặc `timed_out=True`.
- TODO (Thanh Tâm): bổ sung phát hiện & rút gọn HTML thô quá dài (>8 KB) nếu lệnh curl đổ thẳng HTML.
"""

from __future__ import annotations

from track2_harness.protocols import EnvAdapter, ToolResult, ToolSpec, truncate_head_tail

RUN_SHELL_SPEC = ToolSpec(
    name="run_shell",
    description=(
        "Chạy lệnh bash/Python trong container của task. "
        "Ưu tiên viết script Python ngắn (stdlib urllib/html.parser/re/json khi có thể) để xử lý hàng loạt. "
        "Output dài sẽ được cắt giữ đầu và cuối."
    ),
    parameters={
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Lệnh bash cần chạy."},
            "timeout_sec": {
                "type": "integer",
                "default": 60,
                "description": "Thời gian chờ tối đa (giây), giới hạn 1..180.",
            },
        },
        "required": ["command"],
    },
)


class ShellTool:
    """Safe wrapper over `EnvAdapter.exec` implementing `ShellToolProtocol`."""

    def __init__(self, *, max_output_chars: int = 24_000, max_timeout_sec: int = 180) -> None:
        self.max_output_chars = max_output_chars
        self.max_timeout_sec = max_timeout_sec

    async def run(self, env: EnvAdapter, command: str, timeout_sec: int = 60) -> ToolResult:
        if not command or not command.strip():
            return ToolResult(output="Error: empty command.", is_error=True)

        clamped_timeout = max(1, min(self.max_timeout_sec, int(timeout_sec)))
        res = await env.exec(command, timeout_sec=clamped_timeout)

        parts: list[str] = []
        if res.stdout:
            parts.append(res.stdout)
        if res.stderr:
            parts.append(f"[STDERR]\n{res.stderr}")
        combined = "\n".join(parts).strip() or "(no output)"
        truncated = truncate_head_tail(combined, max_chars=self.max_output_chars)

        header = f"[exit_code={res.exit_code}{' TIMEOUT' if res.timed_out else ''}]\n"
        return ToolResult(
            output=header + truncated,
            is_error=(res.exit_code != 0 or res.timed_out),
            metadata={"exit_code": res.exit_code, "timed_out": res.timed_out},
        )
