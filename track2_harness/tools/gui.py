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
import hashlib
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

_MUTATING_ACTIONS = frozenset(
    {"click", "double_click", "triple_click", "clear_and_type", "drag", "type_text", "key", "scroll", "wait"}
)
_POINTER_ACTIONS = frozenset({"click", "double_click", "triple_click", "clear_and_type", "drag", "scroll"})
_THUMB_SIZE = (160, 100)
_DEFAULT_MAX_BATCH_STEPS = 8
_MIN_MAX_BATCH_STEPS = 1
_HARD_MAX_BATCH_STEPS = 10

_GUI_LOCAL_HOST_RE = re.compile(r"\b([a-z0-9-]+(?:\.[a-z0-9-]+)*\.local)\b", re.IGNORECASE)
_SHELL_HTTP_CLIENT_RE = re.compile(
    r"\b(?:curl|wget|httpie|nc|ncat|telnet)\b"
    r"|\b(?:urllib\.request|urllib3|http\.client|aiohttp|urlopen|create_connection)\b"
    r"|\b(?:requests|httpx)\s*\.\s*(?:get|post|put|patch|delete|head|options|request|Session|Client|AsyncClient)\b"
    r"|\b(?:import|from)\s+(?:requests|httpx|urllib)\b",
    re.IGNORECASE,
)
_SHELL_X11_BYPASS_RE = re.compile(
    r"\b(?:xdotool|scrot|xclip|xsel)\b|\bimport\s+-window\b",
    re.IGNORECASE,
)
_OCTET = r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
_LAST_OCTET = r"(?:25[0-5]|2[0-4]\d|1?\d?\d|\$\{?[A-Za-z_]\w*\}?)"
_RFC1918_RE_STR = (
    rf"(?:10\.{_OCTET}\.{_OCTET}\.{_LAST_OCTET}"
    rf"|172\.(?:1[6-9]|2\d|3[01])\.{_OCTET}\.{_LAST_OCTET}"
    rf"|192\.168\.{_OCTET}\.{_LAST_OCTET})"
)
_SHELL_PRIVATE_IP_TARGET_RE = re.compile(
    rf"(?:https?://|//)({_RFC1918_RE_STR})(?::\d+|/|[\s'\"`)]|$)"
    rf"|['\"]({_RFC1918_RE_STR})['\"]\s*,\s*\d{{2,5}}\b"
    rf"|\b(?:nc|ncat|telnet)\s+(?:-[^\s]+\s+)*({_RFC1918_RE_STR})\s+\d{{2,5}}\b"
    rf"|\b(?:curl|wget)\b[^\n;|&]*?\s({_RFC1918_RE_STR}):\d{{2,5}}\b",
    re.IGNORECASE,
)
_SHELL_ETC_HOSTS_WRITE_RE = re.compile(
    r"(?:>>?|\btee\b[^\n;|&]*)\s*/etc/hosts\b"
    r"|open\s*\(\s*['\"]/etc/hosts['\"]\s*,\s*['\"][^'\"]*[wa+]",
    re.IGNORECASE,
)


def _clamp_max_batch_steps(max_batch_steps: int) -> int:
    return max(_MIN_MAX_BATCH_STEPS, min(_HARD_MAX_BATCH_STEPS, int(max_batch_steps)))


def _sub_action_item_schema() -> dict[str, object]:
    return {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": sorted(_MUTATING_ACTIONS)},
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
            },
            "wait_sec": {"type": "number", "default": 0.5},
        },
        "required": ["action"],
    }


def build_gui_action_spec(*, enable_batching: bool = True, max_batch_steps: int = _DEFAULT_MAX_BATCH_STEPS) -> ToolSpec:
    """Build feature-flagged OpenAI ToolSpec for `gui_action`."""
    limit = _clamp_max_batch_steps(max_batch_steps)
    action_enum = [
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
    ]
    description = (
        "GUI_ONLY dùng gui_action, cấm run_shell/xdotool/curl gui.local:8000 để truy cập GUI. "
        "click dùng x_norm,y_norm là hai số 0..1000. clear_and_type thêm text để ghi đè ô. "
        "HTTP scroll up/down amount 1..10. Tối đa 3 zoom/task. Đọc ảnh trả về ngay. "
        "Xác nhận bước hai nếu đúng yêu cầu, đủ bằng chứng và output thì finish_task ngay."
    )
    properties: dict[str, object] = {
        "action": {"type": "string", "enum": action_enum},
        "x_norm": {"type": "number", "minimum": 0, "maximum": 1000},
        "y_norm": {"type": "number", "minimum": 0, "maximum": 1000},
        "end_x_norm": {"type": "number", "minimum": 0, "maximum": 1000},
        "end_y_norm": {"type": "number", "minimum": 0, "maximum": 1000},
        "text": {"type": "string", "description": (
            "Nội dung nhập. Với click/scroll, dùng để ghi ngắn dữ kiện vừa đọc vào lịch sử "
            "trước khi chuyển trang, không gõ vào GUI. Không ghi bí mật."
        )},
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
        "enhance": {
            "type": "string",
            "enum": ["none", "auto", "red_stamp"],
            "default": "none",
            "description": (
                "Tùy chọn tăng tương phản khi action='zoom' (auto cho chữ mờ, red_stamp cho con dấu đỏ). "
                "Với ảnh tài liệu nhỏ: ưu tiên nút phóng to trong ứng dụng hoặc crop 1 vùng đủ rộng (vd 400×250px) "
                "thay vì cắt từng dòng nhỏ liên tiếp."
            ),
        },
        "wait_sec": {"type": "number", "default": 0.5},
    }
    if enable_batching:
        action_enum.append("batch")
        properties["actions"] = {
            "type": "array",
            "items": _sub_action_item_schema(),
            "minItems": 1,
            "maxItems": limit,
            "description": (
                f"Danh sách 1..{limit} bước thao tác an toàn khi action='batch' "
                "(ví dụ nhiều ô `clear_and_type` trên cùng form hoặc chuỗi lật trang ngắn). "
                "KHÔNG thêm 'screenshot' vào trong `actions` vì batch tự chụp ảnh cuối."
            ),
        }
        description += (
            f" Ưu tiên batch với actions gồm ≤{limit} clear_and_type trên form đã rõ. "
            "Chỉ thấy ảnh cuối, tách riêng Lưu/Xác nhận."
        )
    return ToolSpec(
        name="gui_action",
        description=description,
        parameters={
            "type": "object",
            "properties": properties,
            "required": ["action"],
        },
    )


GUI_ACTION_SPEC = build_gui_action_spec(enable_batching=True)


