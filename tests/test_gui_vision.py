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
        "dy": 10,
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
    assert len(mock_env.commands) == 3
    assert "screenshot" in mock_env.commands[1][0] or "import -window root" in mock_env.commands[1][0]
    assert mock_env.commands[2][0] == "rm -f /tmp/_shot.png"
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


def test_vision_red_stamp_excludes_warm_wood_background_and_keeps_red_seal(tmp_path: pathlib.Path):
    from PIL import ImageDraw

    stamp_path = tmp_path / "warm_wood_receipt.png"
    im = Image.new("RGB", (240, 200), (195, 165, 120))  # warm wood/beige (R-G=30, G-B=45)
    draw = ImageDraw.Draw(im)
    draw.rectangle((10, 10, 50, 50), fill=(230, 180, 60))  # yellow/orange highlight
    draw.rectangle((10, 100, 50, 140), fill=(60, 60, 60))  # dark gray ink
    draw.ellipse((110, 60, 190, 140), fill=(180, 120, 120))  # faint red stamp
    im.save(stamp_path)

    payload = encode_image_file(stamp_path, enhance="red_stamp")
    decoded = _decode_image_payload(payload.base64_data)

    wood_px = decoded.getpixel((220, 180))
    yellow_px = decoded.getpixel((30, 30))
    ink_px = decoded.getpixel((30, 120))
    stamp_px = decoded.getpixel((150, 100))

    assert stamp_px[0] > 200 and stamp_px[1] < 60 and stamp_px[2] < 60  # vivid red stamp
    assert max(ink_px) <= 80  # dark text ink preserved
    assert min(wood_px) > 180 and (wood_px[0] - wood_px[1]) < 40  # warm wood faded, not red
    assert min(yellow_px) > 180 and (yellow_px[0] - yellow_px[1]) < 40  # yellow faded, not red


def test_vision_default_smart_jpeg_threshold_200k_compresses_noisy_receipt_keeps_clean_png(
    tmp_path: pathlib.Path,
):
    import os

    tool = VisionTool()
    assert tool.prefer_jpeg_over_bytes == 200_000

    clean_path = tmp_path / "clean_doc.png"
    Image.new("RGB", (800, 600), (255, 255, 255)).save(clean_path, format="PNG")
    clean_payload = encode_image_file(clean_path)
    assert clean_payload.media_type == "image/png"

    noisy_path = tmp_path / "noisy_receipt.png"
    Image.frombytes("RGB", (350, 350), os.urandom(350 * 350 * 3)).save(noisy_path, format="PNG")
    assert noisy_path.stat().st_size > 200_000
    noisy_payload = encode_image_file(noisy_path)
    assert noisy_payload.media_type == "image/jpeg"
    assert _decode_image_payload(noisy_payload.base64_data).size == (350, 350)


def test_x11_key_alias_normalization_and_scroll_clamp():
    cases = {
        "Enter": "Return",
        "Esc": "Escape",
        "Backspace": "BackSpace",
        "PgDn": "Page_Down",
        "PageUp": "Page_Up",
        "Space": "space",
        "Ctrl+A": "ctrl+a",
        "Control+Shift+S": "ctrl+shift+s",
        "ArrowDown": "Down",
        "Tab": "Tab",
        "Return": "Return",
    }
    for raw_key, expected in cases.items():
        cmd = build_x11_command("key", key=raw_key)
        assert cmd.endswith(f"key --clearmodifiers {expected}"), (raw_key, cmd)

    assert "click --repeat 50 5" in build_x11_command("scroll", direction="down", amount=500)
    assert "click --repeat 1 5" in build_x11_command("scroll", direction="down", amount=0)


@pytest.mark.parametrize("mode,size", [("http", (1280, 720)), ("x11", (1280, 800))])
async def test_gui_screen_diff_detects_small_checkbox_and_ignores_blinking_caret(
    mock_env,
    tmp_path: pathlib.Path,
    mode: str,
    size: tuple[int, int],
):
    from PIL import ImageDraw

    base = Image.new("RGB", size, (245, 245, 245))
    draw = ImageDraw.Draw(base)
    draw.rectangle((40, 40, size[0] - 40, 120), fill=(30, 60, 110))
    draw.rectangle((100, 200, 500, 232), outline=(100, 100, 100), fill=(255, 255, 255))
    draw.rectangle((100, 260, 118, 278), outline=(80, 80, 80), fill=(255, 255, 255))

    caret = base.copy()
    ImageDraw.Draw(caret).rectangle((108, 207, 109, 225), fill=(0, 0, 0))

    checked = base.copy()
    ImageDraw.Draw(checked).rectangle((103, 263, 115, 275), fill=(20, 120, 220))

    base_path = tmp_path / f"{mode}_base.png"
    caret_path = tmp_path / f"{mode}_caret.png"
    checked_path = tmp_path / f"{mode}_checked.png"
    base.save(base_path)
    caret.save(caret_path)
    checked.save(checked_path)

    tool = UnifiedGuiTool(mode=mode, settle_retry_delay_sec=0.0)  # type: ignore[arg-type]
    assert tool.unchanged_threshold_pct == 0.045

    mock_env.files["/tmp/_shot.png"] = base_path
    s0 = await tool.act(mock_env, "screenshot")
    assert not s0.is_error

    # Blinking caret must stay below threshold (ignored as unchanged)
    mock_env.files["/tmp/_shot.png"] = caret_path
    r_caret = await tool.act(mock_env, "click", x_norm=100, y_norm=100)
    assert r_caret.metadata["screen_changed"] is False

    # Small 18x18 checkbox toggle must be detected as screen_changed=True (no false WARN)
    mock_env.files["/tmp/_shot.png"] = checked_path
    r_chk = await tool.act(mock_env, "click", x_norm=85, y_norm=350)
    assert r_chk.metadata["screen_changed"] is True
    assert "WARN:" not in r_chk.output


async def test_gui_long_list_scroll_and_x11_http_grounding_precision(mock_env, tmp_path: pathlib.Path):
    from track2_harness.protocols import norm_to_screen_px

    # Dense 0..1000 rounding accuracy check on both canonical desktop resolutions
    for width, height in ((1280, 720), (1280, 800)):
        max_err = 0.0
        for xn in range(0, 1001, 25):
            px, _ = norm_to_screen_px(xn, 500, width, height)
            true_x = (xn / 1000.0) * (width - 1)
            max_err = max(max_err, abs(px - true_x))
        for yn in range(0, 1001, 25):
            _, py = norm_to_screen_px(500, yn, width, height)
            true_y = (yn / 1000.0) * (height - 1)
            max_err = max(max_err, abs(py - true_y))
        assert max_err <= 1.0

    # Simulate multi-step scroll + Vietnamese typing + click sequence on both modes
    for mode, size in (("x11", (1280, 800)), ("http", (1280, 720))):
        shot_a = tmp_path / f"seq_{mode}_a.png"
        shot_b = tmp_path / f"seq_{mode}_b.png"
        Image.new("RGB", size, (240, 240, 240)).save(shot_a)
        Image.new("RGB", size, (210, 225, 245)).save(shot_b)

        tool = UnifiedGuiTool(mode=mode, settle_retry_delay_sec=0.0)  # type: ignore[arg-type]
        mock_env.files["/tmp/_shot.png"] = shot_a
        assert not (await tool.act(mock_env, "screenshot")).is_error

        mock_env.files["/tmp/_shot.png"] = shot_b
        r_scroll = await tool.act(mock_env, "scroll", x_norm=500, y_norm=500, direction="down", amount=6)
        assert not r_scroll.is_error and r_scroll.metadata["screen_changed"] is True

        r_type = await tool.act(mock_env, "type_text", text="Nguyễn Thu Trang — 1.250.000 đ")
        assert not r_type.is_error

        r_key = await tool.act(mock_env, "key", key="Enter")
        assert not r_key.is_error

        r_click = await tool.act(mock_env, "click", x_norm=500, y_norm=500)
        assert not r_click.is_error


def test_http_scroll_dy_clamped_to_minus10_plus10():
    # d6.duyet-nghi-phep.s0102 returned HTTP 400 when |dy| > 10
    assert build_http_action_payload("scroll", width=1280, height=720, direction="down", amount=25)["dy"] == 10
    assert build_http_action_payload("scroll", width=1280, height=720, direction="up", amount=25)["dy"] == -10
    assert build_http_action_payload("scroll", width=1280, height=720, direction="down", amount=0)["dy"] == 1
    assert build_http_action_payload("scroll", width=1280, height=720, direction="up", amount=0)["dy"] == -1
    assert build_http_action_payload("scroll", width=1280, height=720, direction="down", amount=7)["dy"] == 7


def test_http_key_alias_normalization():
    cases = {
        "Enter": ["Return"],
        "Esc": ["Escape"],
        "Backspace": ["BackSpace"],
        "PgDn": ["Page_Down"],
        "PageUp": ["Page_Up"],
        "Space": ["space"],
        "Ctrl+A": ["ctrl", "a"],
        "Control+Shift+S": ["ctrl", "shift", "s"],
        "ArrowDown": ["Down"],
        "Tab": ["Tab"],
        "Return": ["Return"],
        "+": ["Return"],
    }
    for raw_key, expected in cases.items():
        assert build_http_action_payload("key", key=raw_key) == {"type": "key", "keys": expected}


def test_gui_action_spec_forbids_shell_escape_and_lists_new_actions():
    from track2_harness.tools.gui import GUI_ACTION_SPEC

    actions = GUI_ACTION_SPEC.parameters["properties"]["action"]["enum"]
    assert "triple_click" in actions
    assert "clear_and_type" in actions
    desc = GUI_ACTION_SPEC.description
    assert "run_shell" in desc
    assert "xdotool" in desc
    assert "gui.local:8000" in desc
    assert "clear_and_type" in desc
    assert "1..10" in desc


