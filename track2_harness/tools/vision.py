"""Multimodal vision inspection tool (`inspect_image`) for PNG/JPG/PDF + 2x crop zoom.

Owner: Nguyễn Phạm Duy (@npd20052405-rgb) — branch: feat/gui-vision

Nhiệm vụ của module này:
- Tải file ảnh PNG/JPG (hoặc render 1 trang PDF bằng `pdftoppm -png -r 150 -f P -l P` trong container;
  nếu container thiếu `pdftoppm`, tự động fallback tải file PDF về host và trích ảnh nhúng qua `pypdf`).
- Dùng **Pillow** trên host để (thuần thuật toán, 0 model AI ngoài):
  1. Xoay ảnh đúng chiều EXIF (`ImageOps.exif_transpose`), hỗ trợ xoay tay `0/90/180/270°` và ghép nền trắng
     cho ảnh trong suốt (`RGBA`/`LA`/`P`).
  2. Hỗ trợ `enhance="auto"` (tăng tương phản/độ nét cho ảnh mờ, chữ viết tay) và `enhance="red_stamp"`
     (làm nổi bật mực con dấu đỏ bị chữ đen chồng lên).
  3. Nếu có `crop_box=(x0, y0, x1, y1)`: cắt vùng quan tâm (ví dụ phần chữ ký/con dấu đỏ dưới đáy
     phiếu chi, hoặc dòng chữ viết tay nhỏ) và phóng to 2× (giới hạn cạnh dài ≤1600 px để tiết kiệm token).
  4. Tự động resize ảnh quá lớn để tối ưu token (~1 token / 1.024 px theo PDF 2026 §3.4) và tự chuyển
     sang JPEG chất lượng cao nếu ảnh chụp nặng giúp giảm ≥20% dung lượng truyền mạng.
  5. Trả `ToolResult(images=(ImagePayload(...),))` để Core Loop gửi trực tiếp qua `image_url`.
- **Quan trọng:** Không lưu base64 vào `output` hoặc `metadata`; `TrajectoryWriter` sẽ tự thay bằng sha256 metadata.
"""

from __future__ import annotations

import base64
import io
import pathlib
import shlex
import tempfile
import uuid
from collections.abc import Sequence
from typing import Literal

from PIL import Image, ImageChops, ImageEnhance, ImageOps, UnidentifiedImageError

from track2_harness.protocols import EnvAdapter, ImagePayload, ToolResult, ToolSpec

ALLOWED_ROTATIONS = (0, 90, 180, 270)
ALLOWED_ENHANCE_MODES = ("none", "auto", "red_stamp")
EnhanceMode = Literal["none", "auto", "red_stamp"]

INSPECT_IMAGE_SPEC = ToolSpec(
    name="inspect_image",
    description=(
        "Xem trực quan ảnh PNG/JPG hoặc 1 trang PDF trong container (hóa đơn, phiếu thu viết tay, "
        "con dấu đỏ, chữ ký). KHÔNG cần cài tesseract hay PIL trong container. "
        "Truyền `crop_box=[x0,y0,x1,y1]` nếu cần phóng to 2x vùng chữ nhỏ hoặc khu vực chữ ký/dấu; "
        "`rotate_deg` nếu ảnh bị chụp ngang/ngược; `enhance='auto'|'red_stamp'` khi ảnh mờ hoặc cần soi dấu đỏ."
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
                "description": "Tùy chọn cắt [x0, y0, x1, y1] (pixel gốc sau khi xoay) và phóng to 2x.",
            },
            "rotate_deg": {
                "type": "integer",
                "enum": [0, 90, 180, 270],
                "default": 0,
                "description": "Xoay ảnh theo chiều kim đồng hồ (0/90/180/270 độ) nếu ảnh hóa đơn bị chụp ngang/ngược.",
            },
            "enhance": {
                "type": "string",
                "enum": ["none", "auto", "red_stamp"],
                "default": "none",
                "description": (
                    "'auto' tăng tương phản/độ nét cho ảnh mờ hoặc chữ viết tay; "
                    "'red_stamp' làm nổi bật con dấu đỏ bị chữ đen chồng lên."
                ),
            },
        },
        "required": ["path"],
    },
)


