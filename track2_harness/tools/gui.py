"""Unified GUI tool for HTTP Desktop (`gui.local:8000`) and X11 Xvfb (`DISPLAY=:99`).

Owner: Nguyễn Phạm Duy (@npd20052405-rgb) — branch: feat/gui-vision

Bằng chứng thực nghiệm (docs/baseline_and_probe_report.md):
- Cả 3 model VNPT đều MẶC ĐỊNH trả tọa độ chuẩn hóa `0..1000` (v-pro trúng 6/6, sai số 2.8 px!).
- Tuyệt đối KHÔNG kẻ lưới mặc định (làm v-pro giảm từ 6/6 xuống 5/6, sai số 39.7 px).
- Luôn dùng `norm_to_screen_px(x_norm, y_norm, width, height, crop_box)` từ `protocols.py`.

2 giao thức cần hỗ trợ (23/100 task public):
1. `mode="http"` (11 task, `1280x720`):
   - `GET http://gui.local:8000/v1/screenshot` (header `Authorization: Bearer <token from /app/.gui_token>`)
   - `POST http://gui.local:8000/v1/action` với JSON (`click`, `double_click`, `drag`, `type`, `key`, `scroll`, `wait`).
2. `mode="x11"` (12 task, `1280x800`, `DISPLAY=:99`):
   - Chụp màn hình bằng `import -window root png:-` (hoặc Python/PIL nếu có)
   - Click/key/scroll bằng `xdotool`
   - Gõ **tiếng Việt có dấu** an toàn qua clipboard (`xclip -selection clipboard` + `ctrl+v`) thay vì `xdotool type`!
3. Hỗ trợ `zoom`: cắt vùng `crop_box` phóng to 2× và trả ảnh kèm metadata `crop_box` để lần click tiếp theo
   tự ánh xạ ngược `0..1000` về màn hình thật.
"""

from __future__ import annotations

import json
import shlex
from typing import Literal

from track2_harness.protocols import (
    EnvAdapter,
    GuiMode,
    ToolResult,
    ToolSpec,
    norm_to_screen_px,
)

GUI_ACTION_SPEC = ToolSpec(
    name="gui_action",
    description=(
        "Tương tác màn hình desktop GUI (tự động hỗ trợ cả HTTP Desktop 1280x720 lẫn X11 DISPLAY=:99 1280x800). "
        "QUAN TRỌNG: truyền tọa độ chuẩn hóa `x_norm`, `y_norm` trong khoảng **0..1000** (KHÔNG dùng pixel thô)."
    ),
    parameters={
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "screenshot",
                    "zoom",
                    "click",
                    "double_click",
                    "drag",
                    "type_text",
                    "key",
                    "scroll",
                    "wait",
                ],
            },
            "x_norm": {"type": "number", "minimum": 0, "maximum": 1000},
            "y_norm": {"type": "number", "minimum": 0, "maximum": 1000},
            "end_x_norm": {"type": "number", "minimum": 0, "maximum": 1000},
            "end_y_norm": {"type": "number", "minimum": 0, "maximum": 1000},
            "text": {"type": "string"},
            "key": {"type": "string"},
            "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
            "amount": {"type": "integer", "default": 3},
            "crop_box": {
                "type": "array",
                "items": {"type": "integer"},
                "minItems": 4,
                "maxItems": 4,
                "description": "Tùy chọn vùng [x0, y0, x1, y1] (pixel màn hình) khi action='zoom' hoặc click theo ảnh đã zoom.",
            },
            "wait_sec": {"type": "number", "default": 0.5},
        },
        "required": ["action"],
    },
)


def default_screen_size(mode: GuiMode) -> tuple[int, int]:
    """Return canonical virtual desktop size for each Track 2 GUI protocol."""
    return (1280, 720) if mode == "http" else (1280, 800)


def build_x11_command(
    action: str,
    *,
    width: int = 1280,
    height: int = 800,
    x_norm: float | None = None,
    y_norm: float | None = None,
    end_x_norm: float | None = None,
    end_y_norm: float | None = None,
    text: str | None = None,
    key: str | None = None,
    direction: str | None = None,
    amount: int = 3,
    crop_box: tuple[int, int, int, int] | None = None,
    wait_sec: float = 0.5,
) -> str:
    """Build deterministic X11 shell command (`DISPLAY=:99`) for easy unit testing."""
    prefix = "DISPLAY=:99 "
    if action == "click":
        if x_norm is None or y_norm is None:
            raise ValueError("click requires x_norm and y_norm")
        px, py = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)
        return f"{prefix}xdotool mousemove {px} {py} click 1"
    if action == "double_click":
        if x_norm is None or y_norm is None:
            raise ValueError("double_click requires x_norm and y_norm")
        px, py = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)
        return f"{prefix}xdotool mousemove {px} {py} click --repeat 2 1"
    if action == "drag":
        if None in (x_norm, y_norm, end_x_norm, end_y_norm):
            raise ValueError("drag requires x_norm, y_norm, end_x_norm, end_y_norm")
        sx, sy = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)  # type: ignore[arg-type]
        ex, ey = norm_to_screen_px(end_x_norm, end_y_norm, width, height, crop_box)  # type: ignore[arg-type]
        return f"{prefix}xdotool mousemove {sx} {sy} mousedown 1 mousemove {ex} {ey} mouseup 1"
    if action == "type_text":
        safe = shlex.quote(text or "")
        # Use clipboard paste for reliable Vietnamese Unicode input on X11
        return (
            f"printf %s {safe} | {prefix}xclip -selection clipboard && "
            f"{prefix}xdotool key --clearmodifiers ctrl+v"
        )
    if action == "key":
        return f"{prefix}xdotool key --clearmodifiers {shlex.quote(key or 'Return')}"
    if action == "scroll":
        btn_map = {"up": 4, "down": 5, "left": 6, "right": 7}
        btn = btn_map.get((direction or "down").lower(), 5)
        move = ""
        if x_norm is not None and y_norm is not None:
            px, py = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)
            move = f"mousemove {px} {py} "
        return f"{prefix}xdotool {move}click --repeat {max(1, int(amount))} {btn}"
    if action == "wait":
        return f"sleep {max(0.1, min(10.0, float(wait_sec))):.2f}"
    raise ValueError(f"Unsupported X11 action: {action!r}")