async def test_gui_triple_click_x11_and_http(mock_env, tmp_path: pathlib.Path):
    from track2_harness.tools.gui import build_http_action_sequence

    # X11 triple_click
    x11_cmd = build_x11_command("triple_click", width=1280, height=800, x_norm=500, y_norm=250)
    assert "xdotool mousemove 640 200 click --repeat 3 --delay 40 1" in x11_cmd
    with pytest.raises(ValueError, match="triple_click requires"):
        build_x11_command("triple_click", x_norm=500)

    # HTTP triple_click maps to click + ctrl+a
    seq = build_http_action_sequence("triple_click", width=1280, height=720, x_norm=500, y_norm=500)
    assert seq == [
        {"type": "click", "x": 640, "y": 360},
        {"type": "key", "keys": ["ctrl", "a"]},
    ]
    with pytest.raises(ValueError, match="triple_click requires"):
        build_http_action_sequence("triple_click", y_norm=500)

    # End-to-end act() on both modes
    shot_x11 = tmp_path / "tc_x11.png"
    shot_http = tmp_path / "tc_http.png"
    Image.new("RGB", (1280, 800), (240, 240, 240)).save(shot_x11)
    Image.new("RGB", (1280, 720), (240, 240, 240)).save(shot_http)

    mock_env.files["/tmp/_shot.png"] = shot_x11
    res_x11 = await UnifiedGuiTool(mode="x11").act(mock_env, "triple_click", x_norm=500, y_norm=250)
    assert not res_x11.is_error and len(res_x11.images) == 1

    mock_env.files["/tmp/_shot.png"] = shot_http
    mock_env.when("/v1/action", ExecResult(stdout='{"ok":true}\n__HTTP_STATUS__:200\n', stderr="", exit_code=0))
    res_http = await UnifiedGuiTool(mode="http").act(mock_env, "triple_click", x_norm=500, y_norm=500)
    assert not res_http.is_error and len(res_http.images) == 1
    assert res_http.metadata["payloads"] == seq


async def test_gui_clear_and_type_atomic_vietnamese_uppercase_x11_and_http(mock_env, tmp_path: pathlib.Path):
    import os
    import shutil
    import stat
    import subprocess

    from track2_harness.tools.gui import build_http_action_sequence

    sample_upper = "NHÀ THUỐC TÂN SA"

    # HTTP sequence: click -> ctrl+a -> BackSpace -> type (preserving exact uppercase Vietnamese)
    http_seq = build_http_action_sequence(
        "clear_and_type",
        width=1280,
        height=720,
        x_norm=250,
        y_norm=500,
        text=sample_upper,
    )
    assert http_seq == [
        {"type": "click", "x": 320, "y": 360},
        {"type": "key", "keys": ["ctrl", "a"]},
        {"type": "key", "keys": ["BackSpace"]},
        {"type": "type", "text": sample_upper},
    ]

    # Clear-only HTTP (empty text omits trailing type)
    clear_only_http = build_http_action_sequence("clear_and_type", text="")
    assert clear_only_http == [
        {"type": "key", "keys": ["ctrl", "a"]},
        {"type": "key", "keys": ["BackSpace"]},
    ]

    # X11 command runs atomically: triple_click -> BackSpace -> ctrl+a -> BackSpace -> UTF-8 clipboard paste
    x11_cmd = build_x11_command(
        "clear_and_type",
        width=1280,
        height=800,
        x_norm=500,
        y_norm=400,
        text=sample_upper,
    )
    assert "click --repeat 3 --delay 40 1" in x11_cmd
    assert "BackSpace" in x11_cmd
    assert "ctrl+a" in x11_cmd
    assert "LC_ALL=C.UTF-8" in x11_cmd
    assert sample_upper in x11_cmd

    clear_only_x11 = build_x11_command("clear_and_type", text="")
    assert "xclip" not in clear_only_x11
    assert "ctrl+a" in clear_only_x11 and "BackSpace" in clear_only_x11

    if shutil.which("sh") is not None:
        bin_dir = tmp_path / "cat_bin"
        bin_dir.mkdir()
        log_file = tmp_path / "cat_log.txt"
        clip_file = tmp_path / "cat_clip.txt"

        def _stub(name: str, body: str) -> None:
            p = bin_dir / name
            p.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
            p.chmod(p.stat().st_mode | stat.S_IXUSR)

        _stub("xclip", f"cat > '{clip_file}'; exit 0")
        _stub("xdotool", f"echo \"$*\" >> '{log_file}'; exit 0")
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}
        run = subprocess.run(["sh", "-c", x11_cmd], env=env, capture_output=True, text=True, check=False)
        assert run.returncode == 0
        assert clip_file.read_text(encoding="utf-8") == sample_upper
        log_text = log_file.read_text(encoding="utf-8")
        assert "click --repeat 3 --delay 40 1" in log_text
        assert "ctrl+a" in log_text
        assert "ctrl+v" in log_text

    # End-to-end HTTP act() stops on first error in multi-step clear_and_type
    shot = tmp_path / "cat_http.png"
    Image.new("RGB", (1280, 720), (240, 240, 240)).save(shot)
    mock_env.files["/tmp/_shot.png"] = shot
    call_count = 0

    def _fail_second(_cmd: str) -> ExecResult:
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            return ExecResult(stdout='{"error":"bad key"}\n__HTTP_STATUS__:400\n', stderr="", exit_code=0)
        return ExecResult(stdout='{"ok":true}\n__HTTP_STATUS__:200\n', stderr="", exit_code=0)

    mock_env.when("/v1/action", _fail_second)
    tool = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0.01)
    fail_res = await tool.act(mock_env, "clear_and_type", x_norm=250, y_norm=500, text=sample_upper)
    assert fail_res.is_error
    assert call_count == 2  # aborted before BackSpace and type
    assert fail_res.metadata["http_status"] == 400


async def test_gui_soft_json_error_and_timeout_skip_settle_retry(mock_env, tmp_path: pathlib.Path):
    shot = tmp_path / "soft_err.png"
    Image.new("RGB", (1280, 720), (240, 240, 240)).save(shot)
    mock_env.files["/tmp/_shot.png"] = shot

    tool = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0.01)
    assert not (await tool.act(mock_env, "screenshot")).is_error

    # HTTP 200 with {"ok": false} must be treated as error and skip settle retry
    mock_env.handlers.clear()
    mock_env.when("/v1/action", ExecResult(stdout='{"ok":false,"error":"blocked"}\n__HTTP_STATUS__:200\n', stderr="", exit_code=0))
    r_soft = await tool.act(mock_env, "click", x_norm=500, y_norm=500)
    assert r_soft.is_error
    assert r_soft.metadata.get("settle_retried") is False

    # Timed-out command must also be treated as error and skip settle retry
    mock_env.handlers.clear()
    mock_env.when("/v1/action", ExecResult(stdout="", stderr="timed out", exit_code=0, timed_out=True))
    r_to = await tool.act(mock_env, "click", x_norm=500, y_norm=500)
    assert r_to.is_error
    assert r_to.metadata.get("settle_retried") is False


async def test_gui_repeated_miss_suggests_zoom_crop_box(mock_env, tmp_path: pathlib.Path):
    shot = tmp_path / "same.png"
    Image.new("RGB", (1280, 800), (240, 240, 240)).save(shot)
    mock_env.files["/tmp/_shot.png"] = shot

    tool = UnifiedGuiTool(mode="x11", settle_retry_delay_sec=0.0)
    assert not (await tool.act(mock_env, "screenshot")).is_error
    await tool.act(mock_env, "click", x_norm=500, y_norm=500)
    r2 = await tool.act(mock_env, "click", x_norm=500, y_norm=500)
    assert r2.metadata["unchanged_streak"] == 2
    crop = r2.metadata.get("suggested_zoom_crop_box")
    assert crop is not None and len(crop) == 4
    assert f"crop_box={list(crop)}" in r2.output


async def test_gui_screenshot_cleans_up_remote_tmp_even_on_download_failure():
    cleaned: list[str] = []

    class _FailDownloadEnv:
        async def exec(self, command: str, timeout_sec: int = 15) -> ExecResult:
            if command.startswith("rm -f "):
                cleaned.append(command)
            return ExecResult(stdout="", stderr="", exit_code=0)

        async def download_file(self, remote_path: str, local_path: str) -> None:
            raise OSError("missing screenshot")

    res = await UnifiedGuiTool(mode="x11").act(_FailDownloadEnv(), "screenshot")
    assert res.is_error
    assert cleaned == ["rm -f /tmp/_shot.png"]


def test_vision_and_gui_jpeg_quality_tuning_and_validation(tmp_path: pathlib.Path):
    import os

    assert UnifiedGuiTool(mode="http").max_edge == 1280
    assert UnifiedGuiTool(mode="http").jpeg_quality == 85
    assert VisionTool().max_edge == 1600
    assert VisionTool().jpeg_quality == 90

    with pytest.raises(ValueError, match="jpeg_quality"):
        VisionTool(jpeg_quality=100)
    with pytest.raises(ValueError, match="jpeg_quality"):
        UnifiedGuiTool(mode="http", jpeg_quality=0)

    noisy_path = tmp_path / "noisy_q.png"
    Image.frombytes("RGB", (350, 350), os.urandom(350 * 350 * 3)).save(noisy_path, format="PNG")
    p90 = encode_image_file(noisy_path, prefer_jpeg_over_bytes=200_000, jpeg_quality=90)
    p80 = encode_image_file(noisy_path, prefer_jpeg_over_bytes=200_000, jpeg_quality=80)
    assert p90.media_type == "image/jpeg" and p80.media_type == "image/jpeg"
    assert len(p80.base64_data) < len(p90.base64_data)


# =============================================================================
# Sprint Round 2 (Issue #27): oscillation escalation, action batching, GUI_ONLY
# =============================================================================


