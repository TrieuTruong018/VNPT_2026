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
   - Chụp màn hình bằng `DISPLAY=:99 import -window root /tmp/_shot.png` (fallback `scrot`)
   - Click/key/scroll bằng `xdotool`
   - Gõ **tiếng Việt có dấu** an toàn qua clipboard (`xclip -selection clipboard` + `sleep 0.05` + `ctrl+v`,
     fallback `xsel` rồi `xdotool type`)!
3. Hỗ trợ `zoom`: cắt vùng `crop_box` phóng to 2× và trả ảnh kèm metadata `crop_box` để lần click tiếp theo
   tự ánh xạ ngược `0..1000` về màn hình thật.
4. Sau mỗi thao tác (`click`, `double_click`, `drag`, `type_text`, `key`, `scroll`, `wait`):
   tự động chụp kèm 1 screenshot mới và **so sánh pixel trước/sau (Screen Diff)** để phát hiện sớm
   trường hợp bấm hụt / ô nhập chưa focus / kẹt vòng lặp GUI (OSWorld / Agent S2 pattern).
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import re
import shlex
import tempfile
from collections.abc import Sequence
from typing import Literal

from PIL import Image, ImageChops, ImageOps, UnidentifiedImageError

from track2_harness.protocols import (
    EnvAdapter,
    GuiMode,
    ImagePayload,
    ToolResult,
    ToolSpec,
    norm_to_screen_px,
)
from track2_harness.tools.vision import _normalize_crop_box, encode_image_file

