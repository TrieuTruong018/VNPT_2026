"""Unit tests for UnifiedGuiTool (0..1000 HTTP+X11) and VisionTool (Phạm Duy)."""

from __future__ import annotations

import base64
import io
import json
import pathlib

import pytest
from PIL import Image

from track2_harness.protocols import ExecResult, GuiToolProtocol, VisionToolProtocol
from track2_harness.tools.gui import (
    UnifiedGuiTool,
    build_http_action_payload,
    build_screenshot_command,
    build_x11_command,
    default_screen_size,
)
from track2_harness.tools.vision import VisionTool, encode_image_file


def _decode_image_payload(b64_data: str) -> Image.Image:
    raw = base64.b64decode(b64_data)
    return Image.open(io.BytesIO(raw))


def _assert_no_raw_base64(text_or_obj: object) -> None:
    serialized = json.dumps(text_or_obj, ensure_ascii=False, default=str)
    assert "data:image/" not in serialized
    assert len(serialized) < 2000


def test_modules_conform_to_protocols():
    assert isinstance(UnifiedGuiTool(mode="http"), GuiToolProtocol)
    assert isinstance(UnifiedGuiTool(mode="x11"), GuiToolProtocol)
    assert isinstance(VisionTool(), VisionToolProtocol)


def test_gui_screen_sizes_and_x11_vietnamese():
    assert default_screen_size("http") == (1280, 720)
    assert default_screen_size("x11") == (1280, 800)

    click_cmd = build_x11_command("click", width=1280, height=800, x_norm=656, y_norm=805)
    assert "xdotool mousemove 840 644 click 1" in click_cmd

    type_cmd = build_x11_command("type_text", text="Nguyễn Thu Trang")
    assert "xclip -selection clipboard" in type_cmd
    assert "ctrl+v" in type_cmd


def test_http_gui_payload_scales_0_1000():
    payload = build_http_action_payload("click", width=1280, height=720, x_norm=500, y_norm=250)
    assert payload == {"type": "click", "x": 640, "y": 180}


def test_all_actions_0_1000_http_and_x11_with_crop_and_clamp():
    # HTTP 1280x720 (verified live track2-gui-desktop schema)
    assert build_http_action_payload("double_click", width=1280, height=720, x_norm=250, y_norm=500) == {
        "type": "double_click",
        "x": 320,
        "y": 360,
    }
    assert build_http_action_payload(
        "drag",
        width=1280,
        height=720,
        x_norm=100,
        y_norm=200,
        end_x_norm=900,
        end_y_norm=800,
    ) == {"type": "drag", "x": 128, "y": 144, "to_x": 1152, "to_y": 576}
    assert build_http_action_payload("scroll", width=1280, height=720, direction="up", amount=5) == {
        "type": "scroll",
        "x": 640,
        "y": 360,
        "dy": -5,
    }
    assert build_http_action_payload(
        "scroll",
        width=1280,
        height=720,
        x_norm=500,
        y_norm=500,
        direction="down",
        amount=4,
    ) == {"type": "scroll", "x": 640, "y": 360, "dy": 4}
    assert build_http_action_payload("scroll", width=1280, height=720, direction="down", amount=999) == {
        "type": "scroll",
        "x": 640,
        "y": 360,
        "dy": 100,
    }
    assert build_http_action_payload("scroll", width=1280, height=720, direction="up", amount=0) == {
        "type": "scroll",
        "x": 640,
        "y": 360,
        "dy": -1,
    }
    with pytest.raises(ValueError, match="vertical"):
        build_http_action_payload("scroll", width=1280, height=720, direction="right", amount=2)
    with pytest.raises(ValueError, match="vertical"):
        build_http_action_payload("scroll", width=1280, height=720, direction="left", amount=2)
    assert build_http_action_payload("key", key="Tab") == {"type": "key", "keys": ["Tab"]}
    assert build_http_action_payload("key", key="ctrl+a") == {"type": "key", "keys": ["ctrl", "a"]}
    assert build_http_action_payload("key", key=" ctrl + shift + s ") == {
        "type": "key",
        "keys": ["ctrl", "shift", "s"],
    }
    assert build_http_action_payload("key", key="+") == {"type": "key", "keys": ["Return"]}
    assert build_http_action_payload("wait", wait_sec=2.0) == {"type": "wait", "seconds": 2.0}

    # Crop box inverse mapping (HTTP 1280x720)
    http_crop = (400, 200, 800, 600)
    assert build_http_action_payload(
        "click", width=1280, height=720, x_norm=500, y_norm=500, crop_box=http_crop
    ) == {"type": "click", "x": 600, "y": 400}
    assert build_http_action_payload(
        "double_click", width=1280, height=720, x_norm=250, y_norm=750, crop_box=http_crop
    ) == {"type": "double_click", "x": 500, "y": 500}
    assert build_http_action_payload(
        "drag",
        width=1280,
        height=720,
        x_norm=0,
        y_norm=0,
        end_x_norm=1000,
        end_y_norm=1000,
        crop_box=http_crop,
    ) == {"type": "drag", "x": 400, "y": 200, "to_x": 800, "to_y": 600}
    assert build_http_action_payload(
        "scroll",
        width=1280,
        height=720,
        x_norm=500,
        y_norm=250,
        direction="down",
        amount=2,
        crop_box=http_crop,
    ) == {"type": "scroll", "x": 600, "y": 300, "dy": 2}

    # Clamp out-of-range coordinates
    assert build_http_action_payload("click", width=1280, height=720, x_norm=-50, y_norm=1500) == {
        "type": "click",
        "x": 0,
        "y": 719,
    }

    # X11 1280x800
    x11_crop = (200, 100, 600, 500)
    assert "xdotool mousemove 400 300 click --repeat 2 1" in build_x11_command(
        "double_click", width=1280, height=800, x_norm=500, y_norm=500, crop_box=x11_crop
    )
    assert "xdotool mousemove 200 100 mousedown 1 mousemove 600 500 mouseup 1" in build_x11_command(
        "drag",
        width=1280,
        height=800,
        x_norm=0,
        y_norm=0,
        end_x_norm=1000,
        end_y_norm=1000,
        crop_box=x11_crop,
    )
    assert "xdotool mousemove 300 400 click --repeat 3 4" in build_x11_command(
        "scroll", width=1280, height=800, x_norm=250, y_norm=750, direction="up", amount=3, crop_box=x11_crop
    )
    assert "xdotool click --repeat 6 5" in build_x11_command("scroll", direction="down", amount=6)
    assert "xdotool key --clearmodifiers Return" in build_x11_command("key", key="Return")
    assert build_x11_command("wait", wait_sec=1.5) == "sleep 1.50"
    assert "xdotool mousemove 0 799 click 1" in build_x11_command(
        "click", width=1280, height=800, x_norm=-100, y_norm=2000
    )