async def test_gui_oscillation_escalation_tracks_repeated_regions_and_crop_box(
    mock_env,
    tmp_path: pathlib.Path,
):
    from PIL import ImageDraw

    def _screen(name: str, rect: tuple[int, int, int, int], color: tuple[int, int, int]) -> pathlib.Path:
        p = tmp_path / f"esc_{name}.png"
        im = Image.new("RGB", (1280, 800), (245, 245, 245))
        ImageDraw.Draw(im).rectangle(rect, fill=color)
        im.save(p)
        return p

    img_a = _screen("a", (40, 40, 260, 220), (20, 80, 200))
    img_b = _screen("b", (340, 120, 560, 320), (200, 60, 40))
    img_c = _screen("c", (640, 200, 880, 420), (30, 170, 90))
    img_d = _screen("d", (940, 320, 1200, 560), (160, 110, 20))
    img_e = _screen("e", (100, 500, 1180, 740), (90, 40, 180))

    tool = UnifiedGuiTool(mode="x11", settle_retry_delay_sec=0.0, batch_step_delay_sec=0.0)
    mock_env.files["/tmp/_shot.png"] = img_a
    assert not (await tool.act(mock_env, "screenshot")).is_error

    # 4-screen cycle: A -> B -> C -> D -> A -> B -> C
    mock_env.files["/tmp/_shot.png"] = img_b
    await tool.act(mock_env, "click", x_norm=850, y_norm=710)
    mock_env.files["/tmp/_shot.png"] = img_c
    await tool.act(mock_env, "click", x_norm=150, y_norm=710)
    mock_env.files["/tmp/_shot.png"] = img_d
    # Zoomed crop_box click mapping back to ~full-screen (850, 710):
    # width=1280, height=800, crop_box=(640, 400, 1280, 800) => x_norm=700->1088px (~850), y_norm=420->568px (~710)
    await tool.act(mock_env, "click", x_norm=700, y_norm=420, crop_box=(640, 400, 1280, 800))

    # Revisit #1 (D -> A)
    mock_env.files["/tmp/_shot.png"] = img_a
    r1 = await tool.act(mock_env, "click", x_norm=152, y_norm=708)
    assert r1.metadata["oscillation_count"] == 1
    assert r1.metadata["oscillation_loop_escalated"] is False
    assert "possible loop" in r1.output

    # Revisit #2 (A -> B)
    mock_env.files["/tmp/_shot.png"] = img_b
    r2 = await tool.act(mock_env, "click", x_norm=848, y_norm=712)
    assert r2.metadata["oscillation_count"] == 2
    assert r2.metadata["oscillation_loop_escalated"] is False
    assert "oscillation loop detected x2" in r2.output

    # Revisit #3 (B -> C): must escalate strongly and name repeated coordinates
    mock_env.files["/tmp/_shot.png"] = img_c
    r3 = await tool.act(mock_env, "click", x_norm=148, y_norm=712)
    assert r3.metadata["oscillation_count"] == 3
    assert r3.metadata["oscillation_loop_escalated"] is True
    assert r3.metadata["escalation_reason"] == "oscillation_loop_ge_3"
    assert "WARN: oscillation loop ESCALATED x3" in r3.output
    assert "STOP CLICKING" in r3.output
    assert "search/filter" in r3.output
    assert "Ctrl+F" in r3.output
    regions = r3.metadata["repeated_regions"]
    assert len(regions) >= 2
    assert all(r["count"] >= 2 for r in regions[:2])
    coords = [(r["x_norm"], r["y_norm"]) for r in regions]
    assert any(abs(x - 850) <= 30 and abs(y - 710) <= 30 for x, y in coords)
    assert any(abs(x - 150) <= 30 and abs(y - 710) <= 30 for x, y in coords)

    # Progress to novel screen resets oscillation count and escalation flag with no WARN
    mock_env.files["/tmp/_shot.png"] = img_e
    r_reset = await tool.act(mock_env, "click", x_norm=500, y_norm=300)
    assert r_reset.metadata["loop_detected"] is False
    assert r_reset.metadata["oscillation_count"] == 0
    assert r_reset.metadata["oscillation_loop_escalated"] is False
    assert r_reset.metadata["repeated_regions"] == []
    assert "WARN:" not in r_reset.output


async def test_gui_dead_click_tracks_no_progress_regions(mock_env, tmp_path: pathlib.Path):
    shot = tmp_path / "dead.png"
    Image.new("RGB", (1280, 720), (240, 240, 240)).save(shot)
    mock_env.files["/tmp/_shot.png"] = shot

    tool = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0.0)
    await tool.act(mock_env, "screenshot")

    r1 = await tool.act(mock_env, "click", x_norm=400, y_norm=300)
    assert r1.metadata["no_progress_regions"] == [{"x_norm": 400, "y_norm": 300, "count": 1}]
    assert "Repeated dead region" not in r1.output

    r2 = await tool.act(mock_env, "click", x_norm=405, y_norm=298)
    assert r2.metadata["no_progress_regions"][0]["count"] == 2
    assert "Repeated dead region" in r2.output
    assert "stop clicking this spot" in r2.output


@pytest.mark.parametrize("mode,size", [("http", (1280, 720)), ("x11", (1280, 800))])
async def test_gui_action_batch_multifield_vietnamese_success(
    tmp_path: pathlib.Path,
    mode: str,
    size: tuple[int, int],
):
    from PIL import ImageDraw

    frames = []
    for i in range(4):
        p = tmp_path / f"batch_{mode}_{i}.png"
        im = Image.new("RGB", size, (245, 245, 245))
        ImageDraw.Draw(im).rectangle((40, 40 + i * 110, 420, 120 + i * 110), fill=(30 + i * 40, 90, 180 - i * 30))
        im.save(p)
        frames.append(p)

    class _BatchEnv:
        def __init__(self) -> None:
            self.frame_idx = 0
            self.action_cmds: list[str] = []

        async def exec(self, command: str, timeout_sec: int = 15) -> ExecResult:
            if "/v1/screenshot" in command or "import -window root" in command:
                return ExecResult(stdout="", stderr="", exit_code=0)
            if command.startswith("rm -f "):
                return ExecResult(stdout="", stderr="", exit_code=0)
            self.action_cmds.append(command)
            if self.frame_idx < len(frames) - 1:
                self.frame_idx += 1
            if mode == "http":
                return ExecResult(stdout='{"ok":true}\n__HTTP_STATUS__:200\n', stderr="", exit_code=0)
            return ExecResult(stdout="", stderr="", exit_code=0)

        async def download_file(self, remote_path: str, local_path: str) -> None:
            pathlib.Path(local_path).write_bytes(frames[self.frame_idx].read_bytes())

    env = _BatchEnv()
    tool = UnifiedGuiTool(mode=mode, settle_retry_delay_sec=0.0, batch_step_delay_sec=0.0)  # type: ignore[arg-type]
    await tool.act(env, "screenshot")

    sample_vn = "Nguyễn Thu Trang — 1.250.000 đ"
    res = await tool.act(
        env,
        "batch",
        actions=[
            {"action": "clear_and_type", "x_norm": 300, "y_norm": 200, "text": sample_vn},
            {"action": "clear_and_type", "x_norm": 300, "y_norm": 320, "text": "HÓA ĐƠN VAT #009"},
            {"action": "key", "key": "Enter"},
        ],
    )
    assert not res.is_error
    assert res.metadata["total_steps"] == 3
    assert res.metadata["executed_steps"] == 3
    assert res.metadata["completed_steps"] == 3
    assert res.metadata["skipped_steps"] == 0
    assert res.metadata["stopped_reason"] is None
    assert len(res.images) == 1
    _assert_no_raw_base64(res.metadata)
    joined = "\n".join(env.action_cmds)
    assert sample_vn in joined
    if mode == "x11":
        assert "LC_ALL=C.UTF-8" in joined
        assert "xclip -selection clipboard" in joined
        assert "ctrl+v" in joined


async def test_gui_action_batch_fail_fast_on_step_error_http_and_x11(tmp_path: pathlib.Path):
    shot = tmp_path / "bf_err.png"
    Image.new("RGB", (1280, 720), (240, 240, 240)).save(shot)

    # HTTP 400 on step 2 aborts before step 3 and still captures post-error screenshot
    class _HttpFailEnv:
        def __init__(self) -> None:
            self.action_calls = 0
            self.shot_calls = 0

        async def exec(self, command: str, timeout_sec: int = 15) -> ExecResult:
            if "/v1/screenshot" in command:
                self.shot_calls += 1
                return ExecResult(stdout="", stderr="", exit_code=0)
            if command.startswith("rm -f "):
                return ExecResult(stdout="", stderr="", exit_code=0)
            self.action_calls += 1
            if self.action_calls == 2:
                return ExecResult(stdout='{"error":"boom"}\n__HTTP_STATUS__:400\n', stderr="", exit_code=0)
            return ExecResult(stdout='{"ok":true}\n__HTTP_STATUS__:200\n', stderr="", exit_code=0)

        async def download_file(self, remote_path: str, local_path: str) -> None:
            pathlib.Path(local_path).write_bytes(shot.read_bytes())

    http_env = _HttpFailEnv()
    tool_http = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0.0, batch_step_delay_sec=0.0)
    res_http = await tool_http.act(
        http_env,
        "batch",
        actions=[
            {"action": "click", "x_norm": 100, "y_norm": 100},
            {"action": "click", "x_norm": 200, "y_norm": 200},
            {"action": "click", "x_norm": 300, "y_norm": 300},
        ],
    )
    assert res_http.is_error
    assert res_http.metadata["stopped_reason"] == "step_error"
    assert res_http.metadata["failed_step"] == 2
    assert res_http.metadata["completed_steps"] == 1
    assert res_http.metadata["executed_steps"] == 2
    assert res_http.metadata["skipped_steps"] == 1
    assert http_env.action_calls == 2
    assert len(res_http.images) == 1

    # Soft JSON error {"ok": false} on step 2 also fails fast
    class _SoftErrEnv(_HttpFailEnv):
        async def exec(self, command: str, timeout_sec: int = 15) -> ExecResult:
            if "/v1/screenshot" in command or command.startswith("rm -f "):
                return ExecResult(stdout="", stderr="", exit_code=0)
            self.action_calls += 1
            if self.action_calls == 2:
                return ExecResult(stdout='{"ok":false,"error":"blocked"}\n__HTTP_STATUS__:200\n', stderr="", exit_code=0)
            return ExecResult(stdout='{"ok":true}\n__HTTP_STATUS__:200\n', stderr="", exit_code=0)

    soft_env = _SoftErrEnv()
    res_soft = await tool_http.act(
        soft_env,
        "batch",
        actions=[
            {"action": "click", "x_norm": 100, "y_norm": 100},
            {"action": "click", "x_norm": 200, "y_norm": 200},
            {"action": "click", "x_norm": 300, "y_norm": 300},
        ],
    )
    assert res_soft.is_error
    assert res_soft.metadata["stopped_reason"] == "step_error"
    assert res_soft.metadata["failed_step"] == 2
    assert soft_env.action_calls == 2

    # X11 non-zero exit on step 2 fails fast
    class _X11FailEnv(_HttpFailEnv):
        async def exec(self, command: str, timeout_sec: int = 15) -> ExecResult:
            if "import -window root" in command or command.startswith("rm -f "):
                return ExecResult(stdout="", stderr="", exit_code=0)
            self.action_calls += 1
            if self.action_calls == 2:
                return ExecResult(stdout="", stderr="xdotool failed", exit_code=1)
            return ExecResult(stdout="", stderr="", exit_code=0)

    x11_env = _X11FailEnv()
    tool_x11 = UnifiedGuiTool(mode="x11", settle_retry_delay_sec=0.0, batch_step_delay_sec=0.0)
    res_x11 = await tool_x11.act(
        x11_env,
        "batch",
        actions=[
            {"action": "click", "x_norm": 100, "y_norm": 100},
            {"action": "click", "x_norm": 200, "y_norm": 200},
            {"action": "click", "x_norm": 300, "y_norm": 300},
        ],
    )
    assert res_x11.is_error
    assert res_x11.metadata["stopped_reason"] == "step_error"
    assert res_x11.metadata["failed_step"] == 2
    assert x11_env.action_calls == 2
    assert len(res_x11.images) == 1