def detect_gui_only_shell_violation(
    command: str,
    *,
    gui_mode: GuiMode,
    reachable_services: Sequence[str] = (),
    probe_incomplete: bool = False,
) -> list[str]:
    """Return sorted `*.local` hosts that a `run_shell` HTTP/network command must not touch.

    - Only active when `gui_mode` is `"http"` or `"x11"`.
    - Requires an actual HTTP/network client token (`curl`, `wget`, `requests.get`,
      `urllib.request`, etc.) so local file reads mentioning URLs are never blocked.
    - `gui.local` is always blocked regardless of `reachable_services` or `probe_incomplete`.
    - Other `*.local` hosts are blocked only when absent from `reachable_services` and the
      Turn 0 service probe completed cleanly.
    """
    if gui_mode not in ("http", "x11") or not command:
        return []
    blocked: list[str] = []
    if _SHELL_X11_BYPASS_RE.search(command):
        blocked.append("x11-gui-shell")
    if _SHELL_ETC_HOSTS_WRITE_RE.search(command):
        blocked.append("etc-hosts-write")
    if _SHELL_HTTP_CLIENT_RE.search(command):
        hosts = sorted({match.lower() for match in _GUI_LOCAL_HOST_RE.findall(command)})
        if hosts:
            reachable_non_gui = {
                str(entry).strip().lower().split(":", 1)[0]
                for entry in reachable_services
                if str(entry).strip() and str(entry).strip().lower().split(":", 1)[0] != "gui.local"
            }
            for host in hosts:
                if host == "gui.local":
                    blocked.append(host)
                elif not probe_incomplete and host not in reachable_non_gui:
                    blocked.append(host)
        blocked.extend(
            next(g for g in m.groups() if g)
            for m in _SHELL_PRIVATE_IP_TARGET_RE.finditer(command)
        )
    return sorted(set(blocked))


def format_gui_only_block_message(blocked_hosts: Sequence[str], *, gui_mode: GuiMode) -> str:
    """Format a concise rejection message when `run_shell` targets GUI-only hosts."""
    host_list = ", ".join(blocked_hosts)
    return (
        f"[GUI_ONLY BLOCKED] Blocked run_shell HTTP/network access to [{host_list}] "
        f"(gui_mode={gui_mode!r}). Round 2 requires completing GUI-only services strictly via "
        "`gui_action` on the virtual screen — do not use curl/wget/Python HTTP clients against them. "
        "Local file reads under /app (PDFs, policies, outputs) remain allowed in run_shell."
    )