def test_type_text_vietnamese_and_fallbacks():
    sample_vn = "Nguyễn Thu Trang — 1.250.000 đ"
    x11_cmd = build_x11_command("type_text", text=sample_vn)
    assert "xclip -selection clipboard" in x11_cmd
    assert "sleep 0.05" in x11_cmd
    assert "xsel --clipboard --input" in x11_cmd
    assert "xdotool type --clearmodifiers" in x11_cmd
    assert "ctrl+v" in x11_cmd
    assert sample_vn in x11_cmd

    # Single quotes must be safely escaped by shlex.quote
    quoted_cmd = build_x11_command("type_text", text="O'Brien's 1.250.000 đ")
    assert "O'\"'\"'Brien" in quoted_cmd

    http_payload = build_http_action_payload("type_text", text=sample_vn)
    assert http_payload == {"type": "type", "text": sample_vn}


def test_build_screenshot_commands():
    http_cmd = build_screenshot_command("http", "/tmp/_shot.png")
    assert "gui.local:8000/v1/screenshot" in http_cmd
    assert "/app/.gui_token" in http_cmd
    assert "/tmp/_shot.png" in http_cmd

    x11_cmd = build_screenshot_command("x11", "/tmp/_shot.png")
    assert "DISPLAY=:99 import -window root /tmp/_shot.png" in x11_cmd
    assert "scrot" in x11_cmd


async def test_unified_gui_tool_executes_against_mock(mock_env):
    mock_env.when("gui.local:8000", ExecResult(stdout='{"ok":true}', stderr="", exit_code=0))
    tool = UnifiedGuiTool(mode="http")
    res = await tool.act(mock_env, "click", x_norm=500, y_norm=500)
    assert not res.is_error
    assert mock_env.commands
    assert "curl -sS -w '\\n__HTTP_STATUS__:%{http_code}'" in mock_env.commands[0][0]


async def test_http_gui_status_marker_parsing_and_no_settle_retry_on_error(mock_env, tmp_path: pathlib.Path):
    shot = tmp_path / "shot.png"
    Image.new("RGB", (1280, 720), (240, 240, 240)).save(shot)
    mock_env.files["/tmp/_shot.png"] = shot

    tool = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0.01)
    # Seed previous thumbnail so settle-retry condition would trigger if not guarded
    init_res = await tool.act(mock_env, "screenshot")
    assert not init_res.is_error

    # HTTP 400 with curl exit_code=0 -> MUST fail, preserve JSON error verbatim, skip settle retry
    err_json = '{"error":{"code":"invalid_action","message":"bad keys"}}'
    mock_env.handlers.clear()
    mock_env.when("/v1/action", ExecResult(stdout=f"{err_json}\n__HTTP_STATUS__:400\n", stderr="", exit_code=0))
    r400 = await tool.act(mock_env, "click", x_norm=500, y_norm=500)
    assert r400.is_error
    assert r400.metadata["http_status"] == 400
    assert r400.metadata.get("settle_retried") is False
    assert "http=400" in r400.output
    assert err_json in r400.output
    assert "__HTTP_STATUS__" not in r400.output

    # HTTP 000 (connection error) -> MUST fail
    mock_env.handlers.clear()
    mock_env.when("/v1/action", ExecResult(stdout="\n__HTTP_STATUS__:000\n", stderr="conn refused", exit_code=0))
    r000 = await tool.act(mock_env, "click", x_norm=500, y_norm=500)
    assert r000.is_error
    assert r000.metadata["http_status"] == 0
    assert "http=0" in r000.output

    # HTTP 200 -> OK
    mock_env.handlers.clear()
    mock_env.when("/v1/action", ExecResult(stdout='{"ok": true, "step": 1}\n__HTTP_STATUS__:200\n', stderr="", exit_code=0))
    r200 = await tool.act(mock_env, "click", x_norm=500, y_norm=500)
    assert not r200.is_error
    assert r200.metadata["http_status"] == 200
    assert "http=200" in r200.output
    assert "__HTTP_STATUS__" not in r200.output

    # Plain mock without status marker -> falls back cleanly to exit_code
    mock_env.handlers.clear()
    mock_env.when("/v1/action", ExecResult(stdout='{"ok": true}', stderr="", exit_code=0))
    rplain = await tool.act(mock_env, "click", x_norm=500, y_norm=500)
    assert not rplain.is_error
    assert "http_status" not in rplain.metadata