def _normalize_crop_box(
    crop_box: Sequence[int | float] | None,
    *,
    width: int | None = None,
    height: int | None = None,
) -> tuple[int, int, int, int] | None:
    """Validate and optionally clamp a 4-element crop_box `(x0, y0, x1, y1)`."""
    if crop_box is None:
        return None
    if isinstance(crop_box, (str, bytes)) or not isinstance(crop_box, Sequence) or len(crop_box) != 4:
        raise ValueError(f"crop_box must be a 4-element sequence [x0, y0, x1, y1], got {crop_box!r}")
    coords: list[int] = []
    for val in crop_box:
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ValueError(f"crop_box values must be numeric, got {crop_box!r}")
        coords.append(int(round(val)))
    x0, y0, x1, y1 = coords
    if x0 > x1 or y0 > y1:
        raise ValueError(f"Invalid crop_box ordering (require x0<=x1 and y0<=y1): {crop_box!r}")
    if width is not None and height is not None:
        w = max(1, int(width))
        h = max(1, int(height))
        if x1 <= 0 or y1 <= 0 or x0 >= w or y0 >= h:
            raise ValueError(f"crop_box does not overlap image bounds ({w}x{h}): {crop_box!r}")
        x0 = max(0, min(w - 1, x0))
        y0 = max(0, min(h - 1, y0))
        x1 = max(x0 + 1, min(w, x1))
        y1 = max(y0 + 1, min(h, y1))
    return (x0, y0, x1, y1)


def _load_rgb_image(raw: Image.Image) -> Image.Image:
    """Transpose EXIF orientation and composite transparent images onto white RGB."""
    transposed = ImageOps.exif_transpose(raw)
    if transposed.mode in ("RGBA", "LA") or (transposed.mode == "P" and "transparency" in transposed.info):
        rgba = transposed.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(bg, rgba).convert("RGB")
    return transposed.convert("RGB")


def _apply_rotation_and_enhance(
    im: Image.Image,
    *,
    rotate_deg: int = 0,
    enhance: EnhanceMode = "none",
) -> Image.Image:
    """Apply validated clockwise rotation and fast C-level Pillow enhancement."""
    if isinstance(rotate_deg, bool) or rotate_deg not in ALLOWED_ROTATIONS:
        raise ValueError(f"rotate_deg must be one of {ALLOWED_ROTATIONS}, got {rotate_deg!r}")
    if enhance not in ALLOWED_ENHANCE_MODES:
        raise ValueError(f"enhance must be one of {ALLOWED_ENHANCE_MODES}, got {enhance!r}")

    out = im.rotate(-rotate_deg, expand=True) if rotate_deg else im
    if enhance == "auto":
        out = ImageOps.autocontrast(out, cutoff=1)
        out = ImageEnhance.Sharpness(out).enhance(1.6)
    elif enhance == "red_stamp":
        # Hue-aware crimson/vermilion stamp filter: excludes warm wood/beige/yellow paper
        # (where G >> B) while keeping faded red seals vivid and preserving dark text ink.
        r, g, b = out.split()
        gb_max = ImageChops.lighter(g, b)
        red_excess = ImageChops.subtract(r, gb_max)
        g_minus_b = ImageChops.subtract(g, b)
        hue_red_score = ImageChops.subtract(red_excess, g_minus_b)
        m_excess = red_excess.point(lambda v: 255 if v >= 25 else 0)
        m_red = r.point(lambda v: 255 if v >= 80 else 0)
        m_hue = hue_red_score.point(lambda v: 255 if v >= 15 else 0)
        red_mask = ImageChops.darker(ImageChops.darker(m_excess, m_red), m_hue)
        dark_ink_mask = out.convert("L").point(lambda v: 255 if v < 140 else 0)
        white = Image.new("RGB", out.size, (255, 255, 255))
        faded = Image.blend(out, white, 0.70)
        with_ink = Image.composite(out, faded, dark_ink_mask)
        vivid_red = Image.new("RGB", out.size, (220, 20, 20))
        out = Image.composite(vivid_red, with_ink, red_mask)
    return out


def _is_missing_pdftoppm(exit_code: int, output_text: str) -> bool:
    low = output_text.lower()
    if exit_code == 127:
        return True
    if "pdftoppm" in low and any(
        tok in low for tok in ("not found", "command not found", "no such file", "not installed")
    ):
        return True
    return False