def _boxes_overlap_ratio(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    """Return intersection / min(area_a, area_b) to catch jittered or sub-cropped zooms."""
    ix0 = max(a[0], b[0])
    iy0 = max(a[1], b[1])
    ix1 = min(a[2], b[2])
    iy1 = min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max(1, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / float(min(area_a, area_b))


def _resolve_full_screen_norm(
    x_norm: float | None,
    y_norm: float | None,
    width: int,
    height: int,
    crop_box: tuple[int, int, int, int] | None,
) -> tuple[int, int] | None:
    """Map pointer coordinates (including zoomed `crop_box` clicks) to full-screen `0..1000`."""
    if x_norm is None or y_norm is None:
        return None
    px, py = norm_to_screen_px(x_norm, y_norm, width, height, crop_box)
    nx = int(round((px / max(1, width)) * 1000.0))
    ny = int(round((py / max(1, height)) * 1000.0))
    return (max(0, min(1000, nx)), max(0, min(1000, ny)))


def _record_region_hit(
    clusters: list[dict[str, int]],
    x_norm: int,
    y_norm: int,
    radius: int = 25,
) -> dict[str, int]:
    """Group `(x_norm, y_norm)` into an existing nearby cluster or create a new one."""
    for cluster in clusters:
        if abs(cluster["x_norm"] - x_norm) <= radius and abs(cluster["y_norm"] - y_norm) <= radius:
            count = cluster["count"]
            cluster["x_norm"] = int(round((cluster["x_norm"] * count + x_norm) / (count + 1)))
            cluster["y_norm"] = int(round((cluster["y_norm"] * count + y_norm) / (count + 1)))
            cluster["count"] = count + 1
            return cluster
    new_cluster = {"x_norm": int(x_norm), "y_norm": int(y_norm), "count": 1}
    clusters.append(new_cluster)
    return new_cluster


def _top_regions(clusters: list[dict[str, int]], limit: int = 4) -> list[dict[str, int]]:
    ordered = sorted(clusters, key=lambda c: (-c["count"], c["y_norm"], c["x_norm"]))
    return [dict(c) for c in ordered[: max(1, limit)]]


def _format_regions(clusters: Sequence[dict[str, int]], limit: int = 4) -> str:
    items = list(clusters)[: max(1, limit)]
    return ", ".join(f"({c['x_norm']}, {c['y_norm']}) x{c['count']}" for c in items)


def _to_optional_float(value: object, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a number, got {value!r}")
    return float(value)


def _to_int(value: object, field_name: str, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be an integer, got {value!r}")
    return int(value)


def _to_float(value: object, field_name: str, default: float) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a number, got {value!r}")
    return float(value)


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
    raw = (key or "").strip()
    if "+" not in raw and "-" in raw:
        hyphen_parts = [p.strip() for p in raw.split("-") if p.strip()]
        if len(hyphen_parts) >= 2 and hyphen_parts[0].lower() in _X11_MODIFIER_ALIASES:
            parts = hyphen_parts
        else:
            parts = [raw] if raw else []
    else:
        parts = [p.strip() for p in raw.split("+") if p.strip()]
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


def _x11_input(prefix: str, text: str) -> str:
    # Short numeric entries need no clipboard owner or Unicode key mapping.
    if len(text) <= 24 and re.fullmatch(r"[0-9]+(?:[.,][0-9]+)?", text):
        return f"{prefix}xdotool type --clearmodifiers --delay 25 -- {text}"
    return _build_x11_paste_cmd(prefix, shlex.quote(text))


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
            # Triple-click + Home/Shift+End clears single-line Tkinter Entry fields where Ctrl+A may be ignored.
            steps.append(
                f"{prefix}xdotool mousemove {px} {py} click --repeat 3 --delay 40 1 "
                f"&& sleep 0.04 && {prefix}xdotool key --clearmodifiers BackSpace && sleep 0.03"
            )
        steps.append(
            f"{prefix}xdotool key --clearmodifiers Home && sleep 0.02 "
            f"&& {prefix}xdotool key --clearmodifiers shift+End && sleep 0.02 "
            f"&& {prefix}xdotool key --clearmodifiers BackSpace && sleep 0.02"
        )
        # Follow with Ctrl+A + BackSpace to clear multi-line Chromium/GTK/Qt textareas cleanly.
        steps.append(
            f"{prefix}xdotool key --clearmodifiers ctrl+a && sleep 0.03 "
            f"&& {prefix}xdotool key --clearmodifiers BackSpace"
        )
        if text:
            steps.append(f"sleep 0.03 && ({_x11_input(prefix, text)})")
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
        return _x11_input(prefix, text or "")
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
        history_window: int = 24,
        enable_batching: bool = True,
        max_batch_steps: int = _DEFAULT_MAX_BATCH_STEPS,
        batch_step_delay_sec: float = 0.08,
        batch_unchanged_abort_streak: int = 2,
        region_cluster_radius: int = 25,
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
        self.enable_batching = bool(enable_batching)
        self.max_batch_steps = _clamp_max_batch_steps(max_batch_steps)
        self.batch_step_delay_sec = max(0.0, float(batch_step_delay_sec))
        self.batch_unchanged_abort_streak = max(1, int(batch_unchanged_abort_streak))
        self.region_cluster_radius = max(1, int(region_cluster_radius))
        self._last_screen_thumb: bytes | None = None
        self._unchanged_streak: int = 0
        self._screen_history: list[bytes] = []
        self._oscillation_count: int = 0
        self._no_progress_clusters: list[dict[str, int]] = []
        self._oscillation_clusters: list[dict[str, int]] = []
        self._last_pointer_norm: tuple[int, int] | None = None
        self._recent_revisited_window: list[bool] = []
        self._novel_screen_streak: int = 0
        self._recent_zoom_boxes: list[tuple[tuple[int, int, int, int], str]] = []
        self._consecutive_zooms: int = 0
        self._nav_click_clusters: list[dict[str, int]] = []
        self._lock = asyncio.Lock()
        self._zoom_total = 0
        self._refresh_after_wait = False
        self._last_click_image: bytes | None = None
        self._misses: list[tuple[bytes, tuple[int, int]]] = []
        self._dead_region_misses: list[tuple[int, int]] = []
        self._return_misses: list[bytes] = []
        self._http_new_tab_count: int = 0
        self._gui_turns = 0

    def _repeat_new_tab(self, action: str, key: str | None) -> bool:
        """Block repeated HTTP ctrl+t (opens blank new tabs instead of switching/closing)."""
        return (
            self.mode == "http"
            and action == "key"
            and _normalize_key_tokens(key or "") == ["ctrl", "t"]
            and self._http_new_tab_count >= 1
        )

    def _track_http_tab_key(self, action: str, key: str | None) -> None:
        if self.mode == "http" and action == "key":
            toks = _normalize_key_tokens(key or "")
            if toks == ["ctrl", "t"]:
                self._http_new_tab_count += 1
            elif toks == ["ctrl", "w"]:
                self._http_new_tab_count = max(0, self._http_new_tab_count - 1)

    def _blocked_http_save_shortcut(self, action: str, key: str | None) -> bool:
        """Block HTTP ctrl+s (opens sidecar Save dialog whose files never reach the task container)."""
        return (
            self.mode == "http"
            and action == "key"
            and _normalize_key_tokens(key or "") == ["ctrl", "s"]
        )

    def _repeat_return(self, action, key, screen, *, after=None):
        """Remember only HTTP Enter transitions with no new visual state."""
        if (self.mode != "http" or action != "key" or screen is None
                or _normalize_key_tokens(key or "") != ["Return"]):
            return False
        if after is not None:
            if (compute_diff_pct(screen, after) < self.unchanged_threshold_pct
                    or self._find_revisited_state(after) is not None):
                self._return_misses.append(screen)
                del self._return_misses[:-8]
            return False
        return sum(compute_diff_pct(old, screen) < self.unchanged_threshold_pct
                   for old in self._return_misses) >= 2

    def _locked_click(self, action, point, screen):
        if action != "click" or point is None or screen is None:
            return False
        if (
            sum(
                abs(point[0] - xy[0]) <= 18 and abs(point[1] - xy[1]) <= 18
                and compute_diff_pct(before, screen) < self.unchanged_threshold_pct
                for before, xy in self._misses
            )
            >= 2
        ):
            return True
        if (
            sum(
                abs(point[0] - xy[0]) <= 20 and abs(point[1] - xy[1]) <= 20
                for xy in self._dead_region_misses
            )
            >= 2
        ):
            return True
        if self._oscillation_count >= 3 and any(
            c["count"] >= 2
            and abs(point[0] - c["x_norm"]) <= 25
            and abs(point[1] - c["y_norm"]) <= 25
            for c in self._oscillation_clusters
        ):
            return True
        return False

    def _remember_click(self, action, point, before, after):
        if action != "click" or point is None or before is None or after is None:
            return
        diff = compute_diff_pct(before, after)
        revisited = self._find_revisited_state(after)
        if diff < self.unchanged_threshold_pct or revisited is not None:
            self._misses.append((before, point))
            del self._misses[:-10]
        if diff < self.unchanged_threshold_pct:
            self._dead_region_misses.append(point)
            del self._dead_region_misses[:-12]
        elif revisited is None:
            if diff >= 5.0:
                self._dead_region_misses.clear()
            else:
                self._dead_region_misses = [
                    xy for xy in self._dead_region_misses
                    if abs(point[0] - xy[0]) > 20 or abs(point[1] - xy[1]) > 20
                ]

    _change_plan = (
        "Repeated action blocked. Stop repeating this control/key. "
        "Press Ctrl+w to close an extra tab, Escape to dismiss dialogs, "
        "or use visible evidence already collected for the required output. "
        "Never claim an unverified change."
    )

    def _next_step_hint(self) -> str:
        # Never emit a success string that could be mistaken for screen evidence.
        if self.mode == "http":
            if self._gui_turns >= 22:
                return (" | Đã ≥22 lượt GUI. Ghi ngay đầu ra yêu cầu từ dữ kiện đã kiểm chứng. "
                        "Chỉ bổ sung mục thiếu, không lặp tải tệp. Kiểm tra lưu rồi finish_task khi đủ.")
            if self._oscillation_count >= 2:
                return (" | Dừng chuỗi lặp/đổi tab. Bấm Ctrl+w đóng tab phụ hoặc Escape thoát hộp thoại; "
                        "chốt dữ kiện đã có để lập đầu ra. Không tự suy diễn.")
            return (" | Trước khi bấm Duyệt/Từ chối/Gửi (không hoàn tác được): đối chiếu mã, điều khoản, "
                    "chứng từ và dùng python3 kiểm tra mọi điều kiện định lượng (ngày/hạn mức/số dư). "
                    "Sau xác nhận đọc trạng thái mới.")
        if self._oscillation_count:
            return (" | Trang có thể đã đọc. Dùng ghi chú text, chỉ tìm mục còn thiếu. "
                    "Đủ dữ kiện → batch clear_and_type, kiểm tra rồi Lưu một lần.")
        return (" | Xác nhận thao tác nếu đúng. Ghi text='trang, dữ kiện' trước khi chuyển; "
                "đi một chiều, đủ trang + thấy báo lưu thành công → finish_task ngay.")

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

    def _record_revisit_flag(self, revisited: bool) -> None:
        self._recent_revisited_window.append(revisited)
        if len(self._recent_revisited_window) > 16:
            del self._recent_revisited_window[:-16]

    def _apply_screen_feedback(
        self,
        *,
        action: str,
        out_text: str,
        metadata: dict[str, object],
        diff_pct: float,
        screen_changed: bool,
        curr_thumb: bytes,
        pointer_norm: tuple[int, int] | None,
        skip_no_progress_record: bool = False,
    ) -> str:
        """Update screen-diff / oscillation state, populate metadata, and append warnings."""
        metadata["screen_diff_pct"] = round(diff_pct, 4)
        metadata["screen_changed"] = screen_changed
        metadata["oscillation_loop_escalated"] = False
        metadata["repeated_regions"] = []

        if action == "wait":
            self._refresh_after_wait = True
            if screen_changed:
                self._record_screen_thumb(curr_thumb)
            self._last_screen_thumb = curr_thumb
            metadata["unchanged_streak"] = self._unchanged_streak
            metadata["loop_detected"] = False
            metadata["loop_steps_ago"] = None
            metadata["oscillation_count"] = self._oscillation_count
            metadata["no_progress_regions"] = _top_regions(self._no_progress_clusters)
            return out_text

        if not screen_changed:
            self._last_screen_thumb = curr_thumb
            self._unchanged_streak += 1
            self._novel_screen_streak = 0
            dead_cluster: dict[str, int] | None = None
            if pointer_norm is not None and not skip_no_progress_record:
                dead_cluster = _record_region_hit(
                    self._no_progress_clusters,
                    pointer_norm[0],
                    pointer_norm[1],
                    radius=self.region_cluster_radius,
                )
            elif pointer_norm is not None:
                # Retrieve matching cluster count already logged during batch sub-steps.
                for c in self._no_progress_clusters:
                    if (
                        abs(c["x_norm"] - pointer_norm[0]) <= self.region_cluster_radius
                        and abs(c["y_norm"] - pointer_norm[1]) <= self.region_cluster_radius
                    ):
                        dead_cluster = c
                        break
            metadata["unchanged_streak"] = self._unchanged_streak
            metadata["loop_detected"] = False
            metadata["loop_steps_ago"] = None
            metadata["oscillation_count"] = self._oscillation_count
            metadata["no_progress_regions"] = _top_regions(self._no_progress_clusters)
            if self._unchanged_streak >= 2:
                crop_hint = ""
                if pointer_norm is not None and self._zoom_total < 3:
                    tx, ty = norm_to_screen_px(pointer_norm[0], pointer_norm[1], self.width, self.height)
                    suggested_crop = _derive_zoom_crop_box_from_px(tx, ty, self.width, self.height)
                    metadata["suggested_zoom_crop_box"] = suggested_crop
                    crop_hint = f" with crop_box={list(suggested_crop)}"
                out_text += (
                    f" | WARN: screen unchanged x{self._unchanged_streak} ({diff_pct:.2f}%) — "
                    + (f"try action='zoom'{crop_hint} or Tab/Escape." if self._zoom_total < 3
                       else "No zoom left. Use Tab/Escape or a different control.")
                )
            else:
                out_text += (
                    f" | WARN: screen unchanged ({diff_pct:.2f}%) — "
                    "click may have missed, input not focused, or scroll reached limit."
                )
            if dead_cluster is not None and dead_cluster["count"] >= 2:
                out_text += (
                    f" Repeated dead region: ({dead_cluster['x_norm']}, {dead_cluster['y_norm']}) "
                    f"x{dead_cluster['count']} — stop clicking this spot."
                )
            if pointer_norm is not None:
                self._last_pointer_norm = pointer_norm
            return out_text

        # Screen changed — clear stale repeated-zoom cache
        self._recent_zoom_boxes.clear()
        self._consecutive_zooms = 0
        self._unchanged_streak = 0
        revisited = self._find_revisited_state(curr_thumb)
        self._record_screen_thumb(curr_thumb)
        self._last_screen_thumb = curr_thumb
        metadata["unchanged_streak"] = 0

        if pointer_norm is not None:
            nav_cluster = _record_region_hit(
                self._nav_click_clusters,
                pointer_norm[0],
                pointer_norm[1],
                radius=self.region_cluster_radius,
            )
        else:
            nav_cluster = None

        if (action != "scroll" and diff_pct >= 5.0) or (
            action == "scroll" and diff_pct >= 10.0
        ):
            self._dead_region_misses.clear()

        if revisited is not None:
            self._oscillation_count += 1
            self._novel_screen_streak = 0
            self._record_revisit_flag(True)
            if self._oscillation_count == 1 and self._last_pointer_norm is not None:
                _record_region_hit(
                    self._oscillation_clusters,
                    self._last_pointer_norm[0],
                    self._last_pointer_norm[1],
                    radius=self.region_cluster_radius,
                )
            if pointer_norm is not None:
                _record_region_hit(
                    self._oscillation_clusters,
                    pointer_norm[0],
                    pointer_norm[1],
                    radius=self.region_cluster_radius,
                )
            repeated_regions = _top_regions(self._oscillation_clusters)
            escalated = self._oscillation_count >= 3 or sum(self._recent_revisited_window) >= 3
            metadata["loop_detected"] = True
            metadata["loop_steps_ago"] = revisited
            metadata["oscillation_count"] = self._oscillation_count
            metadata["oscillation_loop_escalated"] = escalated
            metadata["repeated_regions"] = repeated_regions
            metadata["no_progress_regions"] = _top_regions(self._no_progress_clusters)
            if escalated:
                metadata["escalation_reason"] = "oscillation_loop_ge_3"
                region_note = (
                    f"Repeated regions to STOP CLICKING: {_format_regions(repeated_regions)}. "
                    if repeated_regions
                    else "STOP repeating the same recent navigation controls. "
                )
                out_text += (
                    f" | WARN: oscillation loop ESCALATED x{self._oscillation_count} "
                    f"(revisited state from {revisited} steps ago) — {region_note}"
                    "Switch strategy now: use search/filter input, press Ctrl+F, "
                    "scroll the main list/table, use data from the pages already read, "
                    "or switch to a different tab/section."
                )
            elif self._oscillation_count >= 2:
                out_text += (
                    f" | WARN: oscillation loop detected x{self._oscillation_count} "
                    f"(revisited state from {revisited} steps ago) — break the loop: "
                    "use already read values, Tab/Escape or a different control."
                )
            else:
                out_text += (
                    f" | WARN: screen returned to state from {revisited} steps ago "
                    "(possible loop) — verify progress or try a different UI action."
                )
        else:
            self._oscillation_count = 0
            self._record_revisit_flag(False)
            self._novel_screen_streak += 1
            if self._novel_screen_streak >= 2:
                self._oscillation_clusters.clear()
                self._no_progress_clusters.clear()
            metadata["loop_detected"] = False
            metadata["loop_steps_ago"] = None
            metadata["oscillation_count"] = 0
            metadata["no_progress_regions"] = _top_regions(self._no_progress_clusters)
            if nav_cluster is not None and nav_cluster["count"] >= 6:
                out_text += (
                    f" | Tip: clicked ({nav_cluster['x_norm']}, {nav_cluster['y_norm']}) "
                    f"x{nav_cluster['count']} — if flipping multiple pages, use action='batch' "
                    "or check search/filter/scroll instead of single-stepping."
                )

        if pointer_norm is not None:
            self._last_pointer_norm = pointer_norm
        return out_text

    async def _capture_screenshot(
        self,
        env: EnvAdapter,
        *,
        action_label: str,
        crop_box: tuple[int, int, int, int] | None = None,
        enhance: Literal["none", "auto", "red_stamp"] = "none",
    ) -> tuple[ImagePayload | None, tuple[int, int] | None, bytes | None, str | None]:
        """Capture current desktop screenshot via HTTP/X11, encode on host, and never leak base64."""
        cmd = build_screenshot_command(self.mode, self.screenshot_remote_path)
        try:
            res = await env.exec(cmd, timeout_sec=15)
        except BaseException:
            await self._cleanup_shot(env)
            raise
        if res.exit_code != 0:
            await self._cleanup_shot(env)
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
                await self._cleanup_shot(env)

            try:
                with Image.open(local_file) as raw:
                    oriented = ImageOps.exif_transpose(raw)
                    orig_w, orig_h = oriented.size
                    curr_thumb = compute_image_thumb(oriented) if crop_box is None else None
                self.width, self.height = orig_w, orig_h
                effective_zoom_scale = self.zoom_scale
                if crop_box is not None:
                    cw = max(1, crop_box[2] - crop_box[0])
                    ch = max(1, crop_box[3] - crop_box[1])
                    if cw < 360 or ch < 120:
                        max_fit = min(self.max_edge / float(cw), self.max_edge / float(ch))
                        effective_zoom_scale = min(4.0, max(self.zoom_scale, max_fit))
                payload = encode_image_file(
                    local_file,
                    crop_box=crop_box,
                    zoom_scale=effective_zoom_scale,
                    max_edge=self.max_edge,
                    source_ref=f"gui:{self.mode}:{action_label}",
                    prefer_jpeg_over_bytes=self.prefer_jpeg_over_bytes,
                    jpeg_quality=self.jpeg_quality,
                    enhance=enhance,
                )
            except (FileNotFoundError, UnidentifiedImageError, OSError, ValueError) as exc:
                return None, None, None, f"invalid screenshot image: {exc}"

        return payload, (orig_w, orig_h), curr_thumb, None

    async def _cleanup_shot(self, env: EnvAdapter) -> None:
        try:
            await env.exec(f"rm -f {shlex.quote(self.screenshot_remote_path)}", timeout_sec=10)
        except Exception:
            pass

    async def _execute_single_mutating_action(
        self,
        env: EnvAdapter,
        action: str,
        *,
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
    ) -> tuple[bool, str, dict[str, object]]:
        """Execute a single validated mutating action over X11 or HTTP Desktop."""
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
            metadata: dict[str, object] = {"mode": "x11", "action": action, "command": cmd}
            res = await env.exec(cmd, timeout_sec=15)
            action_failed = res.exit_code != 0 or bool(getattr(res, "timed_out", False))
            action_out = f"[x11 {action} exit={res.exit_code}] {res.stdout or res.stderr}".strip()
            return action_failed, action_out, metadata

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
            crop_box=crop_box,
            wait_sec=wait_sec,
        )
        metadata = {"mode": "http", "action": action}
        if len(payloads) == 1:
            metadata["payload"] = payloads[0]
        else:
            metadata["payloads"] = payloads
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
        action_out = f"[http_gui {action} exit={last_exit}{http_status_part}] {body_out or err_text}".strip()
        return action_failed, action_out, metadata

    def _validate_batch_steps(
        self,
        actions: Sequence[dict[str, object]] | None,
    ) -> tuple[list[dict[str, object]] | None, ToolResult | None]:
        if not isinstance(actions, Sequence) or isinstance(actions, (str, bytes)) or len(actions) == 0:
            return None, ToolResult(
                output=f"[gui {self.mode} batch] actions must be a non-empty list of action objects.",
                is_error=True,
                metadata={
                    "mode": self.mode,
                    "action": "batch",
                    "executed_steps": 0,
                    "completed_steps": 0,
                    "stopped_reason": "invalid_batch",
                },
            )
        if len(actions) > self.max_batch_steps:
            return None, ToolResult(
                output=(
                    f"[gui {self.mode} batch] batch size {len(actions)} exceeds "
                    f"max_batch_steps={self.max_batch_steps}; split into smaller batches."
                ),
                is_error=True,
                metadata={
                    "mode": self.mode,
                    "action": "batch",
                    "max_batch_steps": self.max_batch_steps,
                    "total_steps": len(actions),
                    "executed_steps": 0,
                    "completed_steps": 0,
                    "skipped_steps": len(actions),
                    "stopped_reason": "batch_limit_exceeded",
                },
            )

        validated: list[dict[str, object]] = []
        for idx, raw_step in enumerate(actions, start=1):
            if not isinstance(raw_step, dict):
                return None, ToolResult(
                    output=f"[gui {self.mode} batch] step {idx} must be an object, got {type(raw_step).__name__}.",
                    is_error=True,
                    metadata={
                        "mode": self.mode,
                        "action": "batch",
                        "total_steps": len(actions),
                        "executed_steps": 0,
                        "completed_steps": 0,
                        "skipped_steps": len(actions),
                        "stopped_reason": "invalid_batch_step",
                    },
                )
            sub_action = str(raw_step.get("action", "")).strip()
            if sub_action not in _MUTATING_ACTIONS:
                return None, ToolResult(
                    output=(
                        f"[gui {self.mode} batch] step {idx} action {sub_action!r} is not allowed in batch; "
                        f"allowed: {sorted(_MUTATING_ACTIONS)}."
                    ),
                    is_error=True,
                    metadata={
                        "mode": self.mode,
                        "action": "batch",
                        "total_steps": len(actions),
                        "executed_steps": 0,
                        "completed_steps": 0,
                        "skipped_steps": len(actions),
                        "stopped_reason": "invalid_batch_step",
                    },
                )
            try:
                norm_crop = _normalize_crop_box(raw_step.get("crop_box"), width=self.width, height=self.height)
                step_spec: dict[str, object] = {
                    "action": sub_action,
                    "x_norm": _to_optional_float(raw_step.get("x_norm"), "x_norm"),
                    "y_norm": _to_optional_float(raw_step.get("y_norm"), "y_norm"),
                    "end_x_norm": _to_optional_float(raw_step.get("end_x_norm"), "end_x_norm"),
                    "end_y_norm": _to_optional_float(raw_step.get("end_y_norm"), "end_y_norm"),
                    "text": None if raw_step.get("text") is None else str(raw_step.get("text")),
                    "key": None if raw_step.get("key") is None else str(raw_step.get("key")),
                    "direction": None if raw_step.get("direction") is None else str(raw_step.get("direction")),
                    "amount": _to_int(raw_step.get("amount"), "amount", 3),
                    "crop_box": norm_crop,
                    "wait_sec": _to_float(raw_step.get("wait_sec"), "wait_sec", 0.5),
                }
                if self.mode == "x11":
                    build_x11_command(
                        sub_action,
                        width=self.width,
                        height=self.height,
                        x_norm=step_spec["x_norm"],  # type: ignore[arg-type]
                        y_norm=step_spec["y_norm"],  # type: ignore[arg-type]
                        end_x_norm=step_spec["end_x_norm"],  # type: ignore[arg-type]
                        end_y_norm=step_spec["end_y_norm"],  # type: ignore[arg-type]
                        text=step_spec["text"],  # type: ignore[arg-type]
                        key=step_spec["key"],  # type: ignore[arg-type]
                        direction=step_spec["direction"],  # type: ignore[arg-type]
                        amount=step_spec["amount"],  # type: ignore[arg-type]
                        crop_box=norm_crop,
                        wait_sec=step_spec["wait_sec"],  # type: ignore[arg-type]
                    )
                else:
                    build_http_action_sequence(
                        sub_action,
                        width=self.width,
                        height=self.height,
                        x_norm=step_spec["x_norm"],  # type: ignore[arg-type]
                        y_norm=step_spec["y_norm"],  # type: ignore[arg-type]
                        end_x_norm=step_spec["end_x_norm"],  # type: ignore[arg-type]
                        end_y_norm=step_spec["end_y_norm"],  # type: ignore[arg-type]
                        text=step_spec["text"],  # type: ignore[arg-type]
                        key=step_spec["key"],  # type: ignore[arg-type]
                        direction=step_spec["direction"],  # type: ignore[arg-type]
                        amount=step_spec["amount"],  # type: ignore[arg-type]
                        crop_box=norm_crop,
                        wait_sec=step_spec["wait_sec"],  # type: ignore[arg-type]
                    )
            except ValueError as exc:
                return None, ToolResult(
                    output=f"[gui {self.mode} batch] invalid step {idx} ({sub_action}): {exc}",
                    is_error=True,
                    metadata={
                        "mode": self.mode,
                        "action": "batch",
                        "total_steps": len(actions),
                        "executed_steps": 0,
                        "completed_steps": 0,
                        "skipped_steps": len(actions),
                        "stopped_reason": "invalid_batch_step",
                    },
                )
            validated.append(step_spec)
        return validated, None

    async def _run_batch(
        self,
        env: EnvAdapter,
        actions: Sequence[dict[str, object]] | None,
    ) -> ToolResult:
        if not self.enable_batching:
            return ToolResult(
                output=f"[gui {self.mode} batch] batching is disabled (enable_batching=False).",
                is_error=True,
                metadata={
                    "mode": self.mode,
                    "action": "batch",
                    "batch_disabled": True,
                    "executed_steps": 0,
                    "completed_steps": 0,
                },
            )

        validated_steps, validation_err = self._validate_batch_steps(actions)
        if validation_err is not None or validated_steps is None:
            return validation_err  # type: ignore[return-value]

        total_steps = len(validated_steps)
        batch_start_thumb = self._last_screen_thumb
        step_prev_thumb = self._last_screen_thumb
        batch_unchanged_streak = 0
        executed_steps = 0
        completed_steps = 0
        stopped_reason: str | None = None
        failed_step: int | None = None
        last_error_detail = ""
        step_results: list[dict[str, object]] = []
        step_tokens: list[str] = []
        last_shot: ImagePayload | None = None
        last_size: tuple[int, int] | None = None
        last_thumb: bytes | None = None
        last_shot_err: str | None = None
        last_pointer_norm: tuple[int, int] | None = None
        recorded_no_progress_in_batch = False

        for idx, spec in enumerate(validated_steps, start=1):
            sub_action = str(spec["action"])
            sub_crop: tuple[int, int, int, int] | None = spec["crop_box"]  # type: ignore[assignment]
            ptr_norm = (
                _resolve_full_screen_norm(
                    spec["x_norm"],  # type: ignore[arg-type]
                    spec["y_norm"],  # type: ignore[arg-type]
                    self.width,
                    self.height,
                    sub_crop,
                )
                if sub_action in _POINTER_ACTIONS
                else None
            )
            if (self._locked_click(sub_action, ptr_norm, step_prev_thumb)
                    or self._repeat_return(sub_action, spec.get("key"), step_prev_thumb)
                    or self._repeat_new_tab(sub_action, spec.get("key"))
                    or self._blocked_http_save_shortcut(sub_action, spec.get("key"))):
                stopped_reason, failed_step = "repeat_blocked", idx
                break
            if idx > 1 and self.batch_step_delay_sec > 0:
                await asyncio.sleep(self.batch_step_delay_sec)
            step_failed, step_out, step_meta = await self._execute_single_mutating_action(
                env,
                sub_action,
                x_norm=spec["x_norm"],  # type: ignore[arg-type]
                y_norm=spec["y_norm"],  # type: ignore[arg-type]
                text=spec["text"],  # type: ignore[arg-type]
                key=spec["key"],  # type: ignore[arg-type]
                direction=spec["direction"],  # type: ignore[arg-type]
                amount=spec["amount"],  # type: ignore[arg-type]
                end_x_norm=spec["end_x_norm"],  # type: ignore[arg-type]
                end_y_norm=spec["end_y_norm"],  # type: ignore[arg-type]
                crop_box=sub_crop,
                wait_sec=spec["wait_sec"],  # type: ignore[arg-type]
            )
            executed_steps = idx
            if ptr_norm is not None:
                last_pointer_norm = ptr_norm

            if step_failed:
                stopped_reason = "step_error"
                failed_step = idx
                last_error_detail = step_out
                step_tokens.append(f"{idx}:{sub_action}=ERROR")
                step_results.append(
                    {
                        "step": idx,
                        "action": sub_action,
                        "ok": False,
                        "output": step_out,
                        "http_status": step_meta.get("http_status"),
                    }
                )
                break

            completed_steps = idx
            self._track_http_tab_key(sub_action, spec.get("key"))
            step_tokens.append(f"{idx}:{sub_action}=ok")
            step_entry: dict[str, object] = {"step": idx, "action": sub_action, "ok": True}

            shot, shot_size, curr_thumb, shot_err = await self._capture_screenshot(
                env,
                action_label=f"batch_s{idx}_{sub_action}",
                crop_box=None,
            )
            last_shot, last_size, last_thumb, last_shot_err = shot, shot_size, curr_thumb, shot_err
            if shot is None:
                # A click may have triggered a confirmation. Do not replay it or
                # send the rest of a sequence without an intermediate frame.
                step_entry["screenshot_captured"] = False
                step_results.append(step_entry)
                stopped_reason = "capture_failed"
                self._last_screen_thumb = None
                break
            self._remember_click(sub_action, ptr_norm, step_prev_thumb, curr_thumb)
            self._repeat_return(sub_action, spec.get("key"), step_prev_thumb, after=curr_thumb)

            if sub_action != "wait" and step_prev_thumb is not None and curr_thumb is not None:
                step_diff = compute_diff_pct(step_prev_thumb, curr_thumb)
                step_entry["screen_diff_pct"] = round(step_diff, 4)
                if step_diff < self.unchanged_threshold_pct:
                    batch_unchanged_streak += 1
                    if ptr_norm is not None:
                        _record_region_hit(
                            self._no_progress_clusters,
                            ptr_norm[0],
                            ptr_norm[1],
                            radius=self.region_cluster_radius,
                        )
                        recorded_no_progress_in_batch = True
                    if idx < total_steps and batch_unchanged_streak >= self.batch_unchanged_abort_streak:
                        stopped_reason = "screen_unchanged"
                        step_results.append(step_entry)
                        break
                else:
                    batch_unchanged_streak = 0

            step_results.append(step_entry)
            if curr_thumb is not None:
                step_prev_thumb = curr_thumb

        if stopped_reason == "step_error":
            if self.post_action_delay_sec > 0:
                await asyncio.sleep(self.post_action_delay_sec)
            last_shot, last_size, last_thumb, last_shot_err = await self._capture_screenshot(
                env,
                action_label=f"batch_error_s{failed_step}",
                crop_box=None,
            )

        skipped_steps = max(0, total_steps - executed_steps)
        metadata: dict[str, object] = {
            "mode": self.mode,
            "action": "batch",
            "total_steps": total_steps,
            "executed_steps": executed_steps,
            "completed_steps": completed_steps,
            "skipped_steps": skipped_steps,
            "stopped_reason": stopped_reason,
            "failed_step": failed_step,
            "step_results": step_results,
            "oscillation_loop_escalated": False,
            "repeated_regions": [],
            "no_progress_regions": _top_regions(self._no_progress_clusters),
        }

        status_part = f"completed={completed_steps}/{total_steps} [{', '.join(step_tokens)}]"
        if stopped_reason == "step_error":
            status_part += f" | ABORTED at step {failed_step} (step_error): {last_error_detail}"
        elif stopped_reason == "screen_unchanged":
            status_part += (
                f" | ABORTED after step {executed_steps} (screen_unchanged x{batch_unchanged_streak}); "
                f"skipped={skipped_steps} remaining step(s)."
            )
        if skipped_steps > 0 and stopped_reason == "step_error":
            status_part += f" | skipped={skipped_steps} remaining step(s)."

        out_text = f"[gui {self.mode} batch] {status_part}"
        if stopped_reason == "capture_failed":
            out_text += f" | skipped={skipped_steps}. Take a screenshot before continuing. Do not replay."
        if stopped_reason == "repeat_blocked":
            out_text += " | " + self._change_plan
            if not executed_steps:
                return ToolResult(output=out_text, is_error=True, metadata=metadata)
        elif last_shot is not None:
            out_text += self._next_step_hint()
        if last_shot is not None:
            sw, sh = last_size or (self.width, self.height)
            metadata["screenshot_captured"] = True
            metadata["screen_size"] = (sw, sh)
            metadata["crop_box"] = None
            out_text += f" | screenshot={last_shot.width}x{last_shot.height} (screen={sw}x{sh})"
            if batch_start_thumb is not None and last_thumb is not None:
                diff_pct = compute_diff_pct(batch_start_thumb, last_thumb)
                screen_changed = diff_pct >= self.unchanged_threshold_pct
                batch_has_non_wait = any(str(s["action"]) != "wait" for s in validated_steps[:executed_steps])
                out_text = self._apply_screen_feedback(
                    action="batch" if batch_has_non_wait else "wait",
                    out_text=out_text,
                    metadata=metadata,
                    diff_pct=diff_pct,
                    screen_changed=screen_changed,
                    curr_thumb=last_thumb,
                    pointer_norm=last_pointer_norm,
                    skip_no_progress_record=recorded_no_progress_in_batch,
                )
            else:
                if last_thumb is not None:
                    self._record_screen_thumb(last_thumb)
                    self._last_screen_thumb = last_thumb
                metadata["screen_changed"] = None
                metadata["unchanged_streak"] = self._unchanged_streak
                metadata["loop_detected"] = False
                metadata["loop_steps_ago"] = None
                metadata["oscillation_count"] = self._oscillation_count
            return ToolResult(
                output=out_text,
                images=(last_shot,),
                is_error=stopped_reason in ("step_error", "repeat_blocked"),
                metadata=metadata,
            )

        metadata["screenshot_captured"] = False
        metadata["screenshot_error"] = last_shot_err
        return ToolResult(
            output=f"{out_text} | screenshot_unavailable: {last_shot_err}",
            images=(),
            is_error=True,
            metadata=metadata,
        )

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
        actions: Sequence[dict[str, object]] | None = None,
        enhance: Literal["none", "auto", "red_stamp"] = "none",
    ) -> ToolResult:
        async with self._lock:
            self._gui_turns += 1
            if action not in ("click", "zoom"):
                self._refresh_after_wait = False
            if action != "click":
                self._last_click_image = None
            return await self._act_unlocked(
                env,
                action,
                x_norm=x_norm,
                y_norm=y_norm,
                text=None if action in ("click", "scroll") else text,
                key=key,
                direction=direction,
                amount=amount,
                end_x_norm=end_x_norm,
                end_y_norm=end_y_norm,
                crop_box=crop_box,
                wait_sec=wait_sec,
                actions=actions,
                enhance=enhance,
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
        actions: Sequence[dict[str, object]] | None = None,
        enhance: Literal["none", "auto", "red_stamp"] = "none",
    ) -> ToolResult:
        if action == "batch":
            return await self._run_batch(env, actions)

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
                if (
                    self._last_screen_thumb is not None
                    and compute_diff_pct(self._last_screen_thumb, curr_thumb) >= 5.0
                ):
                    self._dead_region_misses.clear()
                self._record_screen_thumb(curr_thumb)
            self._last_screen_thumb = curr_thumb
            self._unchanged_streak = 0
            self._oscillation_count = 0
            self._oscillation_clusters.clear()
            self._last_pointer_norm = None
            self._recent_revisited_window.clear()
            self._novel_screen_streak = 0
            self._recent_zoom_boxes.clear()
            self._consecutive_zooms = 0
            self._nav_click_clusters.clear()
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
            if self._zoom_total >= 3:
                return ToolResult(
                    output="Zoom limit reached. Use the previous image, scroll or Tab. Escape unwanted Save dialogs.",
                    is_error=True, metadata={"action": "zoom", "zoom_limit": True, "mode": self.mode},
                )
            if norm_crop is None:
                if x_norm is not None and y_norm is not None:
                    norm_crop = _derive_zoom_crop_box(x_norm, y_norm, self.width, self.height)
                else:
                    return ToolResult(
                        output="zoom requires crop_box=[x0, y0, x1, y1] or (x_norm, y_norm).",
                        is_error=True,
                        metadata={"mode": self.mode, "action": "zoom"},
                    )
            enh = str(enhance or "none").strip().lower()
            if enh not in ("none", "auto", "red_stamp"):
                return ToolResult(
                    output=f"[gui {self.mode} zoom] invalid enhance={enhance!r}; expected 'none', 'auto', or 'red_stamp'.",
                    is_error=True,
                    metadata={"mode": self.mode, "action": "zoom", "crop_box": norm_crop},
                )
            payload, screen_size, _thumb, err = await self._capture_screenshot(
                env,
                action_label="zoom",
                crop_box=norm_crop,
                enhance=enh,  # type: ignore[arg-type]
            )
            if err or payload is None:
                return ToolResult(
                    output=f"[gui {self.mode} zoom error] {err}",
                    is_error=True,
                    metadata={"mode": self.mode, "action": "zoom", "crop_box": norm_crop},
                )
            self._unchanged_streak = 0
            self._consecutive_zooms += 1
            self._zoom_total += 1
            zoom_key = (norm_crop, enh)
            repeated_zoom = any(
                prev_enh == enh and _boxes_overlap_ratio(norm_crop, prev_box) >= 0.45
                for prev_box, prev_enh in self._recent_zoom_boxes
            )
            self._recent_zoom_boxes.append(zoom_key)
            if len(self._recent_zoom_boxes) > 10:
                del self._recent_zoom_boxes[:-10]
            zoom_loop_escalated = self._consecutive_zooms >= 3
            crop_h = max(1, norm_crop[3] - norm_crop[1])
            sw, sh = screen_size or (self.width, self.height)
            out_msg = (
                f"[gui {self.mode} zoom] {payload.width}x{payload.height} "
                f"(screen={sw}x{sh}, crop_box={list(payload.crop_box) if payload.crop_box else None}, enhance={enh}). "
                f"Pass this crop_box back when clicking in the zoomed view. Zoom remaining: {3 - self._zoom_total}."
            )
            if self._zoom_total == 3:
                out_msg += " No more zoom. Use the visible data or navigate in the app."
            if repeated_zoom:
                out_msg += (
                    " | WARN: repeated zoom on same/overlapping crop_box — you already received this crop; "
                    "do NOT zoom this region again. Use the visible data or move to the next page/item."
                )
            if zoom_loop_escalated:
                out_msg += (
                    f" | WARN: zoom loop ESCALATED (x{self._consecutive_zooms} consecutive zooms without changing screen) — "
                    "STOP calling action='zoom'! Click an in-app Zoom/navigation button on the toolbar, "
                    "proceed with what is visible, or move to the next page/form."
                )
            if (repeated_zoom or zoom_loop_escalated) and crop_h < 35:
                out_msg += (
                    " Tip: Cropping a tiny strip (<35px tall) cannot invent missing pixels — "
                    "click an in-app Zoom+/Phóng to button for a larger view "
                    "instead of slicing line-by-line."
                )
            return ToolResult(
                output=out_msg,
                images=(payload,),
                metadata={
                    "mode": self.mode,
                    "action": "zoom",
                    "crop_box": payload.crop_box,
                    "enhance": enh,
                    "repeated_zoom": repeated_zoom,
                    "consecutive_zooms": self._consecutive_zooms,
                    "zoom_loop_escalated": zoom_loop_escalated,
                    "screen_size": (sw, sh),
                    "width": payload.width,
                    "height": payload.height,
                },
            )

        # Mutating actions (click, double_click, triple_click, clear_and_type, drag, type_text, key, scroll, wait)
        pointer_norm = (
            _resolve_full_screen_norm(x_norm, y_norm, self.width, self.height, norm_crop)
            if action in _POINTER_ACTIONS
            else None
        )
        refresh = self._refresh_after_wait
        self._refresh_after_wait = False
        if self._blocked_http_save_shortcut(action, key):
            return ToolResult(
                output=(
                    "Blocked ctrl+s on HTTP GUI: files saved in the gui.local browser NEVER appear "
                    "in the task container. Read PDFs/attachments directly in the browser tab "
                    "(scroll or in-app zoom) instead of saving."
                ),
                is_error=True,
                metadata={
                    "mode": self.mode,
                    "action": action,
                    "repeat_blocked": True,
                    "save_shortcut_blocked": True,
                    "screen_changed": None,
                    "screen_diff_pct": None,
                    "unchanged_streak": self._unchanged_streak,
                },
            )
        if self._repeat_new_tab(action, key):
            return ToolResult(
                output=(
                    "Blocked repeated ctrl+t (opens a blank new tab, NOT closing/switching tabs). "
                    "Press ctrl+w to close a sub-tab, ctrl+tab to switch tabs, or Home/scroll up "
                    "to find links on the current page."
                ),
                is_error=True,
                metadata={
                    "mode": self.mode,
                    "action": action,
                    "repeat_blocked": True,
                    "new_tab_blocked": True,
                    "screen_changed": None,
                    "screen_diff_pct": None,
                    "unchanged_streak": self._unchanged_streak,
                },
            )
        if (self._locked_click(action, pointer_norm, self._last_screen_thumb)
                or self._repeat_return(action, key, self._last_screen_thumb)):
            meta = {"mode": self.mode, "action": action, "repeat_blocked": True,
                    "screen_changed": None, "screen_diff_pct": None,
                    "unchanged_streak": self._unchanged_streak}
            if refresh:
                # A delayed dialog can replace the old target. Observe without clicking it.
                shot, _, thumb, err = await self._capture_screenshot(env, action_label="retry_check")
                if not err and shot is not None and thumb is not None and self._last_screen_thumb is not None:
                    diff = compute_diff_pct(self._last_screen_thumb, thumb)
                    changed = diff >= self.unchanged_threshold_pct
                    meta.update(screen_changed=changed, screen_diff_pct=round(diff, 4))
                    if changed:
                        self._unchanged_streak = 0
                        self._dead_region_misses.clear()
                        self._last_screen_thumb = thumb
                        self._record_screen_thumb(thumb)
                        self._recent_zoom_boxes.clear()
                        self._consecutive_zooms = 0
                        meta["unchanged_streak"] = 0
                        return ToolResult(output="Screen changed after wait. Click skipped. Verify new screen.",
                                          images=(shot,), is_error=True, metadata=meta)
            return ToolResult(output=self._change_plan, is_error=True, metadata=meta)
        try:
            action_failed, action_out, metadata = await self._execute_single_mutating_action(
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
                crop_box=norm_crop,
                wait_sec=wait_sec,
            )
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

                if not action_failed:
                    self._remember_click(action, pointer_norm, prev_thumb, curr_thumb)
                    self._repeat_return(action, key, prev_thumb, after=curr_thumb)
                    self._track_http_tab_key(action, key)
                out_text = self._apply_screen_feedback(
                    action=action,
                    out_text=out_text,
                    metadata=metadata,
                    diff_pct=diff_pct,
                    screen_changed=screen_changed,
                    curr_thumb=curr_thumb,
                    pointer_norm=pointer_norm,
                )
            else:
                if not action_failed:
                    self._track_http_tab_key(action, key)
                if curr_thumb is not None:
                    self._record_screen_thumb(curr_thumb)
                    self._last_screen_thumb = curr_thumb
                if pointer_norm is not None:
                    self._last_pointer_norm = pointer_norm
                metadata["screen_changed"] = None
                metadata["settle_retried"] = False
                metadata["unchanged_streak"] = self._unchanged_streak
                metadata["loop_detected"] = False
                metadata["loop_steps_ago"] = None
                metadata["oscillation_count"] = self._oscillation_count
                metadata["oscillation_loop_escalated"] = False
                metadata["repeated_regions"] = []
                metadata["no_progress_regions"] = _top_regions(self._no_progress_clusters)

            omit_duplicate = False
            if action == "click" and not action_failed:
                digest = hashlib.sha256(shot.base64_data.encode("ascii")).digest()
                omit_duplicate = self._unchanged_streak >= 2 and digest == self._last_click_image
                self._last_click_image = None if omit_duplicate else digest
            else:
                self._last_click_image = None
            if omit_duplicate:
                metadata["duplicate_image_omitted"] = True
                out_text += " | Identical image omitted. Use previous frame."
            elif (
                action in ("click", "key")
                or (self.mode == "http" and action == "scroll")
            ) and not action_failed:
                out_text += self._next_step_hint()
            return ToolResult(
                output=out_text,
                images=() if omit_duplicate else (shot,),
                is_error=action_failed,
                metadata=metadata,
            )

        metadata["screenshot_captured"] = False
        self._last_click_image = None
        metadata["screenshot_error"] = shot_err
        return ToolResult(
            output=f"{action_out} | screenshot_unavailable: {shot_err}",
            images=(),
            is_error=action_failed,
            metadata=metadata,
        )