@pytest.mark.parametrize("mode,size", [("http", (1280, 720)), ("x11", (1280, 800))])
async def test_gui_screenshot_and_zoom(mock_env, tmp_path: pathlib.Path, mode: str, size: tuple[int, int]):
    shot_file = tmp_path / f"desktop_{mode}.png"
    Image.new("RGB", size, (240, 245, 250)).save(shot_file)
    mock_env.files["/tmp/_shot.png"] = shot_file

    tool = UnifiedGuiTool(mode=mode)  # type: ignore[arg-type]
    shot_res = await tool.act(mock_env, "screenshot")
    assert not shot_res.is_error
    assert len(shot_res.images) == 1
    img = shot_res.images[0]
    assert (img.width, img.height) == size
    assert max(img.width, img.height) <= 1600
    assert _decode_image_payload(img.base64_data).size == size
    _assert_no_raw_base64(shot_res.output)
    _assert_no_raw_base64(shot_res.metadata)

    # Explicit crop_box zoom (2x)
    zoom_res = await tool.act(mock_env, "zoom", crop_box=(100, 100, 500, 400))
    assert not zoom_res.is_error
    assert len(zoom_res.images) == 1
    z_img = zoom_res.images[0]
    assert z_img.width == 800 and z_img.height == 600
    assert z_img.crop_box == (100, 100, 500, 400)
    assert zoom_res.metadata["crop_box"] == (100, 100, 500, 400)
    _assert_no_raw_base64(zoom_res.output)
    _assert_no_raw_base64(zoom_res.metadata)

    # Zoom derived from (x_norm, y_norm)
    auto_zoom = await tool.act(mock_env, "zoom", x_norm=500, y_norm=500)
    assert not auto_zoom.is_error
    assert len(auto_zoom.images) == 1
    assert max(auto_zoom.images[0].width, auto_zoom.images[0].height) <= 1600
    assert auto_zoom.metadata["crop_box"] is not None


async def test_gui_screenshot_and_zoom_respect_max_edge_on_large_screen(mock_env, tmp_path: pathlib.Path):
    large_file = tmp_path / "large_desktop.png"
    Image.new("RGB", (2560, 1600), (255, 255, 255)).save(large_file)
    mock_env.files["/tmp/_shot.png"] = large_file

    tool = UnifiedGuiTool(mode="x11", max_edge=1600)
    res = await tool.act(mock_env, "screenshot")
    assert not res.is_error
    assert len(res.images) == 1
    assert max(res.images[0].width, res.images[0].height) <= 1600

    # Large crop box must also be capped at max_edge=1600
    zoom_res = await tool.act(mock_env, "zoom", crop_box=(0, 0, 2200, 1500))
    assert not zoom_res.is_error
    assert len(zoom_res.images) == 1
    assert max(zoom_res.images[0].width, zoom_res.images[0].height) <= 1600


@pytest.mark.parametrize(
    "action,kwargs",
    [
        ("click", {"x_norm": 500, "y_norm": 500}),
        ("type_text", {"text": "Nguyễn Thu Trang — 1.250.000 đ"}),
        ("scroll", {"direction": "down", "amount": 3}),
        ("key", {"key": "Return"}),
        ("drag", {"x_norm": 100, "y_norm": 100, "end_x_norm": 400, "end_y_norm": 400}),
    ],
)
@pytest.mark.parametrize("mode", ["http", "x11"])
async def test_gui_mutating_actions_auto_capture_screenshot(
    mock_env,
    tmp_path: pathlib.Path,
    mode: str,
    action: str,
    kwargs: dict[str, object],
):
    shot_file = tmp_path / f"after_{mode}_{action}.png"
    size = default_screen_size(mode)  # type: ignore[arg-type]
    Image.new("RGB", size, (230, 230, 230)).save(shot_file)
    mock_env.files["/tmp/_shot.png"] = shot_file

    tool = UnifiedGuiTool(mode=mode)  # type: ignore[arg-type]
    res = await tool.act(mock_env, action, **kwargs)  # type: ignore[arg-type]
    assert not res.is_error
    assert len(res.images) == 1
    assert res.metadata["screenshot_captured"] is True
    assert len(mock_env.commands) == 2
    assert "screenshot" in mock_env.commands[1][0] or "import -window root" in mock_env.commands[1][0]
    _assert_no_raw_base64(res.output)
    _assert_no_raw_base64(res.metadata)


async def test_gui_error_handling_clean(mock_env):
    tool = UnifiedGuiTool(mode="http")

    # Unsupported action
    bad_act = await tool.act(mock_env, "teleport")
    assert bad_act.is_error

    # Missing required coords
    bad_click = await tool.act(mock_env, "click", x_norm=500)
    assert bad_click.is_error

    # Zoom missing both crop_box and coords
    bad_zoom = await tool.act(mock_env, "zoom")
    assert bad_zoom.is_error

    # Action fails cleanly
    mock_env.when("/v1/action", ExecResult(stdout="", stderr="boom", exit_code=1))
    fail_res = await tool.act(mock_env, "click", x_norm=100, y_norm=100)
    assert fail_res.is_error

    # Screenshot command fails
    mock_env.when("/v1/screenshot", ExecResult(stdout="", stderr="connection refused", exit_code=1))
    shot_fail = await tool.act(mock_env, "screenshot")
    assert shot_fail.is_error


async def test_vision_encode_and_inspect_crop(mock_env, tmp_path: pathlib.Path):
    img_path = tmp_path / "invoice.png"
    Image.new("RGB", (800, 600), (250, 250, 250)).save(img_path)

    full = encode_image_file(img_path, max_edge=1600)
    assert full.width == 800 and full.height == 600 and full.base64_data

    cropped = encode_image_file(img_path, crop_box=(0, 300, 400, 600), zoom_scale=2.0)
    assert cropped.width == 800 and cropped.height == 600
    assert cropped.crop_box == (0, 300, 400, 600)

    mock_env.files["/app/files/invoice.png"] = img_path
    res = await VisionTool().inspect_image(mock_env, "/app/files/invoice.png", crop_box=(0, 0, 200, 200))
    assert not res.is_error
    assert len(res.images) == 1
    _assert_no_raw_base64(res.output)
    _assert_no_raw_base64(res.metadata)


async def test_vision_large_resize_crop_cap_and_rgba_white_bg(tmp_path: pathlib.Path):
    # Large image resized to <= 1600
    big_path = tmp_path / "big.png"
    Image.new("RGB", (3000, 2000), (200, 210, 220)).save(big_path)
    full = encode_image_file(big_path, max_edge=1600)
    assert full.width == 1600 and full.height == 1067

    # Large crop_box must ALSO downscale to <= max_edge
    big_crop = encode_image_file(big_path, crop_box=(0, 0, 2400, 1800), zoom_scale=2.0, max_edge=1600)
    assert max(big_crop.width, big_crop.height) <= 1600
    assert big_crop.width == 1600 and big_crop.height == 1200

    # Transparent RGBA composited onto white background
    rgba_path = tmp_path / "stamp.png"
    Image.new("RGBA", (100, 100), (0, 0, 0, 0)).save(rgba_path)
    rgba_payload = encode_image_file(rgba_path)
    decoded = _decode_image_payload(rgba_payload.base64_data)
    assert decoded.mode == "RGB"
    assert decoded.getpixel((50, 50)) == (255, 255, 255)