GUI_ACTION_SPEC = ToolSpec(
    name="gui_action",
    description=(
        "Tương tác màn hình desktop GUI (tự động hỗ trợ cả HTTP Desktop 1280x720 lẫn X11 DISPLAY=:99 1280x800). "
        "QUY TẮC BẮT BUỘC: truyền tọa độ chuẩn hóa `x_norm`, `y_norm` trong khoảng **0..1000** (KHÔNG dùng pixel thô). "
        "TUYỆT ĐỐI KHÔNG thoát ra `run_shell` để chạy `xdotool`, `import`, `scrot`, hay `curl http://gui.local:8000` — "
        "mọi thao tác màn hình BẮT BUỘC đi qua `gui_action`. "
        "Mẹo tăng tốc: để ghi đè ô nhập liệu trong 1 lượt duy nhất (an toàn cho cả Tkinter lẫn Chromium), "
        "dùng `action='clear_and_type'` với `(x_norm, y_norm, text)` (hoặc `triple_click` để bôi đen dòng). "
        "Lưu ý: `scroll` trên HTTP chỉ hỗ trợ `up`/`down` và tự clamp `amount` trong khoảng `1..10`."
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
                    "triple_click",
                    "clear_and_type",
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

_MUTATING_ACTIONS = frozenset(
    {"click", "double_click", "triple_click", "clear_and_type", "drag", "type_text", "key", "scroll", "wait"}
)
_THUMB_SIZE = (160, 100)


def default_screen_size(mode: GuiMode) -> tuple[int, int]:
    """Return canonical virtual desktop size for each Track 2 GUI protocol."""
    return (1280, 720) if mode == "http" else (1280, 800)


def compute_image_thumb(image: Image.Image | pathlib.Path) -> bytes:
    """Compute a compact 160x100 grayscale thumbnail (16 KB) for fast screen-diff checks."""
    if isinstance(image, pathlib.Path):
        with Image.open(image) as raw:
            oriented = ImageOps.exif_transpose(raw)
            thumb = oriented.convert("L").resize(_THUMB_SIZE, Image.Resampling.BILINEAR)
            return thumb.tobytes()
    return image.convert("L").resize(_THUMB_SIZE, Image.Resampling.BILINEAR).tobytes()


def compute_diff_pct(prev_thumb: bytes, curr_thumb: bytes, pixel_threshold: int = 8) -> float:
    """Return percentage (0.0..100.0) of thumbnail pixels differing by >= `pixel_threshold`."""
    if len(prev_thumb) != len(curr_thumb) or not prev_thumb:
        return 100.0
    prev_im = Image.frombytes("L", _THUMB_SIZE, prev_thumb)
    curr_im = Image.frombytes("L", _THUMB_SIZE, curr_thumb)
    diff_im = ImageChops.difference(prev_im, curr_im)
    hist = diff_im.histogram()
    changed = sum(hist[max(0, min(255, int(pixel_threshold))):])
    total = _THUMB_SIZE[0] * _THUMB_SIZE[1]
    return (changed * 100.0) / float(total)


def build_screenshot_command(mode: Literal["http", "x11"], remote_path: str = "/tmp/_shot.png") -> str:
    """Build shell command to capture a PNG screenshot inside the task container."""
    quoted_path = shlex.quote(remote_path)
    if mode == "http":
        return (
            'curl -sf -H "Authorization: Bearer $(cat /app/.gui_token)" '
            f"http://gui.local:8000/v1/screenshot -o {quoted_path}"
        )
    if mode == "x11":
        return (
            f"DISPLAY=:99 import -window root {quoted_path} "
            f"|| DISPLAY=:99 scrot -o {quoted_path}"
        )
    raise ValueError(f"Unsupported GUI mode: {mode!r}")


def _derive_zoom_crop_box_from_px(
    cx: int,
    cy: int,
    width: int,
    height: int,
) -> tuple[int, int, int, int]:
    """Build a half-screen zoom box centered around pixel `(cx, cy)`."""
    half_w = max(1, width // 4)
    half_h = max(1, height // 4)
    box_w = min(width, half_w * 2)
    box_h = min(height, half_h * 2)
    x0 = max(0, min(width - box_w, int(cx) - half_w))
    y0 = max(0, min(height - box_h, int(cy) - half_h))
    return (x0, y0, x0 + box_w, y0 + box_h)


def _derive_zoom_crop_box(
    x_norm: float,
    y_norm: float,
    width: int,
    height: int,
) -> tuple[int, int, int, int]:
    """Build a half-screen zoom box centered around normalized `(x_norm, y_norm)`."""
    cx, cy = norm_to_screen_px(x_norm, y_norm, width, height)
    return _derive_zoom_crop_box_from_px(cx, cy, width, height)


_X11_MODIFIER_ALIASES = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "super": "super",
    "meta": "super",
    "win": "super",
    "cmd": "super",
}
_X11_KEY_ALIASES = {
    "enter": "Return",
    "return": "Return",
    "esc": "Escape",
    "escape": "Escape",
    "backspace": "BackSpace",
    "bs": "BackSpace",
    "tab": "Tab",
    "space": "space",
    "del": "Delete",
    "delete": "Delete",
    "pagedown": "Page_Down",
    "pgdn": "Page_Down",
    "page_down": "Page_Down",
    "pageup": "Page_Up",
    "pgup": "Page_Up",
    "page_up": "Page_Up",
    "home": "Home",
    "end": "End",
    "up": "Up",
    "arrowup": "Up",
    "down": "Down",
    "arrowdown": "Down",
    "left": "Left",
    "arrowleft": "Left",
    "right": "Right",
    "arrowright": "Right",
    **{f"f{i}": f"F{i}" for i in range(1, 13)},
}


def _normalize_key_tokens(key: str) -> list[str]:
    """Normalize common VLM key names/chords into canonical keysym tokens shared by X11 & HTTP."""
    parts = [p.strip() for p in (key or "").split("+") if p.strip()]
    if not parts:
        return ["Return"]
    has_modifier = any(p.lower() in _X11_MODIFIER_ALIASES for p in parts)
    normalized: list[str] = []
    for part in parts:
        low = part.lower()
        if low in _X11_MODIFIER_ALIASES:
            normalized.append(_X11_MODIFIER_ALIASES[low])
        elif low in _X11_KEY_ALIASES:
            normalized.append(_X11_KEY_ALIASES[low])
        elif has_modifier and len(part) == 1 and part.isascii() and part.isalpha():
            normalized.append(part.lower())
        else:
            normalized.append(part)
    return normalized


def _normalize_x11_key(key: str) -> str:
    """Normalize common VLM key names/chords into `xdotool` keysym syntax."""
    return "+".join(_normalize_key_tokens(key))


def _normalize_http_keys(key: str) -> list[str]:
    """Normalize common VLM key names/chords into HTTP GUI `keys` list."""
    return _normalize_key_tokens(key)


def _build_x11_paste_cmd(prefix: str, safe: str) -> str:
    """Build X11 clipboard paste command preserving UTF-8 Vietnamese uppercase & diacritics."""
    return (
        f"if command -v xclip >/dev/null 2>&1 && printf %s {safe} | LC_ALL=C.UTF-8 {prefix}xclip -selection clipboard >/dev/null 2>&1; then "
        f"sleep 0.05 && {prefix}xdotool key --clearmodifiers ctrl+v; "
        f"elif command -v xsel >/dev/null 2>&1 && printf %s {safe} | LC_ALL=C.UTF-8 {prefix}xsel --clipboard --input >/dev/null 2>&1; then "
        f"sleep 0.05 && {prefix}xdotool key --clearmodifiers ctrl+v; "
        f"else {prefix}xdotool type --clearmodifiers --delay 20 -- {safe}; fi"
    )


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
    if action == "triple_click":
        if x_norm is None or y_norm is None:
            raise ValueError("triple_click requires x_norm and y_norm")
        px, py = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)
        return f"{prefix}xdotool mousemove {px} {py} click --repeat 3 --delay 40 1"
    if action == "clear_and_type":
        steps: list[str] = []
        if x_norm is not None and y_norm is not None:
            px, py = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)
            # Triple-click clears single-line Tkinter Entry fields where Ctrl+A may be ignored.
            steps.append(
                f"{prefix}xdotool mousemove {px} {py} click --repeat 3 --delay 40 1 "
                f"&& sleep 0.04 && {prefix}xdotool key --clearmodifiers BackSpace && sleep 0.03"
            )
        # Follow with Ctrl+A + BackSpace to clear multi-line Chromium/GTK/Qt textareas cleanly.
        steps.append(
            f"{prefix}xdotool key --clearmodifiers ctrl+a && sleep 0.03 "
            f"&& {prefix}xdotool key --clearmodifiers BackSpace"
        )
        if text:
            steps.append(f"sleep 0.03 && ({_build_x11_paste_cmd(prefix, shlex.quote(text))})")
        return " && ".join(steps)
    if action == "drag":
        if None in (x_norm, y_norm, end_x_norm, end_y_norm):
            raise ValueError("drag requires x_norm, y_norm, end_x_norm, end_y_norm")
        sx, sy = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)  # type: ignore[arg-type]
        ex, ey = norm_to_screen_px(end_x_norm, end_y_norm, width, height, crop_box)  # type: ignore[arg-type]
        return f"{prefix}xdotool mousemove {sx} {sy} mousedown 1 mousemove {ex} {ey} mouseup 1"
    if action == "type_text":
        # Use clipboard paste with small settle delay to avoid X11 clipboard race; redirect
        # stdout/stderr so xclip's background clipboard owner does not keep exec pipes open.
        return _build_x11_paste_cmd(prefix, shlex.quote(text or ""))
    if action == "key":
        return f"{prefix}xdotool key --clearmodifiers {shlex.quote(_normalize_x11_key(key or 'Return'))}"
    if action == "scroll":
        btn_map = {"up": 4, "down": 5, "left": 6, "right": 7}
        btn = btn_map.get((direction or "down").lower(), 5)
        move = ""
        if x_norm is not None and y_norm is not None:
            px, py = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)
            move = f"mousemove {px} {py} "
        return f"{prefix}xdotool {move}click --repeat {max(1, min(50, int(amount)))} {btn}"
    if action == "wait":
        return f"sleep {max(0.1, min(10.0, float(wait_sec))):.2f}"
    raise ValueError(f"Unsupported X11 action: {action!r}")