def _estimate_image_tokens(width: int, height: int) -> int:
    return max(1, (max(1, width) * max(1, height)) // 1024)


def _extract_pdf_page_image_via_pypdf(
    local_pdf: pathlib.Path,
    page_num: int,
    out_image_path: pathlib.Path,
) -> tuple[bool, str, bool]:
    """Extract the largest embedded image from a PDF page via `pypdf` when `pdftoppm` is absent.

    Returns `(ok, note, has_extractable_text)`.
    """
    try:
        import pypdf
    except ImportError:
        return False, "pypdf not installed on host", False

    try:
        reader = pypdf.PdfReader(str(local_pdf))
    except Exception as exc:
        return False, f"cannot parse PDF with pypdf: {exc}", False

    if page_num < 1 or page_num > len(reader.pages):
        return False, f"page {page_num} out of range (total pages={len(reader.pages)})", False

    page_obj = reader.pages[page_num - 1]
    try:
        extracted_text = (page_obj.extract_text() or "").strip()
    except Exception:
        extracted_text = ""
    has_text = bool(extracted_text)

    best_bytes: bytes | None = None
    best_area = 0
    try:
        page_images = list(page_obj.images)
    except Exception:
        page_images = []

    for img_file in page_images:
        try:
            data = getattr(img_file, "data", None)
            if not data:
                continue
            with Image.open(io.BytesIO(data)) as candidate:
                area = candidate.width * candidate.height
                qualifies = (
                    not has_text
                    or (candidate.width >= 200 and candidate.height >= 150 and area >= 80_000)
                )
                if qualifies and area > best_area:
                    best_area = area
                    best_bytes = data
        except Exception:
            continue

    if best_bytes is not None:
        out_image_path.write_bytes(best_bytes)
        return True, "pypdf_embedded_image", has_text

    if has_text:
        preview = " ".join(extracted_text.split())[:160]
        return False, f"PDF contains extractable text; use pdftotext/pypdf. Preview: {preview}", True
    return False, "no embedded image found on this PDF page", False


def _encode_image_with_orig_size(
    local_path: pathlib.Path,
    *,
    crop_box: tuple[int, int, int, int] | None = None,
    zoom_scale: float = 2.0,
    max_edge: int = 1600,
    source_ref: str = "",
    rotate_deg: int = 0,
    enhance: EnhanceMode = "none",
    prefer_jpeg_over_bytes: int = 200_000,
    jpeg_quality: int = 90,
) -> tuple[ImagePayload, tuple[int, int]]:
    """Open, EXIF-transpose, rotate, enhance, crop, and encode an image once."""
    if max_edge < 1:
        raise ValueError(f"max_edge must be >= 1, got {max_edge!r}")
    if zoom_scale <= 0:
        raise ValueError(f"zoom_scale must be > 0, got {zoom_scale!r}")
    if isinstance(jpeg_quality, bool) or not (1 <= int(jpeg_quality) <= 95):
        raise ValueError(f"jpeg_quality must be in 1..95, got {jpeg_quality!r}")
    q = int(jpeg_quality)

    with Image.open(local_path) as raw:
        im = _load_rgb_image(raw)
        im = _apply_rotation_and_enhance(im, rotate_deg=rotate_deg, enhance=enhance)
        orig_size = im.size
        norm_crop = _normalize_crop_box(crop_box, width=im.width, height=im.height)

        if norm_crop is not None:
            im = im.crop(norm_crop)
            cw, ch = im.size
            scale = min(float(zoom_scale), float(max_edge) / float(max(cw, ch)))
            if abs(scale - 1.0) > 1e-6:
                new_w = max(1, min(max_edge, int(round(cw * scale))))
                new_h = max(1, min(max_edge, int(round(ch * scale))))
                im = im.resize((new_w, new_h), Image.Resampling.LANCZOS)
        elif max(im.size) > max_edge:
            ratio = float(max_edge) / float(max(im.size))
            new_w = max(1, min(max_edge, int(round(im.width * ratio))))
            new_h = max(1, min(max_edge, int(round(im.height * ratio))))
            im = im.resize((new_w, new_h), Image.Resampling.LANCZOS)

        png_buf = io.BytesIO()
        im.save(png_buf, format="PNG", optimize=True)
        out_bytes = png_buf.getvalue()
        media_type = "image/png"

        if prefer_jpeg_over_bytes > 0 and len(out_bytes) > prefer_jpeg_over_bytes:
            # Avoid Pillow's optimize=True two-pass Huffman bug on high-entropy BytesIO streams.
            try:
                jpg_buf = io.BytesIO()
                im.save(jpg_buf, format="JPEG", quality=q, subsampling=0)
                jpg_bytes = jpg_buf.getvalue()
                if len(jpg_bytes) <= len(out_bytes) * 0.8:
                    out_bytes = jpg_bytes
                    media_type = "image/jpeg"
            except OSError:
                pass

        b64 = base64.b64encode(out_bytes).decode("ascii")
        payload = ImagePayload(
            media_type=media_type,
            base64_data=b64,
            width=im.width,
            height=im.height,
            crop_box=norm_crop,
            source_ref=source_ref or str(local_path),
        )
        return payload, orig_size


def encode_image_file(
    local_path: pathlib.Path,
    *,
    crop_box: tuple[int, int, int, int] | None = None,
    zoom_scale: float = 2.0,
    max_edge: int = 1600,
    source_ref: str = "",
    rotate_deg: int = 0,
    enhance: EnhanceMode = "none",
    prefer_jpeg_over_bytes: int = 200_000,
    jpeg_quality: int = 90,
) -> ImagePayload:
    """Pure host-side image loader/cropper/encoder returning an `ImagePayload`."""
    payload, _orig_size = _encode_image_with_orig_size(
        local_path,
        crop_box=crop_box,
        zoom_scale=zoom_scale,
        max_edge=max_edge,
        source_ref=source_ref,
        rotate_deg=rotate_deg,
        enhance=enhance,
        prefer_jpeg_over_bytes=prefer_jpeg_over_bytes,
        jpeg_quality=jpeg_quality,
    )
    return payload


class VisionTool:
    """Default `inspect_image` implementation satisfying `VisionToolProtocol`."""

    def __init__(
        self,
        *,
        max_edge: int = 1600,
        zoom_scale: float = 2.0,
        prefer_jpeg_over_bytes: int = 200_000,
        jpeg_quality: int = 90,
    ) -> None:
        if isinstance(jpeg_quality, bool) or not (1 <= int(jpeg_quality) <= 95):
            raise ValueError(f"jpeg_quality must be in 1..95, got {jpeg_quality!r}")
        self.max_edge = max_edge
        self.zoom_scale = zoom_scale
        self.prefer_jpeg_over_bytes = prefer_jpeg_over_bytes
        self.jpeg_quality = int(jpeg_quality)

    async def inspect_image(
        self,
        env: EnvAdapter,
        path: str,
        page: int = 1,
        crop_box: tuple[int, int, int, int] | None = None,
        *,
        rotate_deg: int = 0,
        enhance: EnhanceMode = "none",
    ) -> ToolResult:
        if not path or not path.strip():
            return ToolResult(
                output="Invalid image path: path must be a non-empty absolute path in the container.",
                is_error=True,
                metadata={"error_type": "invalid_path"},
            )

        if isinstance(rotate_deg, bool) or rotate_deg not in ALLOWED_ROTATIONS:
            return ToolResult(
                output=f"Invalid rotate_deg {rotate_deg!r}: must be one of {ALLOWED_ROTATIONS}.",
                is_error=True,
                metadata={"error_type": "invalid_rotate_deg", "path": path},
            )

        if enhance not in ALLOWED_ENHANCE_MODES:
            return ToolResult(
                output=f"Invalid enhance {enhance!r}: must be one of {ALLOWED_ENHANCE_MODES}.",
                is_error=True,
                metadata={"error_type": "invalid_enhance", "path": path},
            )

        try:
            validated_crop = _normalize_crop_box(crop_box)
        except ValueError as exc:
            return ToolResult(
                output=f"Invalid crop_box for {path}: {exc}",
                is_error=True,
                metadata={"error_type": "invalid_crop_box", "path": path},
            )

        is_pdf = path.lower().endswith(".pdf")
        page_num: int | None = None
        pdf_backend: str | None = None
        pdf_has_extractable_text = False

        with tempfile.TemporaryDirectory() as tmp:
            local_file = pathlib.Path(tmp) / "inspect.png"
            remote_img = path
            remote_tmp_png: str | None = None
            downloaded = False

            if is_pdf:
                if isinstance(page, bool) or not isinstance(page, (int, float)) or int(page) < 1:
                    return ToolResult(
                        output=f"Invalid PDF page {page!r}: page must be >= 1.",
                        is_error=True,
                        metadata={"error_type": "invalid_page", "path": path},
                    )
                page_num = int(page)
                tmp_prefix = f"/tmp/_vnpt_pdf_p{page_num}_{uuid.uuid4().hex[:10]}"
                cmd = (
                    f"pdftoppm -png -r 150 -f {page_num} -l {page_num} -singlefile "
                    f"{shlex.quote(path)} {shlex.quote(tmp_prefix)}"
                )
                try:
                    res = await env.exec(cmd, timeout_sec=30)
                except BaseException:
                    try:
                        await env.exec(f"rm -f {shlex.quote(f'{tmp_prefix}.png')}", timeout_sec=10)
                    except Exception:
                        pass
                    raise
                if res.exit_code != 0:
                    err_detail = (res.stderr or res.stdout or "").strip()
                    if _is_missing_pdftoppm(res.exit_code, err_detail):
                        # Host-side fallback: download PDF and extract embedded scanned image via pypdf
                        local_pdf = pathlib.Path(tmp) / "doc.pdf"
                        fallback_note = ""
                        try:
                            await env.download_file(path, str(local_pdf))
                            ok, note, has_text = _extract_pdf_page_image_via_pypdf(local_pdf, page_num, local_file)
                            if ok:
                                downloaded = True
                                pdf_backend = note
                                pdf_has_extractable_text = has_text
                            else:
                                fallback_note = note
                        except Exception as exc:
                            fallback_note = str(exc)

                        if not downloaded:
                            extra = f" Fallback note: {fallback_note}" if fallback_note else ""
                            return ToolResult(
                                output=(
                                    f"pdftoppm is missing in container; cannot render PDF page {page_num} of {path}. "
                                    f"Fallback: extract text with pdftotext/pypdf or inspect rendered image files (offline container). "
                                    f"Detail: {err_detail}.{extra}"
                                ).strip(),
                                is_error=True,
                                metadata={"error_type": "missing_pdftoppm", "path": path, "page": page_num},
                            )
                    else:
                        # Clean up any partial PNG left by a failed pdftoppm invocation (Round 2 tmp hygiene).
                        try:
                            await env.exec(f"rm -f {shlex.quote(f'{tmp_prefix}.png')}", timeout_sec=10)
                        except Exception:
                            pass
                        return ToolResult(
                            output=f"Failed to render PDF page {page_num} of {path}: {err_detail}",
                            is_error=True,
                            metadata={"error_type": "pdf_render_failed", "path": path, "page": page_num},
                        )
                else:
                    pdf_backend = "pdftoppm"
                    remote_img = f"{tmp_prefix}.png"
                    remote_tmp_png = remote_img

            if not downloaded:
                try:
                    await env.download_file(remote_img, str(local_file))
                except Exception as exc:
                    return ToolResult(
                        output=f"Cannot download {remote_img}: {exc}",
                        is_error=True,
                        metadata={"error_type": "download_failed", "path": path},
                    )
                finally:
                    if remote_tmp_png is not None:
                        try:
                            await env.exec(f"rm -f {shlex.quote(remote_tmp_png)}", timeout_sec=10)
                        except Exception:
                            pass

            source_ref = f"{path}#page={page_num}" if is_pdf else path
            try:
                payload, (orig_w, orig_h) = _encode_image_with_orig_size(
                    local_file,
                    crop_box=validated_crop,
                    zoom_scale=self.zoom_scale,
                    max_edge=self.max_edge,
                    source_ref=source_ref,
                    rotate_deg=rotate_deg,
                    enhance=enhance,
                    prefer_jpeg_over_bytes=self.prefer_jpeg_over_bytes,
                    jpeg_quality=self.jpeg_quality,
                )
            except (FileNotFoundError, UnidentifiedImageError, OSError, ValueError) as exc:
                return ToolResult(
                    output=f"Invalid or unreadable image {remote_img}: {exc}",
                    is_error=True,
                    metadata={"error_type": "invalid_image", "path": path},
                )

            est_tokens = _estimate_image_tokens(payload.width, payload.height)
            meta: dict[str, object] = {
                "path": path,
                "page": page_num,
                "width": payload.width,
                "height": payload.height,
                "orig_width": orig_w,
                "orig_height": orig_h,
                "crop_box": payload.crop_box,
                "media_type": payload.media_type,
                "rotate_deg": rotate_deg,
                "enhance": enhance,
            }
            if pdf_backend is not None:
                meta["pdf_backend"] = pdf_backend
            if pdf_has_extractable_text:
                meta["pdf_has_extractable_text"] = True

            backend_tag = f", backend={pdf_backend}" if pdf_backend else ""
            text_note = (
                " | Note: PDF page also has extractable text; use pdftotext/pypdf to read full text."
                if pdf_has_extractable_text
                else ""
            )
            return ToolResult(
                output=(
                    f"Loaded image {payload.source_ref} "
                    f"(orig={orig_w}x{orig_h}, sent={payload.width}x{payload.height}, "
                    f"fmt={payload.media_type}, crop={payload.crop_box}, "
                    f"rot={rotate_deg}, enhance={enhance}{backend_tag}, est_tokens~{est_tokens})"
                    f"{text_note}"
                ),
                images=(payload,),
                metadata=meta,
            )