async def test_vision_pdf_render_and_error_cases(mock_env, tmp_path: pathlib.Path):
    import shlex

    # Valid PDF render with spaces in filename
    pdf_png = tmp_path / "page2.png"
    Image.new("RGB", (1000, 1400), (255, 255, 255)).save(pdf_png)

    def _pdftoppm_ok(cmd: str) -> ExecResult:
        tmp_prefix = shlex.split(cmd)[-1]
        mock_env.files[f"{tmp_prefix}.png"] = pdf_png
        return ExecResult(stdout="", stderr="", exit_code=0)

    mock_env.when("pdftoppm -png", _pdftoppm_ok)

    pdf_res = await VisionTool().inspect_image(mock_env, "/app/files/quy che 2026.pdf", page=2)
    assert not pdf_res.is_error
    assert len(pdf_res.images) == 1
    assert pdf_res.images[0].source_ref.endswith("#page=2")
    assert "'/app/files/quy che 2026.pdf'" in mock_env.commands[0][0]
    assert mock_env.commands[-1][0].startswith("rm -f ")
    assert "/tmp/_vnpt_pdf_p2_" in mock_env.commands[-1][0]

    # Invalid PDF page
    bad_page = await VisionTool().inspect_image(mock_env, "/app/files/quy_che.pdf", page=0)
    assert bad_page.is_error

    # Missing pdftoppm in container
    mock_env.handlers.clear()
    mock_env.when(
        "pdftoppm -png",
        ExecResult(stdout="", stderr="sh: 1: pdftoppm: not found", exit_code=127),
    )
    missing_pdf = await VisionTool().inspect_image(mock_env, "/app/files/quy_che.pdf", page=1)
    assert missing_pdf.is_error
    assert "pdftoppm" in missing_pdf.output.lower()
    assert missing_pdf.metadata["error_type"] == "missing_pdftoppm"

    # Missing image file
    missing_img = await VisionTool().inspect_image(mock_env, "/app/files/does_not_exist.png")
    assert missing_img.is_error

    # Corrupt image file
    corrupt_path = tmp_path / "corrupt.png"
    corrupt_path.write_bytes(b"not a real png file")
    mock_env.files["/app/files/corrupt.png"] = corrupt_path
    corrupt_res = await VisionTool().inspect_image(mock_env, "/app/files/corrupt.png")
    assert corrupt_res.is_error
    assert corrupt_res.metadata["error_type"] == "invalid_image"


async def test_vision_rotate_and_enhance_modes(mock_env, tmp_path: pathlib.Path):
    from PIL import ImageDraw

    # Rotation 90° clockwise turns 400x200 into 200x400
    rect_path = tmp_path / "rotated.png"
    Image.new("RGB", (400, 200), (255, 255, 255)).save(rect_path)
    rot_payload = encode_image_file(rect_path, rotate_deg=90)
    assert (rot_payload.width, rot_payload.height) == (200, 400)

    mock_env.files["/app/files/rotated.png"] = rect_path
    bad_rot = await VisionTool().inspect_image(mock_env, "/app/files/rotated.png", rotate_deg=45)
    assert bad_rot.is_error
    assert bad_rot.metadata["error_type"] == "invalid_rotate_deg"

    bad_enh = await VisionTool().inspect_image(mock_env, "/app/files/rotated.png", enhance="magic")  # type: ignore[arg-type]
    assert bad_enh.is_error
    assert bad_enh.metadata["error_type"] == "invalid_enhance"

    # enhance="auto" keeps valid image dimensions
    auto_payload = encode_image_file(rect_path, enhance="auto")
    assert (auto_payload.width, auto_payload.height) == (400, 200)

    # enhance="red_stamp" boosts faint red seal, preserves dark ink, and fades light background
    stamp_path = tmp_path / "receipt_stamp.png"
    im = Image.new("RGB", (200, 200), (200, 200, 200))  # light gray background
    draw = ImageDraw.Draw(im)
    draw.rectangle((10, 10, 40, 40), fill=(60, 60, 60))  # dark gray ink
    draw.ellipse((80, 80, 160, 160), fill=(180, 120, 120))  # faint red stamp
    im.save(stamp_path)

    stamp_payload = encode_image_file(stamp_path, enhance="red_stamp")
    decoded = _decode_image_payload(stamp_payload.base64_data)
    stamp_px = decoded.getpixel((120, 120))
    ink_px = decoded.getpixel((25, 25))
    bg_px = decoded.getpixel((190, 190))
    assert stamp_px[0] > 200 and stamp_px[1] < 60 and stamp_px[2] < 60
    assert max(ink_px) <= 80  # dark ink stays dark
    assert min(bg_px) > 230  # light gray background fades toward white


def test_vision_smart_jpeg_fallback_for_noisy_photo(tmp_path: pathlib.Path):
    import os

    noisy_path = tmp_path / "noisy_photo.png"
    raw = os.urandom(300 * 300 * 3)
    Image.frombytes("RGB", (300, 300), raw).save(noisy_path, format="PNG")

    payload = encode_image_file(noisy_path, prefer_jpeg_over_bytes=10_000)
    assert payload.media_type == "image/jpeg"
    decoded = _decode_image_payload(payload.base64_data)
    assert decoded.size == (300, 300)


async def test_vision_pypdf_embedded_image_fallback_when_pdftoppm_missing(mock_env, tmp_path: pathlib.Path):
    scan_pdf = tmp_path / "scan_hd.pdf"
    Image.new("RGB", (600, 400), (250, 240, 230)).save(scan_pdf, format="PDF")

    mock_env.files["/app/files/scan_hd.pdf"] = scan_pdf
    mock_env.when(
        "pdftoppm -png",
        ExecResult(stdout="", stderr="sh: 1: pdftoppm: not found", exit_code=127),
    )

    res = await VisionTool().inspect_image(mock_env, "/app/files/scan_hd.pdf", page=1)
    assert not res.is_error
    assert len(res.images) == 1
    assert res.metadata["pdf_backend"] == "pypdf_embedded_image"
    assert res.images[0].source_ref.endswith("#page=1")


