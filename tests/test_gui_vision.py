"""Starter unit tests for UnifiedGuiTool (0..1000 HTTP+X11) and VisionTool (Phạm Duy)."""

from __future__ import annotations

import pathlib

from PIL import Image

from track2_harness.protocols import ExecResult
from track2_harness.tools.gui import (
    UnifiedGuiTool,
    build_http_action_payload,
    build_x11_command,
    default_screen_size,
)
from track2_harness.tools.vision import VisionTool, encode_image_file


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
    assert payload == {"action": "click", "x": 640, "y": 180}


async def test_unified_gui_tool_executes_against_mock(mock_env):
    mock_env.when("gui.local:8000", ExecResult(stdout='{"ok":true}', stderr="", exit_code=0))
    tool = UnifiedGuiTool(mode="http")
    res = await tool.act(mock_env, "click", x_norm=500, y_norm=500)
    assert not res.is_error
    assert mock_env.commands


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
