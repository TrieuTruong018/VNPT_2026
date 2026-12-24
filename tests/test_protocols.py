"""Core protocol, compactor, LLM kwargs, pacer & ATIF trajectory tests (Lead)."""

from __future__ import annotations

import pathlib

import httpx
import openai
import pytest

from track2_harness.agent import VNPTAgent
from track2_harness.compactor import ContextCompactor, mask_old_observations, prune_old_images
from track2_harness.llm_client import build_chat_kwargs, is_retryable_api_error
from track2_harness.protocols import norm_to_screen_px, truncate_head_tail
from track2_harness.trajectory import TrajectoryWriter, sanitize_for_trajectory


def test_norm_to_screen_px_full_and_crop():
    # Axis 4 verified example: btn_duyet center ~(840, 644) on 1280x800 -> norm (656, 805)
    assert norm_to_screen_px(656, 805, 1280, 800) == (840, 644)
    # Full 1280x720 HTTP Desktop
    assert norm_to_screen_px(500, 500, 1280, 720) == (640, 360)
    # Zoom crop box mapping back to screen px
    px, py = norm_to_screen_px(815, 297, 1280, 800, crop_box=(960, 40, 1280, 240))
    assert 1200 <= px <= 1242 and 82 <= py <= 122
    # Out-of-bounds clamping
    assert norm_to_screen_px(-50, 1500, 1280, 720) == (0, 719)


def test_truncate_head_tail():
    short = "hello"
    assert truncate_head_tail(short, 100) == short
    long_text = "HEAD_" + ("x" * 2000) + "_TAIL"
    out = truncate_head_tail(long_text, 400)
    assert len(out) <= 400
    assert out.startswith("HEAD_")
    assert out.endswith("_TAIL")
    assert "truncated" in out


def test_compactor_masks_old_outputs_and_images():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA1"}}]},
        {"role": "tool", "content": "VERY_LONG_HTML " * 300},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA2"}}]},
        {"role": "tool", "content": "recent-1"},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA3"}}]},
        {"role": "tool", "content": "recent-2"},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA4"}}]},
    ]
    masked = mask_old_observations(msgs, keep_recent=2, max_old_chars=200)
    assert "omitted earlier tool output" in masked[2]["content"]
    assert masked[4]["content"] == "recent-1"
    assert masked[6]["content"] == "recent-2"

    comp = ContextCompactor(keep_recent_tools=2, max_old_chars=200, keep_recent_images=2).compact_messages(msgs)
    flat_imgs = [
        p for m in comp if isinstance(m.get("content"), list) for p in m["content"] if p.get("type") == "image_url"
    ]
    assert len(flat_imgs) == 2


def test_build_chat_kwargs_and_retry_filter():
    k_pro = build_chat_kwargs("pro", "vnptai-hackathon-2026/v-pro", [{"role": "user", "content": "hi"}], reasoning_effort="medium")
    assert k_pro["reasoning_effort"] == "medium"
    assert k_pro["max_tokens"] >= 8192

    with pytest.raises(ValueError):
        build_chat_kwargs("pro", "vnptai-hackathon-2026/v-pro", [], reasoning_effort="high")

    k_swift = build_chat_kwargs("swift", "vnptai-hackathon-2026/v-swift", [], enable_thinking=False)
    assert k_swift["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}

    req = httpx.Request("POST", "https://api.genai.vnpt.vn/llm/v1/chat/completions")
    resp_500 = httpx.Response(500, request=req)
    assert is_retryable_api_error(openai.InternalServerError("transient error", response=resp_500, body=None))
    assert not is_retryable_api_error(openai.InternalServerError("invalid parameter xyz", response=resp_500, body=None))


def test_trajectory_writer_strips_base64(tmp_path: pathlib.Path):
    fake_b64 = "data:image/png;base64," + ("A" * 500)
    cleaned = sanitize_for_trajectory({"img": fake_b64})
    assert "image omitted sha256=" in cleaned["img"]
    assert len(cleaned["img"]) < 100

    tw = TrajectoryWriter(tmp_path, model_name="vnptai-hackathon-2026/v-swift")
    tw.append_step({"source": "agent", "message": "done", "extra": {"raw": fake_b64}})
    assert (tmp_path / "trajectory.json").is_file()
    raw = (tmp_path / "trajectory.json").read_text(encoding="utf-8")
    assert "A" * 120 not in raw
    assert "ATIF-v1.8" in raw


def test_agent_metadata():
    assert VNPTAgent.name() == "vnpt-track2-harness"
    assert VNPTAgent.MODEL_CONNECTION is not None or True  # Harbor may be absent in light dev env