async def test_gui_screen_diff_and_stuck_detection(mock_env, tmp_path: pathlib.Path):
    from PIL import ImageDraw

    img_a = tmp_path / "screen_a.png"
    im_a = Image.new("RGB", (1280, 720), (240, 240, 240))
    ImageDraw.Draw(im_a).rectangle((100, 100, 300, 200), fill=(30, 100, 200))
    im_a.save(img_a)

    img_b = tmp_path / "screen_b.png"
    im_b = Image.new("RGB", (1280, 720), (240, 240, 240))
    ImageDraw.Draw(im_b).rectangle((100, 100, 1100, 620), fill=(20, 160, 80))
    im_b.save(img_b)

    tool = UnifiedGuiTool(mode="http")
    mock_env.files["/tmp/_shot.png"] = img_a

    # First screenshot initializes baseline thumbnail
    s1 = await tool.act(mock_env, "screenshot")
    assert not s1.is_error

    # Click #1 with unchanged screen -> WARN streak 1
    c1 = await tool.act(mock_env, "click", x_norm=500, y_norm=500)
    assert not c1.is_error
    assert c1.metadata["screen_changed"] is False
    assert c1.metadata["unchanged_streak"] == 1
    assert "WARN: screen unchanged" in c1.output

    # Click #2 with unchanged screen -> WARN streak 2 recommends zoom
    c2 = await tool.act(mock_env, "click", x_norm=500, y_norm=500)
    assert c2.metadata["screen_changed"] is False
    assert c2.metadata["unchanged_streak"] == 2
    assert "zoom" in c2.output

    # Wait action does NOT increment unchanged_streak or warn
    w1 = await tool.act(mock_env, "wait", wait_sec=0.5)
    assert w1.metadata["unchanged_streak"] == 2
    assert "WARN:" not in w1.output

    # Screen changes significantly -> streak resets to 0
    mock_env.files["/tmp/_shot.png"] = img_b
    c3 = await tool.act(mock_env, "click", x_norm=500, y_norm=500)
    assert c3.metadata["screen_changed"] is True
    assert c3.metadata["screen_diff_pct"] > 5.0
    assert c3.metadata["unchanged_streak"] == 0
    assert "WARN:" not in c3.output


async def test_gui_x11_screenshot_error_includes_xvfb_hint(mock_env):
    mock_env.when("import -window root", ExecResult(stdout="", stderr="unable to open X server", exit_code=1))
    tool = UnifiedGuiTool(mode="x11")
    res = await tool.act(mock_env, "screenshot")
    assert res.is_error
    assert "Xvfb :99" in res.output


async def test_gui_vlaa_oscillation_loop_breaker(mock_env, tmp_path: pathlib.Path):
    from PIL import ImageDraw

    def _make_screen(name: str, rect: tuple[int, int, int, int], color: tuple[int, int, int]) -> pathlib.Path:
        p = tmp_path / f"osc_{name}.png"
        im = Image.new("RGB", (1280, 720), (245, 245, 245))
        ImageDraw.Draw(im).rectangle(rect, fill=color)
        im.save(p)
        return p

    img_a = _make_screen("a", (50, 50, 350, 300), (20, 80, 200))
    img_b = _make_screen("b", (450, 100, 1050, 550), (200, 60, 40))
    img_c = _make_screen("c", (100, 400, 1180, 680), (30, 170, 90))

    tool = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0.0)
    mock_env.files["/tmp/_shot.png"] = img_a
    s0 = await tool.act(mock_env, "screenshot")
    assert not s0.is_error

    # A -> B (new screen, no loop)
    mock_env.files["/tmp/_shot.png"] = img_b
    r1 = await tool.act(mock_env, "click", x_norm=300, y_norm=300)
    assert r1.metadata["loop_detected"] is False
    assert r1.metadata["oscillation_count"] == 0
    assert "WARN:" not in r1.output

    # B -> A (revisited state from 2 steps ago)
    mock_env.files["/tmp/_shot.png"] = img_a
    r2 = await tool.act(mock_env, "click", x_norm=100, y_norm=100)
    assert r2.metadata["loop_detected"] is True
    assert r2.metadata["loop_steps_ago"] == 2
    assert r2.metadata["oscillation_count"] == 1
    assert "possible loop" in r2.output

    # A -> B (oscillation loop x2)
    mock_env.files["/tmp/_shot.png"] = img_b
    r3 = await tool.act(mock_env, "click", x_norm=300, y_norm=300)
    assert r3.metadata["loop_detected"] is True
    assert r3.metadata["loop_steps_ago"] == 2
    assert r3.metadata["oscillation_count"] == 2
    assert "oscillation loop detected x2" in r3.output

    # B -> C (progress to new state resets oscillation counter)
    mock_env.files["/tmp/_shot.png"] = img_c
    r4 = await tool.act(mock_env, "click", x_norm=700, y_norm=500)
    assert r4.metadata["loop_detected"] is False
    assert r4.metadata["oscillation_count"] == 0
    assert "WARN:" not in r4.output