async def test_gui_action_batch_fail_fast_on_unchanged_screen(mock_env, tmp_path: pathlib.Path):
    shot = tmp_path / "unchanged_batch.png"
    Image.new("RGB", (1280, 720), (240, 240, 240)).save(shot)
    mock_env.files["/tmp/_shot.png"] = shot
    mock_env.when("/v1/action", ExecResult(stdout='{"ok":true}\n__HTTP_STATUS__:200\n', stderr="", exit_code=0))

    tool = UnifiedGuiTool(
        mode="http",
        settle_retry_delay_sec=0.0,
        batch_step_delay_sec=0.0,
        batch_unchanged_abort_streak=2,
    )
    await tool.act(mock_env, "screenshot")

    res = await tool.act(
        mock_env,
        "batch",
        actions=[
            {"action": "click", "x_norm": 500, "y_norm": 500},
            {"action": "click", "x_norm": 500, "y_norm": 500},
            {"action": "click", "x_norm": 500, "y_norm": 500},
            {"action": "click", "x_norm": 500, "y_norm": 500},
        ],
    )
    assert not res.is_error
    assert res.metadata["stopped_reason"] == "screen_unchanged"
    assert res.metadata["executed_steps"] == 2
    assert res.metadata["completed_steps"] == 2
    assert res.metadata["skipped_steps"] == 2
    assert len(res.images) == 1
    assert "screen_unchanged" in res.output


async def test_gui_action_batch_validation_and_feature_flag(mock_env):
    from track2_harness.tools.gui import build_gui_action_spec

    spec_on = build_gui_action_spec(enable_batching=True, max_batch_steps=5)
    assert "batch" in spec_on.parameters["properties"]["action"]["enum"]
    assert "actions" in spec_on.parameters["properties"]
    assert spec_on.parameters["properties"]["actions"]["maxItems"] == 5

    spec_off = build_gui_action_spec(enable_batching=False)
    assert "batch" not in spec_off.parameters["properties"]["action"]["enum"]
    assert "actions" not in spec_off.parameters["properties"]

    tool_disabled = UnifiedGuiTool(mode="http", enable_batching=False)
    r_off = await tool_disabled.act(mock_env, "batch", actions=[{"action": "key", "key": "Enter"}])
    assert r_off.is_error and r_off.metadata["batch_disabled"] is True

    tool = UnifiedGuiTool(mode="http", max_batch_steps=5)
    # Empty batch
    r_empty = await tool.act(mock_env, "batch", actions=[])
    assert r_empty.is_error and r_empty.metadata["stopped_reason"] == "invalid_batch"
    assert r_empty.metadata["executed_steps"] == 0

    # Exceeds max_batch_steps
    too_many = [{"action": "key", "key": "Tab"} for _ in range(6)]
    r_limit = await tool.act(mock_env, "batch", actions=too_many)
    assert r_limit.is_error and r_limit.metadata["stopped_reason"] == "batch_limit_exceeded"
    assert r_limit.metadata["executed_steps"] == 0

    # Disallowed nested actions
    for forbidden in ("batch", "screenshot", "zoom"):
        r_bad = await tool.act(mock_env, "batch", actions=[{"action": forbidden}])
        assert r_bad.is_error and r_bad.metadata["stopped_reason"] == "invalid_batch_step"
        assert r_bad.metadata["executed_steps"] == 0

    # Invalid sub-action args fail atomically before step 1 runs
    calls_before = len(mock_env.commands)
    r_bad_args = await tool.act(
        mock_env,
        "batch",
        actions=[
            {"action": "key", "key": "Tab"},
            {"action": "click", "x_norm": 500},  # missing y_norm
        ],
    )
    assert r_bad_args.is_error and r_bad_args.metadata["stopped_reason"] == "invalid_batch_step"
    assert r_bad_args.metadata["executed_steps"] == 0
    assert len(mock_env.commands) == calls_before


def test_detect_gui_only_shell_violation_cases():
    from track2_harness.tools.gui import detect_gui_only_shell_violation, format_gui_only_block_message

    # Blocked in http & x11 modes
    assert detect_gui_only_shell_violation(
        "curl -s http://erp.local/api/leaves",
        gui_mode="http",
        reachable_services=("gui.local",),
    ) == ["erp.local"]
    assert detect_gui_only_shell_violation(
        "curl -s http://gui.local:8000/v1/screenshot -o /tmp/a.png",
        gui_mode="http",
        reachable_services=("gui.local",),
    ) == ["gui.local"]
    assert detect_gui_only_shell_violation(
        "wget http://hr.local/export",
        gui_mode="x11",
        reachable_services=(),
    ) == ["hr.local"]
    assert detect_gui_only_shell_violation(
        "python3 -c \"import urllib.request; urllib.request.urlopen('http://erp.local')\"",
        gui_mode="http",
        reachable_services=("gui.local",),
    ) == ["erp.local"]
    assert detect_gui_only_shell_violation(
        "python3 -c \"import requests; requests.get('http://shop.local/items')\"",
        gui_mode="x11",
        reachable_services=(),
    ) == ["shop.local"]

    # Local file reads mentioning URLs must NOT be blocked
    assert detect_gui_only_shell_violation(
        "pdftotext /app/quy_che.pdf - | grep erp.local",
        gui_mode="http",
        reachable_services=("gui.local",),
    ) == []
    assert detect_gui_only_shell_violation("cat /app/notes.txt", gui_mode="http") == []
    assert detect_gui_only_shell_violation(
        "python3 -c \"import json; print(json.dumps({'url': 'http://erp.local'}))\"",
        gui_mode="http",
    ) == []

    # Reachable non-GUI hybrid service allowed; gui.local and unreachable erp.local still blocked
    assert detect_gui_only_shell_violation(
        "curl -s http://mail.local/api/inbox",
        gui_mode="http",
        reachable_services=("gui.local", "mail.local"),
    ) == []
    assert detect_gui_only_shell_violation(
        "curl -s http://mail.local/ && curl -s http://erp.local/ && curl -s http://gui.local:8000/",
        gui_mode="http",
        reachable_services=("gui.local", "mail.local"),
    ) == ["erp.local", "gui.local"]

    # Incomplete probe: gui.local still blocked, unknown external host not falsely blocked
    assert detect_gui_only_shell_violation(
        "curl -s http://gui.local:8000/v1/screenshot",
        gui_mode="http",
        probe_incomplete=True,
    ) == ["gui.local"]
    assert detect_gui_only_shell_violation(
        "curl -s http://erp.local/api",
        gui_mode="http",
        probe_incomplete=True,
    ) == []

    # gui_mode="none" never blocks
    assert detect_gui_only_shell_violation("curl -s http://erp.local/api", gui_mode="none") == []

    # Raw RFC1918 container IP targets and /etc/hosts writes
    assert detect_gui_only_shell_violation(
        "curl -s http://172.25.0.3:8080/api",
        gui_mode="http",
        probe_incomplete=True,
    ) == ["172.25.0.3"]
    assert detect_gui_only_shell_violation(
        "for i in 2 3; do curl -s http://172.25.0.$i:8080/; done",
        gui_mode="http",
    ) == ["172.25.0.$i"]
    assert detect_gui_only_shell_violation(
        'python3 -c "import socket; socket.create_connection((\'172.25.0.3\', 8080))"',
        gui_mode="http",
    ) == ["172.25.0.3"]
    assert detect_gui_only_shell_violation(
        'echo "172.25.0.3 erp.local" >> /etc/hosts',
        gui_mode="http",
    ) == ["etc-hosts-write"]
    # Legitimate JSON payload containing RFC1918 IP must NOT be blocked when service is reachable
    assert detect_gui_only_shell_violation(
        "curl -X POST http://mail.local/send -d '{\"ip\":\"192.168.1.5\"}'",
        gui_mode="http",
        reachable_services=("gui.local", "mail.local"),
    ) == []

    msg = format_gui_only_block_message(["erp.local"], gui_mode="http")
    assert "GUI_ONLY BLOCKED" in msg
    assert "erp.local" in msg
    assert "gui_action" in msg