_HTTP_STATUS_MARKER_RE = re.compile(r"\r?\n?__HTTP_STATUS__:(\d{3})\s*$")


def _is_soft_http_error(body_out: str) -> bool:
    """Detect structured JSON error bodies returned with HTTP 2xx."""
    stripped = (body_out or "").strip()
    if not stripped or not stripped.startswith("{"):
        return False
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return False
    if not isinstance(parsed, dict):
        return False
    return parsed.get("ok") is False or bool(parsed.get("error"))


def _build_http_curl_cmd(body: dict[str, object]) -> str:
    encoded = json.dumps(body, ensure_ascii=False)
    return (
        "curl -sS -w '\\n__HTTP_STATUS__:%{http_code}' -X POST "
        '-H "Authorization: Bearer $(cat /app/.gui_token)" '
        f'-H "Content-Type: application/json" --data-binary {shlex.quote(encoded)} '
        "http://gui.local:8000/v1/action"
    )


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
    """Build JSON body for `POST http://gui.local:8000/v1/action` (verified live schema)."""
    if action in ("click", "double_click"):
        if x_norm is None or y_norm is None:
            raise ValueError(f"{action} requires x_norm and y_norm")
        px, py = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)
        return {"type": action, "x": px, "y": py}
    if action == "drag":
        if None in (x_norm, y_norm, end_x_norm, end_y_norm):
            raise ValueError("drag requires start and end coords")
        sx, sy = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)  # type: ignore[arg-type]
        ex, ey = norm_to_screen_px(end_x_norm, end_y_norm, width, height, crop_box)  # type: ignore[arg-type]
        return {"type": "drag", "x": sx, "y": sy, "to_x": ex, "to_y": ey}
    if action == "type_text":
        return {"type": "type", "text": text or ""}
    if action == "key":
        return {"type": "key", "keys": _normalize_http_keys(key or "Return")}
    if action == "scroll":
        d = (direction or "down").lower()
        if d in ("left", "right"):
            raise ValueError("HTTP GUI scroll only supports vertical directions ('up'/'down')")
        if x_norm is None or y_norm is None:
            px, py = width // 2, height // 2
        else:
            px, py = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)
        # track2-gui-desktop rejects |dy| outside 1..10 with HTTP 400 (d6.duyet-nghi-phep.s0102).
        mag = max(1, min(10, int(amount)))
        dy = -mag if d == "up" else mag
        return {"type": "scroll", "x": px, "y": py, "dy": dy}
    if action == "wait":
        return {"type": "wait", "seconds": max(0.1, min(10.0, float(wait_sec)))}
    raise ValueError(f"Unsupported HTTP GUI action: {action!r}")