async def test_gui_verigui_settle_retry_handles_render_lag(mock_env, tmp_path: pathlib.Path):
    from PIL import ImageDraw

    img_a = tmp_path / "lag_a.png"
    im_a = Image.new("RGB", (1280, 720), (240, 240, 240))
    ImageDraw.Draw(im_a).rectangle((80, 80, 280, 180), fill=(40, 90, 210))
    im_a.save(img_a)

    img_b = tmp_path / "lag_b.png"
    im_b = Image.new("RGB", (1280, 720), (240, 240, 240))
    ImageDraw.Draw(im_b).rectangle((80, 80, 1100, 620), fill=(25, 165, 85))
    im_b.save(img_b)

    shot_calls = 0

    def _screenshot_handler(_cmd: str) -> ExecResult:
        nonlocal shot_calls
        shot_calls += 1
        # Call 1 (initial) and Call 2 (immediate post-click) return img_a (render lag).
        # Call 3 (settle retry) switches to img_b.
        mock_env.files["/tmp/_shot.png"] = img_b if shot_calls >= 3 else img_a
        return ExecResult(stdout="", stderr="", exit_code=0)

    mock_env.when("/v1/screenshot", _screenshot_handler)

    tool = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0.01)
    init_res = await tool.act(mock_env, "screenshot")
    assert not init_res.is_error

    click_res = await tool.act(mock_env, "click", x_norm=500, y_norm=500)
    assert not click_res.is_error
    assert shot_calls == 3
    assert click_res.metadata["settle_retried"] is True
    assert click_res.metadata["screen_changed"] is True
    assert click_res.metadata["unchanged_streak"] == 0
    assert "WARN:" not in click_res.output


async def test_vision_inspect_rotated_reports_post_rotation_orig_dims(mock_env, tmp_path: pathlib.Path):
    rect_path = tmp_path / "rotated_meta.png"
    Image.new("RGB", (400, 200), (255, 255, 255)).save(rect_path)
    mock_env.files["/app/files/rotated_meta.png"] = rect_path

    res = await VisionTool().inspect_image(mock_env, "/app/files/rotated_meta.png", rotate_deg=90)
    assert not res.is_error
    assert res.metadata["orig_width"] == 200
    assert res.metadata["orig_height"] == 400
    assert res.metadata["width"] == 200
    assert res.metadata["height"] == 400


def test_x11_type_text_shell_fallback_when_xclip_fails(tmp_path: pathlib.Path):
    import os
    import shutil
    import stat
    import subprocess

    if shutil.which("sh") is None:
        pytest.skip("POSIX sh not available")

    sample_vn = "Nguyễn Thu Trang — 1.250.000 đ"
    cmd = build_x11_command("type_text", text=sample_vn)

    def _make_stub(bin_dir: pathlib.Path, name: str, body: str) -> None:
        p = bin_dir / name
        p.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IXUSR)

    # Case 1: xclip exists but fails (exit 1) -> must fall back to xsel + ctrl+v
    bin1 = tmp_path / "bin_xsel"
    bin1.mkdir()
    log1 = tmp_path / "log1.txt"
    xsel_in1 = tmp_path / "xsel_in1.txt"
    _make_stub(bin1, "xclip", "exit 1")
    _make_stub(bin1, "xsel", f"cat > '{xsel_in1}'; echo xsel_ok >> '{log1}'; exit 0")
    _make_stub(bin1, "xdotool", f"echo xdotool:\"$*\" >> '{log1}'; exit 0")
    env1 = {**os.environ, "PATH": f"{bin1}{os.pathsep}{os.environ.get('PATH', '')}"}
    r1 = subprocess.run(["sh", "-c", cmd], env=env1, capture_output=True, text=True, check=False)
    assert r1.returncode == 0
    assert xsel_in1.read_text(encoding="utf-8") == sample_vn
    assert "xdotool:key --clearmodifiers ctrl+v" in log1.read_text(encoding="utf-8")

    # Case 2: both xclip and xsel fail -> must fall back to xdotool type
    bin2 = tmp_path / "bin_xdotool"
    bin2.mkdir()
    log2 = tmp_path / "log2.txt"
    _make_stub(bin2, "xclip", "exit 1")
    _make_stub(bin2, "xsel", "exit 1")
    _make_stub(bin2, "xdotool", f"echo xdotool:\"$*\" >> '{log2}'; exit 0")
    env2 = {**os.environ, "PATH": f"{bin2}{os.pathsep}{os.environ.get('PATH', '')}"}
    r2 = subprocess.run(["sh", "-c", cmd], env=env2, capture_output=True, text=True, check=False)
    assert r2.returncode == 0
    log2_text = log2.read_text(encoding="utf-8")
    assert "xdotool:type --clearmodifiers --delay 20 --" in log2_text
    assert sample_vn in log2_text


async def test_vision_out_of_bounds_crop_box_rejected(mock_env, tmp_path: pathlib.Path):
    img_path = tmp_path / "bounds.png"
    Image.new("RGB", (1000, 800), (240, 240, 240)).save(img_path)
    mock_env.files["/app/files/bounds.png"] = img_path

    for bad_box in ((5000, 0, 6000, 100), (0, 1000, 100, 1200), (-200, 0, -10, 100), (1000, 0, 1100, 100)):
        with pytest.raises(ValueError, match="does not overlap"):
            encode_image_file(img_path, crop_box=bad_box)
        res = await VisionTool().inspect_image(mock_env, "/app/files/bounds.png", crop_box=bad_box)
        assert res.is_error
        assert res.metadata["error_type"] == "invalid_image"

    # Partially overlapping box still clamps cleanly
    partial = encode_image_file(img_path, crop_box=(-50, -50, 200, 200), zoom_scale=1.0)
    assert partial.crop_box == (0, 0, 200, 200)
    assert (partial.width, partial.height) == (200, 200)