async def test_agent_wiring_gui_only_guard_batching_and_oscillation_escalation(tmp_path: pathlib.Path):
    from types import SimpleNamespace

    from track2_harness.agent import VNPTAgent
    from track2_harness.protocols import BootstrapInfo, ToolResult

    def _resp(tool_name: str, args: dict[str, object], call_id: str) -> object:
        fn = SimpleNamespace(name=tool_name, arguments=json.dumps(args, ensure_ascii=False))
        tc = SimpleNamespace(id=call_id, function=fn)
        msg = SimpleNamespace(content="", reasoning_content=None, tool_calls=[tc])
        choice = SimpleNamespace(message=msg, finish_reason="tool_calls")
        usage = SimpleNamespace(prompt_tokens=100, completion_tokens=20, prompt_tokens_details=None)
        return SimpleNamespace(choices=[choice], usage=usage)

    class _FakeLLM:
        def __init__(self, script: list[tuple[str, dict[str, object]]]) -> None:
            self.script = script
            self.calls: list[dict[str, object]] = []

        async def chat_completion(self, tier, messages, tools=None, **kwargs):
            self.calls.append({"tier": tier, "tools": tools, "effort": kwargs.get("reasoning_effort")})
            name, args = self.script[len(self.calls) - 1]
            return _resp(name, args, f"c{len(self.calls)}")

    class _FakeBootstrap:
        async def inspect(self, env):
            return BootstrapInfo(
                cwd="/app",
                files_tree="",
                has_session_cookie=False,
                has_gui_token=True,
                has_x11_display=False,
                gui_mode="http",
                reachable_services=("gui.local",),
                installed_tools={},
                raw_summary="gui_mode=http | reachable_services=['gui.local:8000']",
            )

    class _FakeShell:
        def __init__(self) -> None:
            self.commands: list[str] = []

        async def run(self, env, command: str, timeout_sec: int = 60):
            self.commands.append(command)
            return ToolResult(output="ok", is_error=False)

    class _FakeGui:
        def __init__(self) -> None:
            self.actions_seen: list[tuple[str, object]] = []

        async def act(self, env, action, x_norm=None, y_norm=None, text=None, key=None, direction=None,
                      amount=3, end_x_norm=None, end_y_norm=None, crop_box=None, wait_sec=0.5, actions=None):
            self.actions_seen.append((action, actions))
            if action == "click":
                return ToolResult(
                    output="oscillation escalated",
                    metadata={
                        "loop_detected": True,
                        "oscillation_count": 3,
                        "oscillation_loop_escalated": True,
                        "repeated_regions": [{"x_norm": 850, "y_norm": 710, "count": 3}],
                    },
                )
            return ToolResult(output="batch ok", metadata={"completed_steps": len(actions or [])})

    class _FakeVerifier:
        async def verify_outputs(self, env, summary, instruction=""):
            return ToolResult(output="VERIFIED", is_error=False)

    class _DummyEnv:
        async def exec(self, command: str, timeout_sec: int = 15):
            return ExecResult(stdout="", stderr="", exit_code=0)

        async def upload_file(self, src: str, dst: str):
            return None

        async def download_file(self, src: str, dst: str):
            return None

    # 1) All 3 flags ON: blocks curl BEFORE shell_tool.run, exposes batch, escalates oscillation to v-pro medium
    shell_on = _FakeShell()
    gui_on = _FakeGui()
    llm_on = _FakeLLM([
        ("run_shell", {"command": "curl -X POST http://erp.local/api/approve"}),
        ("gui_action", {"action": "batch", "actions": [{"action": "key", "key": "Enter"}]}),
        ("gui_action", {"action": "click", "x_norm": 850, "y_norm": 710}),
        ("finish_task", {"summary": "done"}),
    ])
    agent_on = VNPTAgent(
        logs_dir=tmp_path / "on",
        llm_client=llm_on,
        bootstrapper=_FakeBootstrap(),
        shell_tool=shell_on,
        verifier=_FakeVerifier(),
        gui_tool_factory=lambda _m: gui_on,
        enable_pre_commit_hold=True,
        enable_pre_finish_audit=False,
        enable_gui_batching=True,
        enable_gui_oscillation_escalation=True,
        enable_gui_only_shell_guard=True,
    )
    await agent_on.run("test task", _DummyEnv(), None)
    assert shell_on.commands == []  # blocked BEFORE shell_tool.run & before PRE-COMMIT HOLD
    assert gui_on.actions_seen[0] == ("batch", [{"action": "key", "key": "Enter"}])
    # Step 4 (after escalated oscillation on step 3) must be routed to v-pro medium
    assert llm_on.calls[3]["tier"] == "pro"
    assert llm_on.calls[3]["effort"] == "medium"
    gui_spec_on = next(t for t in llm_on.calls[0]["tools"] if t["function"]["name"] == "gui_action")
    assert "batch" in gui_spec_on["function"]["parameters"]["properties"]["action"]["enum"]
    traj_on = (tmp_path / "on" / "trajectory.json").read_text(encoding="utf-8")
    assert "GUI_ONLY BLOCKED" in traj_on
    assert "GUI STRATEGY SWITCH" in traj_on

    # 2) Guard & batching flags OFF: curl reaches shell_tool.run (pre_commit off) and 'batch' is hidden
    shell_off = _FakeShell()
    gui_off = _FakeGui()
    llm_off = _FakeLLM([
        ("run_shell", {"command": "curl -s http://erp.local/api/list"}),
        ("finish_task", {"summary": "done"}),
    ])
    agent_off = VNPTAgent(
        logs_dir=tmp_path / "off",
        llm_client=llm_off,
        bootstrapper=_FakeBootstrap(),
        shell_tool=shell_off,
        verifier=_FakeVerifier(),
        gui_tool_factory=lambda _m: gui_off,
        enable_pre_commit_hold=False,
        enable_pre_finish_audit=False,
        enable_gui_batching=False,
        enable_gui_oscillation_escalation=False,
        enable_gui_only_shell_guard=False,
    )
    await agent_off.run("test task", _DummyEnv(), None)
    assert shell_off.commands == ["curl -s http://erp.local/api/list"]
    gui_spec_off = next(t for t in llm_off.calls[0]["tools"] if t["function"]["name"] == "gui_action")
    assert "batch" not in gui_spec_off["function"]["parameters"]["properties"]["action"]["enum"]


async def test_gui_zoom_enhance_adaptive_upscale_and_repeated_zoom_guard(mock_env, tmp_path: pathlib.Path):
    from PIL import ImageDraw

    shot = tmp_path / "tiny_strip.png"
    im = Image.new("RGB", (1280, 800), (245, 245, 245))
    draw = ImageDraw.Draw(im)
    draw.rectangle((100, 295, 380, 320), fill=(210, 210, 210))
    draw.ellipse((150, 298, 170, 318), fill=(180, 110, 110))
    im.save(shot)
    mock_env.files["/tmp/_shot.png"] = shot

    tool = UnifiedGuiTool(mode="x11", settle_retry_delay_sec=0.0)
    z1 = await tool.act(mock_env, "zoom", crop_box=[100, 295, 380, 320], enhance="auto")
    assert not z1.is_error
    assert z1.metadata["enhance"] == "auto"
    assert z1.metadata["repeated_zoom"] is False
    # 280x25 strip must upscale adaptively (>2x, up to 4x -> 1120x100)
    assert z1.images[0].width > 560
    assert z1.images[0].width == 1120 and z1.images[0].height == 100
    assert "repeated zoom" not in z1.output

    # Same (crop_box, enhance) again triggers repeated_zoom warning
    z2 = await tool.act(mock_env, "zoom", crop_box=[100, 295, 380, 320], enhance="auto")
    assert not z2.is_error
    assert z2.metadata["repeated_zoom"] is True
    assert "WARN: repeated zoom on same/overlapping crop_box" in z2.output

    # Switching enhance mode to red_stamp is allowed cleanly without repeated_zoom warning
    z3 = await tool.act(mock_env, "zoom", crop_box=[100, 295, 380, 320], enhance="red_stamp")
    assert not z3.is_error
    assert z3.metadata["enhance"] == "red_stamp"
    assert z3.metadata["repeated_zoom"] is False

    # Invalid enhance rejected cleanly
    z_bad = await tool.act(mock_env, "zoom", crop_box=[100, 295, 380, 320], enhance="invalid")  # type: ignore[arg-type]
    assert z_bad.is_error


def test_gui_hyphen_key_normalization_tkinter_clear_and_x11_shell_guard():
    from track2_harness.tools.gui import (
        _normalize_http_keys,
        _normalize_x11_key,
        detect_gui_only_shell_violation,
    )

    assert _normalize_x11_key("ctrl-slash") == "ctrl+slash"
    assert _normalize_x11_key("ctrl-a") == "ctrl+a"
    assert _normalize_x11_key("shift-End") == "shift+End"
    assert _normalize_http_keys("ctrl-slash") == ["ctrl", "slash"]

    cmd = build_x11_command("clear_and_type", width=1280, height=800, x_norm=500, y_norm=400, text="Đường cát trắng")
    assert "Home" in cmd
    assert "shift+End" in cmd
    assert "ctrl+a" in cmd
    assert "BackSpace" in cmd

    assert detect_gui_only_shell_violation("DISPLAY=:99 xdotool key Delete", gui_mode="x11") == ["x11-gui-shell"]
    assert detect_gui_only_shell_violation("DISPLAY=:99 import -window root /tmp/x.png", gui_mode="x11") == ["x11-gui-shell"]
    assert detect_gui_only_shell_violation("xdotool key Return", gui_mode="http") == ["x11-gui-shell"]
    assert detect_gui_only_shell_violation("python3 -c 'print(1+1)'", gui_mode="x11") == []
    assert detect_gui_only_shell_violation("pdftotext /app/doc.pdf -", gui_mode="x11") == []


