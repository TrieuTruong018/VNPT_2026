"""Multimodal vision inspection tool (`inspect_image`) for PNG/JPG/PDF + 2x crop zoom.

Owner: Nguyễn Phạm Duy (@npd20052405-rgb) — branch: feat/gui-vision

Nhiệm vụ của module này:
- Tải file ảnh PNG/JPG (hoặc render 1 trang PDF bằng `pdftoppm -png -r 150 -f P -l P` trong container)
  qua `env.download_file()` về thư mục tạm trên host (KHÔNG cần cài Pillow/tesseract trong container!).
- Dùng **Pillow** trên host để:
  1. Nếu có `crop_box=(x0, y0, x1, y1)`: cắt vùng quan tâm (ví dụ phần chữ ký/con dấu đỏ dưới đáy
     phiếu chi, hoặc dòng chữ viết tay nhỏ) và phóng to 2× (giới hạn cạnh dài ≤1600 px để tiết kiệm token).
  2. Tự động resize ảnh quá lớn để tối ưu token (~1 token / 1.024 px theo PDF 2026 §3.4).
  3. Trả `ToolResult(images=(ImagePayload(...),))` để Core Loop gửi trực tiếp qua `image_url`.
- **Quan trọng:** Không lưu base64 vào log; `TrajectoryWriter` sẽ tự thay bằng sha256 metadata.
"""

from __future__ import annotations

import base64
import io
import pathlib
import tempfile

from PIL import Image

from track2_harness.protocols import EnvAdapter, ImagePayload, ToolResult, ToolSpec

INSPECT_IMAGE_SPEC = ToolSpec(
    name="inspect_image",
    description=(
        "Xem trực quan ảnh PNG/JPG hoặc 1 trang PDF trong container (hóa đơn, phiếu thu viết tay, "
        "con dấu đỏ, chữ ký). KHÔNG cần cài tesseract hay PIL trong container. "
        "Truyền `crop_box=[x0,y0,x1,y1]` nếu cần phóng to 2x vùng chữ nhỏ hoặc khu vực chữ ký/dấu."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Đường dẫn tuyệt đối trong container, vd /app/files/hd.png."},
            "page": {"type": "integer", "default": 1, "description": "Số trang (1-indexed) nếu là file PDF."},
            "crop_box": {
                "type": "array",
                "items": {"type": "integer"},
                "minItems": 4,
                "maxItems": 4,
                "description": "Tùy chọn cắt [x0, y0, x1, y1] (pixel gốc) và phóng to 2x.",
            },
        },
        "required": ["path"],
    },
)


def encode_image_file(
    local_path: pathlib.Path,
    *,
    crop_box: tuple[int, int, int, int] | None = None,
    zoom_scale: float = 2.0,
    max_edge: int = 1600,
    source_ref: str = "",
) -> ImagePayload:
    """Pure host-side image loader/cropper/encoder returning an `ImagePayload`."""
    with Image.open(local_path) as raw:
        im = raw.convert("RGB")
        if crop_box is not None:
            w, h = im.size
            x0, y0, x1, y1 = crop_box
            x0, y0 = max(0, min(w - 1, x0)), max(0, min(h - 1, y0))
            x1, y1 = max(x0 + 1, min(w, x1)), max(y0 + 1, min(h, y1))
            im = im.crop((x0, y0, x1, y1))
            cw, ch = im.size
            scale = min(zoom_scale, max_edge / max(cw, ch))
            if scale > 1.0:
                im = im.resize((max(1, int(round(cw * scale))), max(1, int(round(ch * scale)))), Image.Resampling.LANCZOS)
        elif max(im.size) > max_edge:
            ratio = max_edge / max(im.size)
            im = im.resize((max(1, int(round(im.width * ratio))), max(1, int(round(im.height * ratio)))), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        im.save(buf, format="PNG", optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return ImagePayload(
            media_type="image/png",
            base64_data=b64,
            width=im.width,
            height=im.height,
            crop_box=crop_box,
            source_ref=source_ref or str(local_path),
        )


class VisionTool:
    """Default `inspect_image` implementation satisfying `VisionToolProtocol`."""

    def __init__(self, *, max_edge: int = 1600, zoom_scale: float = 2.0) -> None:
        self.max_edge = max_edge
        self.zoom_scale = zoom_scale

    async def inspect_image(
        self,
        env: EnvAdapter,
        path: str,
        page: int = 1,
        crop_box: tuple[int, int, int, int] | None = None,
    ) -> ToolResult:
        with tempfile.TemporaryDirectory() as tmp:
            remote_img = path
            if path.lower().endswith(".pdf"):
                # TODO (Phạm Duy): handle missing pdftoppm cleanly with clear error message.
                tmp_prefix = f"/tmp/_vnpt_pdf_p{int(page)}"
                res = await env.exec(
                    f"pdftoppm -png -r 150 -f {int(page)} -l {int(page)} -singlefile {path!r} {tmp_prefix}",
                    timeout_sec=30,
                )
                if res.exit_code != 0:
                    return ToolResult(
                        output=f"Failed to render PDF page {page} of {path}: {res.stderr or res.stdout}",
                        is_error=True,
                    )
                remote_img = f"{tmp_prefix}.png"

            local_file = pathlib.Path(tmp) / "inspect.png"
            try:
                await env.download_file(remote_img, str(local_file))
            except Exception as exc:
                return ToolResult(output=f"Cannot download {remote_img}: {exc}", is_error=True)

            payload = encode_image_file(
                local_file,
                crop_box=crop_box,
                zoom_scale=self.zoom_scale,
                max_edge=self.max_edge,
                source_ref=f"{path}#page={page}" if path.lower().endswith(".pdf") else path,
            )
            return ToolResult(
                output=f"Loaded image {payload.source_ref} ({payload.width}x{payload.height}, crop={crop_box})",
                images=(payload,),
                metadata={"width": payload.width, "height": payload.height, "crop_box": crop_box},
            )