async def test_vision_concurrent_pdf_renders_use_unique_tmp_paths(tmp_path: pathlib.Path):
    import asyncio
    import shlex

    img_a = tmp_path / "doc_a.png"
    img_b = tmp_path / "doc_b.png"
    Image.new("RGB", (300, 200), (255, 0, 0)).save(img_a)
    Image.new("RGB", (500, 400), (0, 0, 255)).save(img_b)

    class _ConcurrentPdfEnv:
        def __init__(self) -> None:
            self.files: dict[str, pathlib.Path] = {}
            self.prefixes: list[str] = []
            self.cleaned_paths: list[str] = []

        async def exec(self, command: str, timeout_sec: int = 30) -> ExecResult:
            parts = shlex.split(command)
            if parts[0] == "rm":
                cleaned = parts[-1]
                self.cleaned_paths.append(cleaned)
                self.files.pop(cleaned, None)
                return ExecResult(stdout="", stderr="", exit_code=0)
            src_pdf = parts[-2]
            tmp_prefix = parts[-1]
            self.prefixes.append(tmp_prefix)
            self.files[f"{tmp_prefix}.png"] = img_a if "doc_a" in src_pdf else img_b
            # Force overlap between render and download to expose any shared-path collision.
            await asyncio.sleep(0.02)
            return ExecResult(stdout="", stderr="", exit_code=0)

        async def download_file(self, remote_path: str, local_path: str) -> None:
            pathlib.Path(local_path).write_bytes(self.files[remote_path].read_bytes())

    env = _ConcurrentPdfEnv()
    tool = VisionTool()
    res_a, res_b = await asyncio.gather(
        tool.inspect_image(env, "/app/files/doc_a.pdf", page=1),
        tool.inspect_image(env, "/app/files/doc_b.pdf", page=1),
    )

    assert not res_a.is_error and not res_b.is_error
    assert len(env.prefixes) == 2
    assert len(set(env.prefixes)) == 2
    assert all(p.startswith("/tmp/_vnpt_pdf_p1_") for p in env.prefixes)
    assert len(env.cleaned_paths) == 2
    assert set(env.cleaned_paths) == {f"{p}.png" for p in env.prefixes}
    assert (res_a.images[0].width, res_a.images[0].height) == (300, 200)
    assert (res_b.images[0].width, res_b.images[0].height) == (500, 400)


async def test_vision_pdf_render_cleans_up_remote_tmp_png_even_on_download_failure(tmp_path: pathlib.Path):
    import shlex

    pdf_png = tmp_path / "rendered.png"
    Image.new("RGB", (300, 200), (255, 255, 255)).save(pdf_png)

    class _DownloadFailEnv:
        def __init__(self, fail_download: bool, fail_cleanup: bool = False) -> None:
            self.fail_download = fail_download
            self.fail_cleanup = fail_cleanup
            self.files: dict[str, pathlib.Path] = {}
            self.cleaned: list[str] = []

        async def exec(self, command: str, timeout_sec: int = 30) -> ExecResult:
            parts = shlex.split(command)
            if parts[0] == "rm":
                self.cleaned.append(parts[-1])
                if self.fail_cleanup:
                    raise RuntimeError("cleanup boom")
                return ExecResult(stdout="", stderr="", exit_code=0)
            tmp_prefix = parts[-1]
            self.files[f"{tmp_prefix}.png"] = pdf_png
            return ExecResult(stdout="", stderr="", exit_code=0)

        async def download_file(self, remote_path: str, local_path: str) -> None:
            if self.fail_download:
                raise OSError("disk read failed")
            pathlib.Path(local_path).write_bytes(self.files[remote_path].read_bytes())

    # Cleanup runs even when download_file fails
    fail_env = _DownloadFailEnv(fail_download=True)
    fail_res = await VisionTool().inspect_image(fail_env, "/app/files/broken.pdf", page=1)
    assert fail_res.is_error
    assert fail_res.metadata["error_type"] == "download_failed"
    assert len(fail_env.cleaned) == 1
    assert fail_env.cleaned[0].startswith("/tmp/_vnpt_pdf_p1_")

    # Cleanup failure does not break a successful render
    ok_env = _DownloadFailEnv(fail_download=False, fail_cleanup=True)
    ok_res = await VisionTool().inspect_image(ok_env, "/app/files/ok.pdf", page=1)
    assert not ok_res.is_error
    assert len(ok_env.cleaned) == 1


async def test_vision_pypdf_fallback_rejects_small_logo_and_text_pages(mock_env, tmp_path: pathlib.Path):
    import pypdf

    def _add_text_to_pdf(src_pdf: pathlib.Path, dst_pdf: pathlib.Path, text: str) -> None:
        reader = pypdf.PdfReader(str(src_pdf))
        writer = pypdf.PdfWriter()
        writer.add_page(reader.pages[0])
        content = f"BT /F1 10 Tf 10 10 Td ({text}) Tj ET".encode("latin-1")
        content_stream = pypdf.generic.DecodedStreamObject()
        content_stream.set_data(content)
        font_dict = pypdf.generic.DictionaryObject(
            {
                pypdf.generic.NameObject("/Type"): pypdf.generic.NameObject("/Font"),
                pypdf.generic.NameObject("/Subtype"): pypdf.generic.NameObject("/Type1"),
                pypdf.generic.NameObject("/BaseFont"): pypdf.generic.NameObject("/Helvetica"),
            }
        )
        out_page = writer.pages[0]
        if "/Resources" not in out_page:
            out_page[pypdf.generic.NameObject("/Resources")] = pypdf.generic.DictionaryObject()
        resources = out_page["/Resources"].get_object()
        fonts = resources.get("/Font")
        if fonts is None:
            fonts = pypdf.generic.DictionaryObject()
            resources[pypdf.generic.NameObject("/Font")] = fonts
        else:
            fonts = fonts.get_object()
        fonts[pypdf.generic.NameObject("/F1")] = writer._add_object(font_dict)
        content_ref = writer._add_object(content_stream)
        existing_contents = out_page.get("/Contents")
        if existing_contents is not None:
            out_page[pypdf.generic.NameObject("/Contents")] = pypdf.generic.ArrayObject(
                [existing_contents, content_ref]
            )
        else:
            out_page[pypdf.generic.NameObject("/Contents")] = content_ref
        with dst_pdf.open("wb") as fh:
            writer.write(fh)

    mock_env.when(
        "pdftoppm -png",
        ExecResult(stdout="", stderr="sh: 1: pdftoppm: not found", exit_code=127),
    )

    long_text = (
        "VNPT AI Hackathon 2026 policy compliance document clause number one "
        "with enough text to exceed eighty characters."
    )

    # Case 1: Text page (>= 80 chars) + small 120x80 logo must fall back to text warning
    logo_pdf = tmp_path / "logo_only.pdf"
    Image.new("RGB", (120, 80), (10, 80, 200)).save(logo_pdf, format="PDF")
    text_with_small_logo = tmp_path / "text_with_small_logo.pdf"
    _add_text_to_pdf(logo_pdf, text_with_small_logo, long_text)
    mock_env.files["/app/files/text_with_small_logo.pdf"] = text_with_small_logo
    logo_res = await VisionTool().inspect_image(mock_env, "/app/files/text_with_small_logo.pdf", page=1)
    assert logo_res.is_error
    assert logo_res.metadata["error_type"] == "missing_pdftoppm"
    assert "extractable text" in logo_res.output.lower()

    # Case 2: Text page (>= 80 chars) + large 600x400 embedded image (OCR + stamp) must succeed
    # AND notify the model that extractable text is also present on the page
    scan_pdf = tmp_path / "large_scan.pdf"
    Image.new("RGB", (600, 400), (240, 235, 225)).save(scan_pdf, format="PDF")
    text_with_img_pdf = tmp_path / "text_with_large_img.pdf"
    _add_text_to_pdf(scan_pdf, text_with_img_pdf, long_text)
    mock_env.files["/app/files/text_with_large_img.pdf"] = text_with_img_pdf
    text_img_res = await VisionTool().inspect_image(mock_env, "/app/files/text_with_large_img.pdf", page=1)
    assert not text_img_res.is_error
    assert text_img_res.metadata["pdf_backend"] == "pypdf_embedded_image"
    assert text_img_res.metadata.get("pdf_has_extractable_text") is True
    assert "pdftotext/pypdf" in text_img_res.output

    # Case 3: Image-only page (0 chars text) with narrow 500x100 strip must succeed
    strip_pdf = tmp_path / "narrow_strip.pdf"
    Image.new("RGB", (500, 100), (240, 240, 240)).save(strip_pdf, format="PDF")
    mock_env.files["/app/files/narrow_strip.pdf"] = strip_pdf
    strip_res = await VisionTool().inspect_image(mock_env, "/app/files/narrow_strip.pdf", page=1)
    assert not strip_res.is_error
    assert strip_res.metadata["pdf_backend"] == "pypdf_embedded_image"

    # Case 4: Pure 600x400 scan PDF still succeeds via pypdf fallback without text note
    mock_env.files["/app/files/large_scan.pdf"] = scan_pdf
    scan_res = await VisionTool().inspect_image(mock_env, "/app/files/large_scan.pdf", page=1)
    assert not scan_res.is_error
    assert scan_res.metadata["pdf_backend"] == "pypdf_embedded_image"
    assert not scan_res.metadata.get("pdf_has_extractable_text")
    assert "also has extractable text" not in scan_res.output