async def test_gui_history_window_24_and_interrupted_revisit_escalation(mock_env, tmp_path: pathlib.Path):
    from PIL import ImageDraw

    screens = []
    for i in range(14):
        p = tmp_path / f"hw_{i}.png"
        im = Image.new("RGB", (1280, 800), (245, 245, 245))
        x0 = 40 + (i % 7) * 160
        y0 = 40 + (i // 7) * 340
        ImageDraw.Draw(im).rectangle((x0, y0, x0 + 130, y0 + 260), fill=(20 + i * 15, 90, 220 - i * 10))
        im.save(p)
        screens.append(p)

    tool = UnifiedGuiTool(mode="x11", settle_retry_delay_sec=0.0)
    assert tool.history_window == 24

    mock_env.files["/tmp/_shot.png"] = screens[0]
    await tool.act(mock_env, "screenshot")
    for i in range(1, 13):
        mock_env.files["/tmp/_shot.png"] = screens[i]
        await tool.act(mock_env, "click", x_norm=300, y_norm=680)

    # Revisit screen 0 after 12 distinct screens -> caught by history_window=24
    mock_env.files["/tmp/_shot.png"] = screens[0]
    r1 = await tool.act(mock_env, "click", x_norm=50, y_norm=680)
    assert r1.metadata["loop_detected"] is True
    assert r1.metadata["loop_steps_ago"] == 13

    # Interleave a novel screen, then revisit twice more -> sum(recent_revisited_window) == 3 escalates
    mock_env.files["/tmp/_shot.png"] = screens[13]
    await tool.act(mock_env, "click", x_norm=200, y_norm=680)

    mock_env.files["/tmp/_shot.png"] = screens[1]
    await tool.act(mock_env, "click", x_norm=300, y_norm=680)

    mock_env.files["/tmp/_shot.png"] = screens[2]
    r3 = await tool.act(mock_env, "click", x_norm=300, y_norm=680)
    assert r3.metadata["oscillation_loop_escalated"] is True
    assert "STOP CLICKING" in r3.output


async def test_gui_overlapping_zoom_loop_escalation_and_batch_limit_8(tmp_path: pathlib.Path):
    from types import SimpleNamespace

    from PIL import ImageDraw

    from track2_harness.agent import VNPTAgent
    from track2_harness.protocols import BootstrapInfo, ToolResult
    from track2_harness.tools.gui import build_gui_action_spec

    shot_a = tmp_path / "ov_a.png"
    shot_b = tmp_path / "ov_b.png"
    im_a = Image.new("RGB", (1280, 800), (245, 245, 245))
    ImageDraw.Draw(im_a).rectangle((80, 280, 420, 330), fill=(200, 200, 200))
    im_a.save(shot_a)
    im_b = Image.new("RGB", (1280, 800), (210, 230, 250))
    ImageDraw.Draw(im_b).rectangle((100, 100, 900, 600), fill=(30, 90, 200))
    im_b.save(shot_b)

    class _OvEnv:
        def __init__(self) -> None:
            self.curr = shot_a

        async def exec(self, command: str, timeout_sec: int = 15) -> ExecResult:
            return ExecResult(stdout="", stderr="", exit_code=0)

        async def download_file(self, remote_path: str, local_path: str) -> None:
            pathlib.Path(local_path).write_bytes(self.curr.read_bytes())

        async def upload_file(self, src: str, dst: str) -> None:
            return None

    env = _OvEnv()
    tool = UnifiedGuiTool(mode="x11", settle_retry_delay_sec=0.0, batch_step_delay_sec=0.0)
    assert tool.max_batch_steps == 8
    assert build_gui_action_spec(enable_batching=True).parameters["properties"]["actions"]["maxItems"] == 8

    await tool.act(env, "screenshot")
    z1 = await tool.act(env, "zoom", crop_box=[100, 296, 380, 316], enhance="auto")
    assert z1.metadata["repeated_zoom"] is False
    assert z1.metadata["consecutive_zooms"] == 1
    assert z1.metadata["zoom_loop_escalated"] is False

    # Jittered overlapping crop (same enhance="auto") must trigger repeated_zoom + tiny-strip tip
    z2 = await tool.act(env, "zoom", crop_box=[110, 298, 375, 314], enhance="auto")
    assert z2.metadata["repeated_zoom"] is True
    assert z2.metadata["consecutive_zooms"] == 2
    assert z2.metadata["zoom_loop_escalated"] is False
    assert "<35px tall" in z2.output

    # 3rd consecutive zoom triggers zoom_loop_escalated=True even on a non-overlapping box
    z3 = await tool.act(env, "zoom", crop_box=[100, 400, 500, 600], enhance="auto")
    assert z3.metadata["consecutive_zooms"] == 3
    assert z3.metadata["zoom_loop_escalated"] is True
    assert "WARN: zoom loop ESCALATED" in z3.output

    # 7-step form batch succeeds cleanly under default max_batch_steps=8, and screen change resets zoom counter
    class _ProgressBatchEnv(_OvEnv):
        def __init__(self) -> None:
            super().__init__()
            self.step = 0

        async def download_file(self, remote_path: str, local_path: str) -> None:
            self.step += 1
            p = tmp_path / f"ov_b_{self.step}.png"
            im = Image.new("RGB", (1280, 800), (210, 230, 250))
            ImageDraw.Draw(im).rectangle((60 + self.step * 80, 100, 200 + self.step * 80, 500), fill=(30, 90, 200))
            im.save(p)
            pathlib.Path(local_path).write_bytes(p.read_bytes())

    b_env = _ProgressBatchEnv()
    b_res = await tool.act(
        b_env,
        "batch",
        actions=[
            {"action": "type_text", "text": "A"},
            {"action": "key", "key": "Tab"},
            {"action": "type_text", "text": "B"},
            {"action": "key", "key": "Tab"},
            {"action": "type_text", "text": "C"},
            {"action": "key", "key": "Tab"},
            {"action": "type_text", "text": "D"},
        ],
    )
    assert not b_res.is_error
    assert b_res.metadata["completed_steps"] == 7
    assert tool._consecutive_zooms == 0

    # VNPTAgent wiring: zoom_loop_escalated routes next turn to v-pro medium with [GUI STRATEGY SWITCH]
    def _resp(tool_name: str, args: dict[str, object], cid: str) -> object:
        fn = SimpleNamespace(name=tool_name, arguments=json.dumps(args, ensure_ascii=False))
        tc = SimpleNamespace(id=cid, function=fn)
        msg = SimpleNamespace(content="", reasoning_content=None, tool_calls=[tc])
        choice = SimpleNamespace(message=msg, finish_reason="tool_calls")
        usage = SimpleNamespace(prompt_tokens=80, completion_tokens=10, prompt_tokens_details=None)
        return SimpleNamespace(choices=[choice], usage=usage)

    class _FakeLLM:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []
            self.script = [
                ("gui_action", {"action": "zoom", "crop_box": [100, 296, 380, 316], "enhance": "auto"}),
                ("finish_task", {"summary": "ok"}),
            ]

        async def chat_completion(self, tier, messages, tools=None, **kwargs):
            self.calls.append({"tier": tier, "effort": kwargs.get("reasoning_effort")})
            n, a = self.script[len(self.calls) - 1]
            return _resp(n, a, f"z{len(self.calls)}")

    class _FakeBoot:
        async def inspect(self, env):
            return BootstrapInfo("/app", "", False, False, True, "x11", (), {}, "gui_mode=x11")

    class _FakeGui:
        async def act(self, env, **kwargs):
            return ToolResult(
                output="zoomed",
                metadata={"consecutive_zooms": 3, "zoom_loop_escalated": True},
            )

    class _FakeVer:
        async def verify_outputs(self, env, summary, instruction=""):
            return ToolResult(output="OK", is_error=False)

    llm = _FakeLLM()
    agent = VNPTAgent(
        logs_dir=tmp_path / "zl",
        llm_client=llm,
        bootstrapper=_FakeBoot(),
        verifier=_FakeVer(),
        gui_tool_factory=lambda _m: _FakeGui(),
        enable_pre_finish_audit=False,
        enable_gui_oscillation_escalation=True,
    )
    await agent.run("t", env, None)
    assert llm.calls[1]["tier"] == "pro"
    assert llm.calls[1]["effort"] == "medium"
    traj_text = (tmp_path / "zl" / "trajectory.json").read_text(encoding="utf-8")
    assert "Too many consecutive zooms" in traj_text


class _Round2Desktop:
    def __init__(self):
        self.commands = []
        self.color = "white"

    async def exec(self, command, **kwargs):
        self.commands.append(command)
        return ExecResult(stdout="200", stderr="", exit_code=0)

    async def download_file(self, remote, local):
        Image.new("RGB", (1280, 800), self.color).save(local)


@pytest.mark.asyncio
async def test_round2_repeat_guard():
    env = _Round2Desktop()
    gui = UnifiedGuiTool(mode="x11", settle_retry_delay_sec=0)
    await gui.act(env, "screenshot")
    click = dict(action="click", x_norm=310, y_norm=500)
    for _ in range(2):
        result = await gui.act(env, **click)
        assert not result.is_error
        if _ == 0:
            assert "Xác nhận thao tác" in result.output and result.images
        else:
            assert result.metadata["duplicate_image_omitted"] and not result.images
    await gui.act(env, "screenshot")
    count = len(env.commands)
    assert (await gui.act(env, "click", x_norm=315, y_norm=504)).is_error
    assert (await gui.act(env, "batch", actions=[click])).is_error
    assert len(env.commands) == count
    assert not (await gui.act(env, "click", x_norm=800, y_norm=500)).is_error
    env.color = "black"
    await gui.act(env, "screenshot")
    assert not (await gui.act(env, **click)).is_error


@pytest.mark.asyncio
async def test_round2_zoom_limit():
    env = _Round2Desktop()
    gui = UnifiedGuiTool(mode="http")
    for _ in range(3):
        assert not (await gui.act(env, "zoom", crop_box=[10, 10, 250, 180])).is_error
        await gui.act(env, "screenshot")
    count = len(env.commands)
    assert (await gui.act(env, "zoom", crop_box=[10, 10, 250, 180])).metadata["zoom_limit"]
    assert len(env.commands) == count


@pytest.mark.asyncio
async def test_round2_oscillation():
    env = _Round2Desktop()
    gui = UnifiedGuiTool(mode="x11", settle_retry_delay_sec=0)
    await gui.act(env, "screenshot")
    for color, x in [("black", 100), ("white", 900)] * 2:
        env.color = color
        assert not (await gui.act(env, "click", x_norm=x, y_norm=400)).is_error
    env.color = "black"
    await gui.act(env, "click", x_norm=100, y_norm=400)
    assert (await gui.act(env, "click", x_norm=900, y_norm=400)).metadata["repeat_blocked"]


@pytest.mark.asyncio
async def test_round2_failed_capture_cleanup():
    class Failed(_Round2Desktop):
        async def exec(self, command, **kwargs):
            self.commands.append(command)
            return ExecResult(stdout="", stderr="", exit_code=1)

    env = Failed()
    assert (await UnifiedGuiTool(mode="http").act(env, "screenshot")).is_error
    assert env.commands[-1] == "rm -f /tmp/_shot.png"


@pytest.mark.asyncio
async def test_round2_slow_confirmation():
    class Slow(_Round2Desktop):
        captures = 0

        async def download_file(self, remote, local):
            self.captures += 1
            if self.captures == 3:
                self.color = "black"
            await super().download_file(remote, local)

    env = Slow()
    gui = UnifiedGuiTool(mode="x11", settle_retry_delay_sec=0.001)
    await gui.act(env, "screenshot")
    res = await gui.act(env, "click", x_norm=500, y_norm=500)
    assert res.images and res.metadata["settle_retried"]
    assert res.metadata["screen_changed"] and not gui._misses


@pytest.mark.asyncio
async def test_round2_small_notice():
    class Notice(_Round2Desktop):
        captures = 0

        async def download_file(self, remote, local):
            self.captures += 1
            image = Image.new("RGB", (1280, 800), "white")
            if self.captures == 3:
                image.paste("green", (50, 50, 58, 56))
            image.save(local)

    gui = UnifiedGuiTool(mode="x11", settle_retry_delay_sec=0)
    env = Notice()
    await gui.act(env, "screenshot")
    for _ in range(2):
        assert (await gui.act(env, "click", x_norm=100, y_norm=200)).images


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["x11", "http"])
async def test_batch_stops_on_missing_frame(mode):
    class Missing(_Round2Desktop):
        async def download_file(self, remote, local):
            raise OSError("missing frame")

    env = Missing()
    tool = UnifiedGuiTool(mode=mode)
    result = await tool.act(env, "batch", actions=[
        {"action": "click", "x_norm": 200, "y_norm": 300},
        {"action": "key", "key": "Return"},
    ])
    assert result.is_error and not result.images
    assert result.metadata["stopped_reason"] == "capture_failed"
    assert result.metadata["executed_steps"] == result.metadata["skipped_steps"] == 1
    assert not any("Return" in command for command in env.commands)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["x11", "http"])
