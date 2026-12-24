"""Shared contracts, immutable dataclasses, and pure utilities for VNPT Track 2 (2026).

MỌI thành viên (Lead, Thanh Tâm, Phạm Duy, Phú Triệu, Cẩm Tú) đọc file này TRƯỚC khi code
để bảo đảm 5 module ghép vào nhau không lệch chữ ký hàm và không xung đột merge.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

ModelTier = Literal["flash", "swift", "pro"]
GuiMode = Literal["none", "http", "x11"]


@dataclass(frozen=True)
class ExecResult:
    """Kết quả trả về từ một lệnh shell chạy trong Docker container của task."""

    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool = False


@dataclass(frozen=True)
class ImagePayload:
    """Ảnh gửi tới VLM (base64 + kích thước + metadata vùng crop nếu có)."""

    media_type: str  # "image/png" hoặc "image/jpeg"
    base64_data: str
    width: int
    height: int
    crop_box: tuple[int, int, int, int] | None = None
    source_ref: str = ""


@dataclass(frozen=True)
class ToolResult:
    """Định dạng trả về thống nhất của mọi tool trong harness."""

    output: str
    images: tuple[ImagePayload, ...] = ()
    is_error: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BootstrapInfo:
    """Ảnh chụp môi trường container ở Turn 0 (tốn 0 LLM token)."""

    cwd: str
    files_tree: str
    has_session_cookie: bool
    has_gui_token: bool
    has_x11_display: bool
    gui_mode: GuiMode
    reachable_services: tuple[str, ...]
    installed_tools: dict[str, bool]
    raw_summary: str


@dataclass(frozen=True)
class ToolSpec:
    """Khai báo schema OpenAI tool cho một công cụ."""

    name: str
    description: str
    parameters: dict[str, Any]

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


# =============================================================================
# Pure shared helpers (zero I/O — safe to import anywhere & test offline)
# =============================================================================


def norm_to_screen_px(
    x_norm: float,
    y_norm: float,
    width: int,
    height: int,
    crop_box: tuple[int, int, int, int] | None = None,
) -> tuple[int, int]:
    """Convert native model `0..1000` normalized coordinates to exact screen pixels.

    Bằng chứng thực nghiệm (docs/baseline_and_probe_report.md): cả 3 model VNPT đều mặc định
    trả tọa độ chuẩn hóa `0..1000` (v-pro đạt 6/6, sai số 2.8 px).
    Nếu truyền `crop_box=(x0, y0, x1, y1)`, hàm sẽ ánh xạ ngược từ vùng phóng to về màn hình thật.
    """
    xn = max(0.0, min(1000.0, float(x_norm)))
    yn = max(0.0, min(1000.0, float(y_norm)))
    if crop_box is not None:
        x0, y0, x1, y1 = crop_box
        cw = max(1, x1 - x0)
        ch = max(1, y1 - y0)
        px = int(round(x0 + (xn / 1000.0) * cw))
        py = int(round(y0 + (yn / 1000.0) * ch))
    else:
        px = int(round((xn / 1000.0) * max(1, width)))
        py = int(round((yn / 1000.0) * max(1, height)))
    return max(0, min(width - 1, px)), max(0, min(height - 1, py))


def truncate_head_tail(text: str, max_chars: int = 24_000) -> str:
    """Truncate verbose shell/HTML output keeping both head and tail context."""
    if len(text) <= max_chars:
        return text
    if max_chars < 200:
        return text[:max_chars]
    marker = f"\n\n... [truncated {len(text) - max_chars} chars] ...\n\n"
    budget = max(0, max_chars - len(marker))
    head_len = int(budget * 0.65)
    tail_len = budget - head_len
    return text[:head_len] + marker + (text[-tail_len:] if tail_len > 0 else "")


# =============================================================================
# Cross-module Protocols (enable 100% parallel coding & MockEnvironment testing)
# =============================================================================


@runtime_checkable
class EnvAdapter(Protocol):
    async def exec(self, command: str, timeout_sec: int | None = None) -> ExecResult: ...
    async def upload_file(self, source_path: str, target_path: str) -> None: ...
    async def download_file(self, source_path: str, target_path: str) -> None: ...


@runtime_checkable
class BootstrapperProtocol(Protocol):
    async def inspect(self, env: EnvAdapter) -> BootstrapInfo: ...


@runtime_checkable
class ShellToolProtocol(Protocol):
    async def run(self, env: EnvAdapter, command: str, timeout_sec: int = 60) -> ToolResult: ...


@runtime_checkable
class VerifierToolProtocol(Protocol):
    async def verify_outputs(
        self,
        env: EnvAdapter,
        summary: str,
        read_only_dirs: tuple[str, ...] = (),
    ) -> ToolResult: ...


@runtime_checkable
class VisionToolProtocol(Protocol):
    async def inspect_image(
        self,
        env: EnvAdapter,
        path: str,
        page: int = 1,
        crop_box: tuple[int, int, int, int] | None = None,
    ) -> ToolResult: ...


@runtime_checkable
class GuiToolProtocol(Protocol):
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
    ) -> ToolResult: ...


@runtime_checkable
class SkillStoreProtocol(Protocol):
    def list_skills(self) -> list[str]: ...
    def load_skill(self, name: str) -> ToolResult: ...


@runtime_checkable
class CompactorProtocol(Protocol):
    def compact_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]: ...


@runtime_checkable
class TrajectoryWriterProtocol(Protocol):
    def append_step(self, step: dict[str, Any]) -> None: ...
    def flush(self) -> None: ...