async def test_vision_pypdf_fallback_skips_unreadable_image_exceptions(
    mock_env,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import pypdf

    valid_png_buf = io.BytesIO()
    Image.new("RGB", (600, 400), (240, 230, 220)).save(valid_png_buf, format="PNG")
    valid_bytes = valid_png_buf.getvalue()

    class _BadImage:
        @property
        def data(self) -> bytes:
            return b"corrupt-stream"

    class _GoodImage:
        data = valid_bytes

    class _FakePage:
        images = [_BadImage(), _GoodImage()]

        def extract_text(self) -> str:
            return ""

    class _FakeReader:
        def __init__(self, _path: str) -> None:
            self.pages = [_FakePage()]

    real_open = Image.open

    def _flaky_open(fp, *args, **kwargs):
        if isinstance(fp, io.BytesIO) and fp.getvalue() == b"corrupt-stream":
            raise SyntaxError("corrupt image header")
        return real_open(fp, *args, **kwargs)

    dummy_pdf = tmp_path / "dummy.pdf"
    dummy_pdf.write_bytes(b"%PDF-1.4")
    mock_env.files["/app/files/mixed_images.pdf"] = dummy_pdf
    mock_env.when(
        "pdftoppm -png",
        ExecResult(stdout="", stderr="sh: 1: pdftoppm: not found", exit_code=127),
    )

    monkeypatch.setattr(pypdf, "PdfReader", _FakeReader)
    monkeypatch.setattr(Image, "open", _flaky_open)

    res = await VisionTool().inspect_image(mock_env, "/app/files/mixed_images.pdf", page=1)
    assert not res.is_error
    assert res.metadata["pdf_backend"] == "pypdf_embedded_image"
    assert (res.images[0].width, res.images[0].height) == (600, 400)


async def test_gui_concurrent_calls_are_serialized_and_keep_own_screenshots(tmp_path: pathlib.Path):
    import asyncio

    red_path = tmp_path / "red.png"
    blue_path = tmp_path / "blue.png"
    Image.new("RGB", (1280, 720), (230, 30, 30)).save(red_path)
    Image.new("RGB", (1280, 720), (30, 30, 230)).save(blue_path)

    class _SerializedCheckEnv:
        def __init__(self) -> None:
            self.active_shots = 0
            self.max_concurrent_shots = 0
            self.shot_index = 0
            self.current_file = red_path

        async def exec(self, command: str, timeout_sec: int = 15) -> ExecResult:
            if "/v1/screenshot" in command:
                self.active_shots += 1
                self.max_concurrent_shots = max(self.max_concurrent_shots, self.active_shots)
                self.shot_index += 1
                self.current_file = red_path if self.shot_index == 1 else blue_path
                await asyncio.sleep(0.02)
            return ExecResult(stdout='{"ok":true}', stderr="", exit_code=0)

        async def download_file(self, remote_path: str, local_path: str) -> None:
            await asyncio.sleep(0.01)
            pathlib.Path(local_path).write_bytes(self.current_file.read_bytes())
            self.active_shots -= 1

    env = _SerializedCheckEnv()
    tool = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0.0)
    r1, r2 = await asyncio.gather(
        tool.act(env, "screenshot"),
        tool.act(env, "screenshot"),
    )

    assert not r1.is_error and not r2.is_error
    assert env.max_concurrent_shots == 1
    p1 = _decode_image_payload(r1.images[0].base64_data).getpixel((640, 360))
    p2 = _decode_image_payload(r2.images[0].base64_data).getpixel((640, 360))
    assert p1[0] > 200 and p1[2] < 60  # red
    assert p2[2] > 200 and p2[0] < 60  # blue