async def test_navigation_notes_stay_out_of_desktop(mode):
    env = _Round2Desktop()
    tool = UnifiedGuiTool(mode=mode)
    for action in ("click", "scroll"):
        result = await tool.act(env, action, x_norm=410, y_norm=500, text="NOTE_ONLY")
        assert not result.is_error
        assert "NOTE_ONLY" not in str(result.metadata)
        assert "Đã lưu đáp án" not in result.output
    assert not any("NOTE_ONLY" in command for command in env.commands)


@pytest.mark.asyncio
async def test_no_more_zoom_advice_after_budget():
    env = _Round2Desktop()
    tool = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0)
    await tool.act(env, "screenshot")
    for left in (2, 1, 0):
        result = await tool.act(env, "zoom", crop_box=[20, 40, 310, 170])
        assert f"Zoom remaining: {left}" in result.output
    for x in (300, 600):
        result = await tool.act(env, "click", x_norm=x, y_norm=200)
    assert "No zoom left" in result.output
    assert "suggested_zoom_crop_box" not in result.metadata


@pytest.mark.parametrize("action", ["type_text", "clear_and_type"])
def test_x11_short_numeric_entry_avoids_clipboard(action):
    for value in ("0027", "9,05", "9.05"):
        cmd = build_x11_command(action, text=value)
        assert "xclip" not in cmd and "xdotool type" in cmd
        assert f"-- {value}" in cmd
    for value in ("Mã 01", "2026/01", "1 234", "1'2", "0" * 25):
        assert "xclip" in build_x11_command(action, text=value)


@pytest.mark.asyncio
async def test_http_click_key_cycle_redirects_then_resets():
    env = _Round2Desktop()
    gui = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0)
    await gui.act(env, "screenshot")
    for _ in range(2):
        env.color = "black"
        await gui.act(env, "click", x_norm=400, y_norm=300)
        env.color = "white"
        result = await gui.act(env, "key", key="Escape")
    assert "Dừng chuỗi" in result.output
    assert "Xác nhận thao tác" not in result.output
    env.color = "green"
    result = await gui.act(env, "click", x_norm=720, y_norm=800)
    assert "Dừng chuỗi" not in result.output
    assert "điều khoản" in result.output and result.images


@pytest.mark.asyncio
async def test_http_return_guard_allows_escape_and_changed_screen():
    env = _Round2Desktop()
    gui = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0)
    await gui.act(env, "screenshot")
    assert not (await gui.act(env, "key", key="Enter")).is_error
    assert not (await gui.act(env, "batch", actions=[dict(action="key", key="Return")])).is_error
    n = len(env.commands)
    assert (await gui.act(env, "key", key="enter")).metadata["repeat_blocked"]
    assert (await gui.act(env, "batch", actions=[dict(action="key", key="Return")])).is_error
    assert len(env.commands) == n
    env.color = "black"
    assert not (await gui.act(env, "key", key="Escape")).is_error
    assert not (await gui.act(env, "key", key="Return")).is_error


@pytest.mark.asyncio
async def test_http_budget_reminder_does_not_claim_completion():
    gui = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0)
    gui._gui_turns = 21
    res = await gui.act(_Round2Desktop(), "click", x_norm=125, y_norm=340)
    assert "đầu ra" in res.output and "khi đủ" in res.output
    assert res.images and "Đã lưu đáp án" not in res.output


@pytest.mark.asyncio
async def test_round2_dead_region_lock_survives_scroll_and_clears_on_page_change():
    from PIL import ImageDraw

    class _ScrollEnv(_Round2Desktop):
        frame = "a"

        async def download_file(self, remote, local):
            im = Image.new("RGB", (1280, 800), "white" if self.frame != "c" else "black")
            if self.frame == "b":
                # Small scroll jitter (~1% diff) between unchanged clicks
                ImageDraw.Draw(im).rectangle((0, 0, 1280, 12), fill="gray")
            im.save(local)

    env = _ScrollEnv()
    gui = UnifiedGuiTool(mode="x11", settle_retry_delay_sec=0)
    await gui.act(env, "screenshot")

    # Click #1 unchanged on frame "a"
    r1 = await gui.act(env, "click", x_norm=290, y_norm=717)
    assert not r1.is_error and r1.metadata["screen_changed"] is False

    # Small scroll shifts screen slightly to frame "b"
    env.frame = "b"
    rs = await gui.act(env, "scroll", direction="down", amount=3)
    assert not rs.is_error

    # Click #2 unchanged on frame "b" near (290, 717)
    r2 = await gui.act(env, "click", x_norm=292, y_norm=716)
    assert not r2.is_error and r2.metadata["screen_changed"] is False

    # Click #3 near (295, 715) must be hard-blocked despite prior scroll jitter
    cmd_count = len(env.commands)
    r3 = await gui.act(env, "click", x_norm=295, y_norm=715)
    assert r3.is_error and r3.metadata["repeat_blocked"] is True
    assert "Ctrl+w" in r3.output
    assert len(env.commands) == cmd_count

    # Major novel screen change (diff >= 5%) clears dead-region lock
    env.frame = "c"
    await gui.act(env, "screenshot")
    r4 = await gui.act(env, "click", x_norm=290, y_norm=717)
    assert not r4.is_error


@pytest.mark.asyncio
async def test_round2_post_escalation_oscillation_locks_repeated_region():
    from PIL import ImageDraw

    def _paint(path, rect, color):
        im = Image.new("RGB", (1280, 800), (245, 245, 245))
        ImageDraw.Draw(im).rectangle(rect, fill=color)
        im.save(path)

    class _OscEnv(_Round2Desktop):
        def __init__(self):
            super().__init__()
            self.stage = "a"

        async def download_file(self, remote, local):
            if self.stage == "a":
                _paint(local, (40, 40, 320, 260), (20, 80, 200))
            elif self.stage == "b":
                _paint(local, (420, 140, 920, 520), (200, 60, 40))
            else:
                _paint(local, (80, 420, 1180, 760), (30, 170, 90))

    env = _OscEnv()
    gui = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0)
    await gui.act(env, "screenshot")  # a
    env.stage = "b"
    await gui.act(env, "click", x_norm=850, y_norm=700)  # b (novel)
    env.stage = "a"
    r1 = await gui.act(env, "click", x_norm=150, y_norm=700)  # a (revisit 1)
    assert r1.metadata["oscillation_count"] == 1
    env.stage = "b"
    r2 = await gui.act(env, "click", x_norm=850, y_norm=700)  # b (revisit 2)
    assert r2.metadata["oscillation_count"] == 2
    env.stage = "a"
    r3 = await gui.act(env, "click", x_norm=150, y_norm=700)  # a (revisit 3 -> escalated)
    assert r3.metadata["oscillation_count"] == 3
    assert r3.metadata["oscillation_loop_escalated"] is True

    # 4th click on repeating cluster must be hard-blocked
    cmd_count = len(env.commands)
    r4 = await gui.act(env, "click", x_norm=850, y_norm=700)
    assert r4.is_error and r4.metadata["repeat_blocked"] is True
    assert len(env.commands) == cmd_count

    # Clicking a different control to reach a novel screen succeeds and resets
    env.stage = "c"
    r5 = await gui.act(env, "click", x_norm=500, y_norm=300)
    assert not r5.is_error and r5.metadata["oscillation_count"] == 0