def build_http_action_sequence(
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
) -> list[dict[str, object]]:
    """Build 1 or more verified HTTP GUI JSON bodies (supports `triple_click` & `clear_and_type`)."""
    if action == "triple_click":
        if x_norm is None or y_norm is None:
            raise ValueError("triple_click requires x_norm and y_norm")
        px, py = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)
        return [
            {"type": "click", "x": px, "y": py},
            {"type": "key", "keys": ["ctrl", "a"]},
        ]
    if action == "clear_and_type":
        seq: list[dict[str, object]] = []
        if x_norm is not None and y_norm is not None:
            px, py = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)
            seq.append({"type": "click", "x": px, "y": py})
        seq.append({"type": "key", "keys": ["ctrl", "a"]})
        seq.append({"type": "key", "keys": ["BackSpace"]})
        if text:
            seq.append({"type": "type", "text": text})
        return seq
    return [
        build_http_action_payload(
            action,
            width=width,
            height=height,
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
    ]


class UnifiedGuiTool:
    """Unified HTTP/X11 desktop tool implementing `GuiToolProtocol`."""

    def __init__(
        self,
        mode: Literal["http", "x11"] = "http",
        *,
        max_edge: int = 1280,
        zoom_scale: float = 2.0,
        prefer_jpeg_over_bytes: int = 200_000,
        jpeg_quality: int = 85,
        screenshot_remote_path: str = "/tmp/_shot.png",
        post_action_delay_sec: float = 0.0,
        unchanged_threshold_pct: float = 0.045,
        settle_retry_delay_sec: float = 0.35,
        history_window: int = 8,
    ) -> None:
        if isinstance(jpeg_quality, bool) or not (1 <= int(jpeg_quality) <= 95):
            raise ValueError(f"jpeg_quality must be in 1..95, got {jpeg_quality!r}")
        self.mode = mode
        self.width, self.height = default_screen_size(mode)
        self.max_edge = max_edge
        self.zoom_scale = zoom_scale
        self.prefer_jpeg_over_bytes = prefer_jpeg_over_bytes
        self.jpeg_quality = int(jpeg_quality)
        self.screenshot_remote_path = screenshot_remote_path
        self.post_action_delay_sec = max(0.0, float(post_action_delay_sec))
        self.unchanged_threshold_pct = max(0.0, float(unchanged_threshold_pct))
        self.settle_retry_delay_sec = max(0.0, float(settle_retry_delay_sec))
        self.history_window = max(2, int(history_window))
        self._last_screen_thumb: bytes | None = None
        self._unchanged_streak: int = 0
        self._screen_history: list[bytes] = []
        self._oscillation_count: int = 0
        self._lock = asyncio.Lock()

    def _record_screen_thumb(self, curr_thumb: bytes) -> None:
        """Append a distinct full-screen thumbnail to the bounded history window."""
        if (
            not self._screen_history
            or compute_diff_pct(self._screen_history[-1], curr_thumb) >= self.unchanged_threshold_pct
        ):
            self._screen_history.append(curr_thumb)
            if len(self._screen_history) > self.history_window:
                del self._screen_history[: -self.history_window]

    def _find_revisited_state(self, curr_thumb: bytes) -> int | None:
        """Return steps ago (>= 2) if `curr_thumb` matches an earlier distinct screen state."""
        for idx in range(len(self._screen_history) - 2, -1, -1):
            if compute_diff_pct(self._screen_history[idx], curr_thumb) < self.unchanged_threshold_pct:
                return len(self._screen_history) - idx
        return None

    async def _capture_screenshot(
        self,
        env: EnvAdapter,
        *,
        action_label: str,
        crop_box: tuple[int, int, int, int] | None = None,
    ) -> tuple[ImagePayload | None, tuple[int, int] | None, bytes | None, str | None]:
        """Capture current desktop screenshot via HTTP/X11, encode on host, and never leak base64."""
        cmd = build_screenshot_command(self.mode, self.screenshot_remote_path)
        res = await env.exec(cmd, timeout_sec=15)
        if res.exit_code != 0:
            detail = (res.stderr or res.stdout or "").strip()
            msg = f"screenshot command failed (exit={res.exit_code}): {detail}".strip()
            if self.mode == "x11":
                msg += " | Hint: if Xvfb stopped, restart with 'Xvfb :99 -screen 0 1280x800x24 -nolisten tcp &'"
            return None, None, None, msg

        with tempfile.TemporaryDirectory() as tmp:
            local_file = pathlib.Path(tmp) / "shot.png"
            try:
                await env.download_file(self.screenshot_remote_path, str(local_file))
            except Exception as exc:
                msg = f"cannot download {self.screenshot_remote_path}: {exc}"
                if self.mode == "x11":
                    msg += " | Hint: if Xvfb stopped, restart with 'Xvfb :99 -screen 0 1280x800x24 -nolisten tcp &'"
                return None, None, None, msg
            finally:
                # Round 2 --read-only / 4 GB RAM hygiene: always remove temp screenshot inside container.
                try:
                    await env.exec(f"rm -f {shlex.quote(self.screenshot_remote_path)}", timeout_sec=10)
                except Exception:
                    pass

            try:
                with Image.open(local_file) as raw:
                    oriented = ImageOps.exif_transpose(raw)
                    orig_w, orig_h = oriented.size
                    curr_thumb = compute_image_thumb(oriented) if crop_box is None else None
                self.width, self.height = orig_w, orig_h
                payload = encode_image_file(
                    local_file,
                    crop_box=crop_box,
                    zoom_scale=self.zoom_scale,
                    max_edge=self.max_edge,
                    source_ref=f"gui:{self.mode}:{action_label}",
                    prefer_jpeg_over_bytes=self.prefer_jpeg_over_bytes,
                    jpeg_quality=self.jpeg_quality,
                )
            except (FileNotFoundError, UnidentifiedImageError, OSError, ValueError) as exc:
                return None, None, None, f"invalid screenshot image: {exc}"

        return payload, (orig_w, orig_h), curr_thumb, None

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
        crop_box: Sequence[int | float] | None = None,
        wait_sec: float = 0.5,
    ) -> ToolResult:
        async with self._lock:
            return await self._act_unlocked(
                env,
                action,
                x_norm=x_norm,
                y_norm=y_norm,
                text=text,
                key=key,
                direction=direction,
                amount=amount,
                end_x_norm=end_x_norm,
                end_y_norm=end_y_norm,
                crop_box=crop_box,
                wait_sec=wait_sec,
            )

    async def _act_unlocked(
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
        crop_box: Sequence[int | float] | None = None,
        wait_sec: float = 0.5,
    ) -> ToolResult:
        if action not in ("screenshot", "zoom") and action not in _MUTATING_ACTIONS:
            return ToolResult(
                output=f"Unsupported GUI action: {action!r}",
                is_error=True,
                metadata={"mode": self.mode, "action": action},
            )

        try:
            norm_crop = _normalize_crop_box(crop_box, width=self.width, height=self.height)
        except ValueError as exc:
            return ToolResult(
                output=f"[gui {self.mode} {action}] invalid crop_box: {exc}",
                is_error=True,
                metadata={"mode": self.mode, "action": action},
            )

        if action == "screenshot":
            payload, screen_size, curr_thumb, err = await self._capture_screenshot(
                env,
                action_label="screenshot",
                crop_box=None,
            )
            if err or payload is None:
                return ToolResult(
                    output=f"[gui {self.mode} screenshot error] {err}",
                    is_error=True,
                    metadata={"mode": self.mode, "action": "screenshot"},
                )
            if curr_thumb is not None:
                self._record_screen_thumb(curr_thumb)
            self._last_screen_thumb = curr_thumb
            self._unchanged_streak = 0
            self._oscillation_count = 0
            sw, sh = screen_size or (self.width, self.height)
            return ToolResult(
                output=f"[gui {self.mode} screenshot] {payload.width}x{payload.height} (screen={sw}x{sh})",
                images=(payload,),
                metadata={
                    "mode": self.mode,
                    "action": "screenshot",
                    "screen_size": (sw, sh),
                    "width": payload.width,
                    "height": payload.height,
                    "crop_box": None,
                },
            )

        if action == "zoom":
            if norm_crop is None:
                if x_norm is not None and y_norm is not None:
                    norm_crop = _derive_zoom_crop_box(x_norm, y_norm, self.width, self.height)
                else:
                    return ToolResult(
                        output="zoom requires crop_box=[x0, y0, x1, y1] or (x_norm, y_norm).",
                        is_error=True,
                        metadata={"mode": self.mode, "action": "zoom"},
                    )
            payload, screen_size, _thumb, err = await self._capture_screenshot(
                env,
                action_label="zoom",
                crop_box=norm_crop,
            )
            if err or payload is None:
                return ToolResult(
                    output=f"[gui {self.mode} zoom error] {err}",
                    is_error=True,
                    metadata={"mode": self.mode, "action": "zoom", "crop_box": norm_crop},
                )
            self._unchanged_streak = 0
            sw, sh = screen_size or (self.width, self.height)
            return ToolResult(
                output=(
                    f"[gui {self.mode} zoom] {payload.width}x{payload.height} "
                    f"(screen={sw}x{sh}, crop_box={list(payload.crop_box) if payload.crop_box else None}). "
                    "Pass this crop_box back when clicking in the zoomed view."
                ),
                images=(payload,),
                metadata={
                    "mode": self.mode,
                    "action": "zoom",
                    "crop_box": payload.crop_box,
                    "screen_size": (sw, sh),
                    "width": payload.width,
                    "height": payload.height,
                },
            )

        # Mutating actions (click, double_click, triple_click, clear_and_type, drag, type_text, key, scroll, wait)
        try:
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
                    crop_box=norm_crop,
                    wait_sec=wait_sec,
                )
                metadata: dict[str, object] = {"mode": "x11", "action": action, "command": cmd}
                label = "x11"
                res = await env.exec(cmd, timeout_sec=15)
                action_failed = res.exit_code != 0 or bool(getattr(res, "timed_out", False))
                action_out = f"[{label} {action} exit={res.exit_code}] {res.stdout or res.stderr}".strip()
            else:
                payloads = build_http_action_sequence(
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
                    crop_box=norm_crop,
                    wait_sec=wait_sec,
                )
                metadata = {"mode": "http", "action": action}
                if len(payloads) == 1:
                    metadata["payload"] = payloads[0]
                else:
                    metadata["payloads"] = payloads
                label = "http_gui"
                action_failed = False
                last_exit = 0
                http_status_part = ""
                body_out = ""
                err_text = ""
                for step_idx, body in enumerate(payloads):
                    if step_idx > 0:
                        await asyncio.sleep(0.04)
                    step_res = await env.exec(_build_http_curl_cmd(body), timeout_sec=15)
                    last_exit = step_res.exit_code
                    raw_stdout = step_res.stdout or ""
                    err_text = step_res.stderr or ""
                    body_out = raw_stdout
                    http_status_part = ""
                    step_failed = step_res.exit_code != 0 or bool(getattr(step_res, "timed_out", False))
                    m = _HTTP_STATUS_MARKER_RE.search(raw_stdout)
                    if m:
                        http_code = int(m.group(1))
                        metadata["http_status"] = http_code
                        body_out = raw_stdout[: m.start()].strip()
                        http_status_part = f" http={http_code}"
                        if http_code == 0 or http_code >= 400:
                            step_failed = True
                    if _is_soft_http_error(body_out):
                        step_failed = True
                    if step_failed:
                        action_failed = True
                        break
                action_out = f"[{label} {action} exit={last_exit}{http_status_part}] {body_out or err_text}".strip()
        except ValueError as exc:
            return ToolResult(
                output=f"[gui {self.mode} {action}] invalid arguments: {exc}",
                is_error=True,
                metadata={"mode": self.mode, "action": action},
            )

        if self.post_action_delay_sec > 0:
            await asyncio.sleep(self.post_action_delay_sec)

        prev_thumb = self._last_screen_thumb
        shot, screen_size, curr_thumb, shot_err = await self._capture_screenshot(
            env,
            action_label=f"after_{action}",
            crop_box=None,
        )
        if shot is not None:
            sw, sh = screen_size or (self.width, self.height)
            metadata["screenshot_captured"] = True
            metadata["screen_size"] = (sw, sh)
            metadata["crop_box"] = None
            out_text = f"{action_out} | screenshot={shot.width}x{shot.height} (screen={sw}x{sh})"

            if prev_thumb is not None and curr_thumb is not None:
                diff_pct = compute_diff_pct(prev_thumb, curr_thumb)
                screen_changed = diff_pct >= self.unchanged_threshold_pct

                # VeriGUI render-lag settle retry: wait once and re-capture before calling a miss.
                if (
                    action != "wait"
                    and not action_failed
                    and not screen_changed
                    and self.settle_retry_delay_sec > 0
                ):
                    await asyncio.sleep(self.settle_retry_delay_sec)
                    shot2, size2, thumb2, _err2 = await self._capture_screenshot(
                        env,
                        action_label=f"after_{action}_settle",
                        crop_box=None,
                    )
                    metadata["settle_retried"] = True
                    if shot2 is not None and thumb2 is not None:
                        shot, screen_size, curr_thumb = shot2, size2, thumb2
                        diff_pct = compute_diff_pct(prev_thumb, curr_thumb)
                        screen_changed = diff_pct >= self.unchanged_threshold_pct
                        sw, sh = screen_size or (self.width, self.height)
                        out_text = f"{action_out} | screenshot={shot.width}x{shot.height} (screen={sw}x{sh})"
                else:
                    metadata["settle_retried"] = False

                metadata["screen_diff_pct"] = round(diff_pct, 4)
                metadata["screen_changed"] = screen_changed

                if action == "wait":
                    if screen_changed:
                        self._record_screen_thumb(curr_thumb)
                    self._last_screen_thumb = curr_thumb
                    metadata["unchanged_streak"] = self._unchanged_streak
                    metadata["loop_detected"] = False
                    metadata["loop_steps_ago"] = None
                    metadata["oscillation_count"] = self._oscillation_count
                elif not screen_changed:
                    self._last_screen_thumb = curr_thumb
                    self._unchanged_streak += 1
                    metadata["unchanged_streak"] = self._unchanged_streak
                    metadata["loop_detected"] = False
                    metadata["loop_steps_ago"] = None
                    metadata["oscillation_count"] = self._oscillation_count
                    if self._unchanged_streak >= 2:
                        crop_hint = ""
                        if x_norm is not None and y_norm is not None:
                            tx, ty = norm_to_screen_px(x_norm, y_norm, self.width, self.height, norm_crop)
                            suggested_crop = _derive_zoom_crop_box_from_px(tx, ty, self.width, self.height)
                            metadata["suggested_zoom_crop_box"] = suggested_crop
                            crop_hint = f" with crop_box={list(suggested_crop)}"
                        out_text += (
                            f" | WARN: screen unchanged x{self._unchanged_streak} ({diff_pct:.2f}%) — "
                            f"strongly recommend action='zoom'{crop_hint} around target or trying Tab/Escape."
                        )
                    else:
                        out_text += (
                            f" | WARN: screen unchanged ({diff_pct:.2f}%) — "
                            "click may have missed, input not focused, or scroll reached limit."
                        )
                else:
                    self._unchanged_streak = 0
                    revisited = self._find_revisited_state(curr_thumb)
                    self._record_screen_thumb(curr_thumb)
                    self._last_screen_thumb = curr_thumb
                    metadata["unchanged_streak"] = 0
                    if revisited is not None:
                        self._oscillation_count += 1
                        metadata["loop_detected"] = True
                        metadata["loop_steps_ago"] = revisited
                        metadata["oscillation_count"] = self._oscillation_count
                        if self._oscillation_count >= 2:
                            out_text += (
                                f" | WARN: oscillation loop detected x{self._oscillation_count} "
                                f"(revisited state from {revisited} steps ago) — break the loop: "
                                "try action='zoom', scroll, keyboard navigation (Tab/Escape), or a different control."
                            )
                        else:
                            out_text += (
                                f" | WARN: screen returned to state from {revisited} steps ago "
                                "(possible loop) — verify progress or try a different UI action."
                            )
                    else:
                        self._oscillation_count = 0
                        metadata["loop_detected"] = False
                        metadata["loop_steps_ago"] = None
                        metadata["oscillation_count"] = 0
            else:
                if curr_thumb is not None:
                    self._record_screen_thumb(curr_thumb)
                    self._last_screen_thumb = curr_thumb
                metadata["screen_changed"] = None
                metadata["settle_retried"] = False
                metadata["unchanged_streak"] = self._unchanged_streak
                metadata["loop_detected"] = False
                metadata["loop_steps_ago"] = None
                metadata["oscillation_count"] = self._oscillation_count

            return ToolResult(
                output=out_text,
                images=(shot,),
                is_error=action_failed,
                metadata=metadata,
            )

        metadata["screenshot_captured"] = False
        metadata["screenshot_error"] = shot_err
        return ToolResult(
            output=f"{action_out} | screenshot_unavailable: {shot_err}",
            images=(),
            is_error=action_failed,
            metadata=metadata,
        )