def build_http_action_payload(
    action: str,
    *,
    width: int = 1280,
    height: int = 720,
    x_norm: float | None = None,
    y_norm: float | None = None,
    end_x_norm: float | None = None,
    end_y_norm: float | None = None,
    text: str | None = None,
    key: str | None = None,
    direction: str | None = None,
    amount: int = 3,
    crop_box: tuple[int, int, int, int] | None = None,
    wait_sec: float = 0.5,
) -> dict[str, object]:
    """Build JSON body for `POST http://gui.local:8000/v1/action`."""
    if action in ("click", "double_click"):
        if x_norm is None or y_norm is None:
            raise ValueError(f"{action} requires x_norm and y_norm")
        px, py = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)
        return {"action": action, "x": px, "y": py}
    if action == "drag":
        if None in (x_norm, y_norm, end_x_norm, end_y_norm):
            raise ValueError("drag requires start and end coords")
        sx, sy = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)  # type: ignore[arg-type]
        ex, ey = norm_to_screen_px(end_x_norm, end_y_norm, width, height, crop_box)  # type: ignore[arg-type]
        return {"action": "drag", "start_x": sx, "start_y": sy, "end_x": ex, "end_y": ey}
    if action == "type_text":
        return {"action": "type", "text": text or ""}
    if action == "key":
        return {"action": "key", "key": key or "Return"}
    if action == "scroll":
        payload: dict[str, object] = {
            "action": "scroll",
            "direction": direction or "down",
            "amount": max(1, int(amount)),
        }
        if x_norm is not None and y_norm is not None:
            px, py = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)
            payload["x"] = px
            payload["y"] = py
        return payload
    if action == "wait":
        return {"action": "wait", "seconds": max(0.1, min(10.0, float(wait_sec)))}
    raise ValueError(f"Unsupported HTTP GUI action: {action!r}")


class UnifiedGuiTool:
    """Unified HTTP/X11 desktop tool implementing `GuiToolProtocol`."""

    def __init__(self, mode: Literal["http", "x11"] = "http") -> None:
        self.mode = mode
        self.width, self.height = default_screen_size(mode)

    async def act(
        self,
        env: EnvAdapter,
        action: str,
        x_norm: float | None = None,
        y_norm: float | None = None,
        text: str | None = None,
        key: str | None = None,
        direction: str | None = None,
        amount: int = 3,
        end_x_norm: float | None = None,
        end_y_norm: float | None = None,
        crop_box: tuple[int, int, int, int] | None = None,
        wait_sec: float = 0.5,
    ) -> ToolResult:
        # TODO (Phạm Duy):
        # 1. For action="screenshot" / "zoom": capture PNG via HTTP GET or X11 `import -window root`,
        #    optionally crop & upscale 2x with Pillow, compress/encode base64, return ImagePayload.
        # 2. For mutating actions: run build_http_action_payload() (curl with /app/.gui_token)
        #    or build_x11_command(), then automatically capture a post-action screenshot!
        if action in ("screenshot", "zoom"):
            return ToolResult(
                output=f"[TODO gui {self.mode} {action}] implement screenshot/zoom capture",
                metadata={"mode": self.mode, "action": action, "crop_box": crop_box},
            )
        if self.mode == "x11":
            cmd = build_x11_command(
                action,
                width=self.width,
                height=self.height,
                x_norm=x_norm,
                y_norm=y_norm,
                end_x_norm=end_x_norm,
                end_y_norm=end_y_norm,
                text=text,
                key=key,
                direction=direction,
                amount=amount,
                crop_box=crop_box,
                wait_sec=wait_sec,
            )
            res = await env.exec(cmd, timeout_sec=15)
            return ToolResult(
                output=f"[x11 {action} exit={res.exit_code}] {res.stdout or res.stderr}".strip(),
                is_error=res.exit_code != 0,
                metadata={"mode": "x11", "command": cmd},
            )
        body = build_http_action_payload(
            action,
            width=self.width,
            height=self.height,
            x_norm=x_norm,
            y_norm=y_norm,
            end_x_norm=end_x_norm,
            end_y_norm=end_y_norm,
            text=text,
            key=key,
            direction=direction,
            amount=amount,
            crop_box=crop_box,
            wait_sec=wait_sec,
        )
        encoded = json.dumps(body, ensure_ascii=False)
        cmd = (
            'curl -sf -X POST -H "Authorization: Bearer $(cat /app/.gui_token)" '
            f'-H "Content-Type: application/json" --data-binary {shlex.quote(encoded)} '
            "http://gui.local:8000/v1/action"
        )
        res = await env.exec(cmd, timeout_sec=15)
        return ToolResult(
            output=f"[http_gui {action} exit={res.exit_code}] {res.stdout or res.stderr}".strip(),
            is_error=res.exit_code != 0,
            metadata={"mode": "http", "payload": body},
        )