@pytest.mark.asyncio
async def test_vision_pdf_render_cleans_up_tmp_on_cancellation_and_offline_msg():
    import asyncio

    cleaned: list[str] = []

    class _CancelEnv:
        async def exec(self, command: str, timeout_sec: int = 30) -> ExecResult:
            if command.startswith("rm -f "):
                cleaned.append(command)
                return ExecResult(stdout="", stderr="", exit_code=0)
            raise asyncio.CancelledError()

        async def download_file(self, remote_path: str, local_path: str) -> None:
            raise OSError("unexpected download")

    with pytest.raises(asyncio.CancelledError):
        await VisionTool().inspect_image(_CancelEnv(), "/app/files/doc.pdf", page=2)
    assert len(cleaned) == 1
    assert cleaned[0].startswith("rm -f /tmp/_vnpt_pdf_p2_") and cleaned[0].endswith(".png")

    class _NoPdftoppmEnv:
        async def exec(self, command: str, timeout_sec: int = 30) -> ExecResult:
            return ExecResult(stdout="", stderr="pdftoppm: command not found", exit_code=127)

        async def download_file(self, remote_path: str, local_path: str) -> None:
            raise OSError("missing pdf")

    res = await VisionTool().inspect_image(_NoPdftoppmEnv(), "/app/files/doc.pdf", page=1)
    assert res.is_error
    assert res.metadata["error_type"] == "missing_pdftoppm"
    assert "install poppler-utils" not in res.output
    assert "offline" in res.output.lower()


def test_gui_tool_and_skill_have_no_task_specific_hardcoding():
    from track2_harness.tools.skills import SkillStore

    skill_text = SkillStore().load_skill("gui_navigation").output
    assert "loại phép" not in skill_text.lower()
    assert "ctrl+w" in skill_text.lower()
    assert len(skill_text) < 2600

    gui = UnifiedGuiTool(mode="http")
    for turns in (0, 22):
        gui._gui_turns = turns
        gui._oscillation_count = 0
        assert "loại phép" not in gui._next_step_hint().lower()
    gui._gui_turns = 5
    gui._oscillation_count = 2
    hint = gui._next_step_hint()
    assert "ctrl+w" in hint.lower()
    assert "loại phép" not in hint.lower()


@pytest.mark.asyncio
async def test_http_repeated_ctrl_t_blocked_until_ctrl_w():
    env = _Round2Desktop()
    gui = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0)
    await gui.act(env, "screenshot")

    r1 = await gui.act(env, "key", key="ctrl+t")
    assert not r1.is_error
    assert gui._http_new_tab_count == 1

    cmd_count = len(env.commands)
    r2 = await gui.act(env, "key", key="ctrl+t")
    assert r2.is_error
    assert r2.metadata["repeat_blocked"] is True
    assert r2.metadata["new_tab_blocked"] is True
    assert "ctrl+w" in r2.output
    assert len(env.commands) == cmd_count

    rb = await gui.act(env, "batch", actions=[{"action": "key", "key": "ctrl+t"}])
    assert rb.is_error
    assert rb.metadata["stopped_reason"] == "repeat_blocked"
    assert len(env.commands) == cmd_count

    rw = await gui.act(env, "key", key="ctrl+w")
    assert not rw.is_error
    assert gui._http_new_tab_count == 0

    r3 = await gui.act(env, "key", key="ctrl+t")
    assert not r3.is_error
    assert gui._http_new_tab_count == 1


@pytest.mark.asyncio
async def test_http_ctrl_s_save_shortcut_blocked_and_scroll_emits_hint():
    env = _Round2Desktop()
    gui = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0)
    await gui.act(env, "screenshot")

    cmd_count = len(env.commands)
    rs = await gui.act(env, "key", key="ctrl+s")
    assert rs.is_error
    assert rs.metadata["repeat_blocked"] is True
    assert rs.metadata["save_shortcut_blocked"] is True
    assert len(env.commands) == cmd_count

    rb = await gui.act(env, "batch", actions=[{"action": "key", "key": "ctrl+s"}])
    assert rb.is_error
    assert rb.metadata["stopped_reason"] == "repeat_blocked"
    assert len(env.commands) == cmd_count

    r_scroll = await gui.act(env, "scroll", direction="down", amount=3)
    assert not r_scroll.is_error
    assert "điều khoản" in r_scroll.output
    assert "python3" in r_scroll.output
    assert "Đã lưu đáp án" not in r_scroll.output

    x11_env = _Round2Desktop()
    x11_gui = UnifiedGuiTool(mode="x11", settle_retry_delay_sec=0)
    await x11_gui.act(x11_env, "screenshot")
    rx = await x11_gui.act(x11_env, "key", key="ctrl+s")
    assert not rx.is_error


@pytest.mark.asyncio
async def test_round2_dead_region_lock_clears_on_large_scroll_and_revisited_tab():
    from PIL import ImageDraw

    def _paint(path, rect, color):
        im = Image.new("RGB", (1280, 800), (245, 245, 245))
        ImageDraw.Draw(im).rectangle(rect, fill=color)
        im.save(path)

    class _TabEnv(_Round2Desktop):
        def __init__(self):
            super().__init__()
            self.stage = "tab1"

        async def download_file(self, remote, local):
            if self.stage == "tab1":
                _paint(local, (40, 40, 460, 420), (20, 80, 200))
            elif self.stage == "tab2":
                _paint(local, (520, 120, 1200, 740), (200, 60, 40))
            elif self.stage == "tab2_small_scroll":
                im = Image.new("RGB", (1280, 800), (245, 245, 245))
                d = ImageDraw.Draw(im)
                d.rectangle((520, 120, 1200, 740), fill=(200, 60, 40))
                d.rectangle((0, 0, 1280, 12), fill=(120, 120, 120))
                im.save(local)
            else:
                _paint(local, (60, 360, 1220, 780), (30, 160, 90))

    # Case 1: Revisited screen (ctrl+w returning to Tab 1 with diff >= 5%) clears dead-region lock
    env = _TabEnv()
    gui = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0)
    await gui.act(env, "screenshot")  # tab1 enters history
    env.stage = "tab2"
    await gui.act(env, "click", x_norm=300, y_norm=300)  # open tab2
    assert not (await gui.act(env, "click", x_norm=700, y_norm=500)).is_error
    assert not (await gui.act(env, "click", x_norm=702, y_norm=501)).is_error
    assert (await gui.act(env, "click", x_norm=701, y_norm=500)).metadata["repeat_blocked"] is True

    # ctrl+w returns to previously visited tab1 (diff >> 5%) -> lock must clear
    env.stage = "tab1"
    rw = await gui.act(env, "key", key="ctrl+w")
    assert not rw.is_error and rw.metadata["loop_detected"] is True
    assert not (await gui.act(env, "click", x_norm=701, y_norm=500)).is_error

    # Case 2: Large scroll (diff >= 10%) clears lock, while small scroll jitter keeps it
    env2 = _TabEnv()
    env2.stage = "tab2"
    gui2 = UnifiedGuiTool(mode="http", settle_retry_delay_sec=0)
    await gui2.act(env2, "screenshot")
    await gui2.act(env2, "click", x_norm=700, y_norm=500)
    env2.stage = "tab2_small_scroll"
    await gui2.act(env2, "scroll", direction="down", amount=2)
    await gui2.act(env2, "click", x_norm=702, y_norm=501)
    assert (await gui2.act(env2, "click", x_norm=701, y_norm=500)).metadata["repeat_blocked"] is True

    env2.stage = "tab2_large_scroll"
    rs = await gui2.act(env2, "scroll", direction="down", amount=6)
    assert not rs.is_error and rs.metadata["screen_diff_pct"] >= 10.0
    assert not (await gui2.act(env2, "click", x_norm=701, y_norm=500)).is_error


def test_select_turn_tier_routes_key_and_large_scroll_to_pro():
    from track2_harness.agent import select_turn_tier

    assert select_turn_tier(
        step=4,
        consecutive_errors=0,
        repeated_call_streak=0,
        last_finish_rejected=False,
        gui_stuck_or_loop=False,
        last_turn_had_gui_screenshot=True,
        last_gui_action="key",
    ) == ("pro", None)
    assert select_turn_tier(
        step=4,
        consecutive_errors=0,
        repeated_call_streak=0,
        last_finish_rejected=False,
        gui_stuck_or_loop=False,
        last_turn_had_gui_screenshot=True,
        last_gui_action="scroll",
        last_gui_screen_diff_pct=15.0,
    ) == ("pro", None)
    assert select_turn_tier(
        step=4,
        consecutive_errors=0,
        repeated_call_streak=0,
        last_finish_rejected=False,
        gui_stuck_or_loop=False,
        last_turn_had_gui_screenshot=True,
        last_gui_action="scroll",
        last_gui_screen_diff_pct=14.9,
    ) == ("swift", None)
    for act in ("type_text", "wait"):
        assert select_turn_tier(
            step=4,
            consecutive_errors=0,
            repeated_call_streak=0,
            last_finish_rejected=False,
            gui_stuck_or_loop=False,
            last_turn_had_gui_screenshot=True,
            last_gui_action=act,
        ) == ("swift", None)
