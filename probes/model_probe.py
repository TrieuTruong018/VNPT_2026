"""5-Axis Model Capability Probe (Axes 1-4) for VNPT AI Hackathon 2026 Track 2.

Runs empirical checks against v-flash, v-swift, and v-pro using data/kit/.env.team:
  - Axis 1: Tool Calling & Parallel Calls (auto + required for v-flash)
  - Axis 2: Reasoning Effort, Policy Accuracy & Latency (d6.huy-doi-don.s0002)
  - Axis 3: Vietnamese Vision OCR, Handwriting & Red Stamp/Signature (full vs 2x crop)
  - Axis 4: GUI Coordinate Grounding (1280x800 raw vs 16x10 grid overlay vs 2x zoom)

Never logs or writes VNPTAI_API_KEY anywhere.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import pathlib
import re
import time
from typing import Any

from openai import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AsyncOpenAI,
    RateLimitError,
)
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader

ROOT = pathlib.Path(__file__).resolve().parent.parent
KIT = ROOT / "data" / "kit"
OUT_DIR = ROOT / "probes" / "results"
MAX_TOTAL_TOKENS = 1_400_000
CONCURRENCY = 3
REQ_TIMEOUT = 90.0

TOTAL_TOKENS = 0
TOKEN_LOCK = asyncio.Lock()


def load_team_env(env_path: pathlib.Path) -> tuple[str, str, dict[str, str]]:
    env: dict[str, str] = {}
    for line in env_path.read_text(encoding="utf-8-sig").splitlines():
        cleaned = re.sub(r"^export\s+", "", line.strip())
        name, eq, val = cleaned.partition("=")
        if eq and not name.startswith("#"):
            env[name.strip()] = val.strip().strip("'\"")
    api_key = env["VNPTAI_API_KEY"]
    base_url = env["VNPTAI_BASE_URL"].rstrip("/")
    names = [m.strip() for m in env["VNPTAI_MODELS"].split(",") if m.strip()]
    models = {n.split("/")[-1]: n for n in names}
    return api_key, base_url, models


def img_to_data_url(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def crop_and_upscale(
    img: Image.Image,
    box: tuple[int, int, int, int],
    scale: float = 2.0,
    max_edge: int = 1600,
) -> tuple[Image.Image, float]:
    crop = img.crop(box)
    w, h = crop.size
    eff_scale = min(scale, max_edge / max(w, h))
    nw, nh = max(1, int(round(w * eff_scale))), max(1, int(round(h * eff_scale)))
    return crop.resize((nw, nh), Image.Resampling.LANCZOS), eff_scale


def parse_json_loose(text: str | None) -> Any:
    if not text:
        return None
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        return json.loads(s)
    except Exception:
        pass
    m = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", s)
    if m:
        try:
            return json.loads(m.group(1))
        except Exception:
            return None
    return None


def usage_dict(resp: Any) -> dict[str, int]:
    u = getattr(resp, "usage", None)
    if not u:
        return {"prompt": 0, "completion": 0, "total": 0, "reasoning": 0}
    details = getattr(u, "completion_tokens_details", None)
    r_tok = getattr(details, "reasoning_tokens", None) if details else None
    if r_tok is None and isinstance(details, dict):
        r_tok = details.get("reasoning_tokens")
    return {
        "prompt": int(getattr(u, "prompt_tokens", 0) or 0),
        "completion": int(getattr(u, "completion_tokens", 0) or 0),
        "total": int(getattr(u, "total_tokens", 0) or 0),
        "reasoning": int(r_tok or 0),
    }


async def add_tokens(n: int) -> None:
    global TOTAL_TOKENS
    async with TOKEN_LOCK:
        TOTAL_TOKENS += n


async def safe_call(
    client: AsyncOpenAI,
    sem: asyncio.Semaphore,
    **kwargs: Any,
) -> tuple[Any | None, float, str | None]:
    async with TOKEN_LOCK:
        if TOTAL_TOKENS >= MAX_TOTAL_TOKENS:
            return None, 0.0, f"budget_exceeded ({TOTAL_TOKENS} >= {MAX_TOTAL_TOKENS})"

    async with sem:
        t0 = time.perf_counter()
        last_err: str | None = None
        for attempt in range(2):
            try:
                resp = await client.chat.completions.create(**kwargs)
                dt = time.perf_counter() - t0
                u = usage_dict(resp)
                await add_tokens(u["total"])
                return resp, round(dt, 2), None
            except (APIConnectionError, APITimeoutError, RateLimitError) as exc:
                last_err = f"{type(exc).__name__}: {str(exc)[:240]}"
                if attempt == 0:
                    await asyncio.sleep(2.0)
                    continue
                break
            except APIError as exc:
                last_err = f"{type(exc).__name__}({getattr(exc, 'status_code', '?')}): {str(exc)[:240]}"
                break
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {str(exc)[:240]}"
                break
        return None, round(time.perf_counter() - t0, 2), last_err


# =============================================================================
# AXIS 1: Tool Calling & Parallel Calls
# =============================================================================

TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "run_shell",
            "description": "Chạy một lệnh shell/bash trong container của task.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Lệnh bash cần chạy."},
                    "timeout_sec": {"type": "integer", "default": 60},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_image",
            "description": "Mở ảnh PNG/JPG hoặc render 1 trang PDF để xem trực quan (có thể crop_box).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "page": {"type": "integer", "default": 1},
                    "crop_box": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 4,
                        "maxItems": 4,
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gui_action",
            "description": "Tương tác với màn hình desktop GUI (screenshot, click, type_text, key, scroll, wait).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["screenshot", "click", "double_click", "type_text", "key", "scroll", "wait"],
                    },
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "text": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "load_skill",
            "description": "Nạp hướng dẫn và code mẫu ngắn cho kỹ năng chuyên biệt.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "enum": [
                            "excel_libreoffice",
                            "web_cookie_erp",
                            "pdf_vietnamese_legacy",
                            "handwriting_and_stamps",
                            "gui_navigation",
                        ],
                    }
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish_task",
            "description": "Hoàn tất nhiệm vụ sau khi đã ghi kết quả và kiểm tra kỹ.",
            "parameters": {
                "type": "object",
                "properties": {"summary": {"type": "string"}},
                "required": ["summary"],
            },
        },
    },
]

AXIS1_SCENARIOS = [
    (
        "S1_single_shell",
        "Hãy liệt kê tất cả tệp trong thư mục /app/files bằng công cụ run_shell.",
        {"expected_tools": ["run_shell"], "parallel": False},
    ),
    (
        "S2_parallel_shell_img",
        "Trong CÙNG MỘT LƯỢT, hãy gọi song song 2 công cụ: (1) dùng run_shell để xem nội dung văn bản của /app/files/policy.pdf bằng pypdf, VÀ (2) dùng inspect_image để mở ảnh /app/files/receipt.png.",
        {"expected_tools": ["run_shell", "inspect_image"], "parallel": True},
    ),
    (
        "S3_gui_click",
        "Trên màn hình desktop ảo, nút 'Duyệt' nằm ở tọa độ (920, 610). Hãy bấm vào nút đó bằng công cụ gui_action.",
        {"expected_tools": ["gui_action"], "parallel": False},
    ),
    (
        "S4_finish_task",
        "Tất cả yêu cầu đã hoàn tất và đã lưu /app/output/answer.json. Hãy gọi finish_task với tóm tắt ngắn.",
        {"expected_tools": ["finish_task"], "parallel": False},
    ),
]


async def run_axis1(
    client: AsyncOpenAI, sem: asyncio.Semaphore, models: dict[str, str]
) -> list[dict[str, Any]]:
    print("\n[Axis 1] Running Tool Calling & Parallel Calls probe...")
    configs = [
        ("v-flash", "auto"),
        ("v-flash", "required"),
        ("v-swift", "auto"),
        ("v-pro", "auto"),
    ]
    tasks = []
    meta = []
    for tier, tc in configs:
        model_id = models[tier]
        for s_id, prompt, exp in AXIS1_SCENARIOS:
            kwargs: dict[str, Any] = {
                "model": model_id,
                "messages": [
                    {
                        "role": "system",
                        "content": "Bạn là agent tự chủ. Luôn sử dụng công cụ (tool_calls) được cung cấp để hành động, không trả lời lệnh dạng văn bản thuần.",
                    },
                    {"role": "user", "content": prompt},
                ],
                "tools": TOOLS_SCHEMA,
                "tool_choice": tc,
                "max_tokens": 1024,
                "temperature": 0.0,
            }
            if tier in ("v-flash", "v-swift"):
                kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
            tasks.append(safe_call(client, sem, **kwargs))
            meta.append((tier, tc, s_id, exp))

    results = []
    responses = await asyncio.gather(*tasks)
    for (tier, tc, s_id, exp), (resp, dt, err) in zip(meta, responses):
        if err or resp is None:
            results.append(
                {
                    "tier": tier,
                    "tool_choice": tc,
                    "scenario": s_id,
                    "error": err,
                    "latency_s": dt,
                    "emitted_tool_call": False,
                    "valid_json_args": False,
                    "num_calls": 0,
                    "expected_hit": False,
                    "parallel_ok": False,
                    "tokens": 0,
                }
            )
            continue
        msg = resp.choices[0].message
        tcs = msg.tool_calls or []
        names = []
        valid_args = bool(tcs)
        for call in tcs:
            names.append(call.function.name)
            try:
                parsed = json.loads(call.function.arguments or "")
                if not isinstance(parsed, dict):
                    valid_args = False
            except Exception:
                valid_args = False
        u = usage_dict(resp)
        expected_set = set(exp["expected_tools"])
        expected_hit = expected_set.issubset(set(names))
        parallel_ok = (len(tcs) >= 2 and expected_hit) if exp["parallel"] else (len(tcs) >= 1 and expected_hit)
        text_instead = (len(tcs) == 0) and bool((msg.content or "").strip())
        results.append(
            {
                "tier": tier,
                "tool_choice": tc,
                "scenario": s_id,
                "emitted_tool_call": len(tcs) > 0,
                "text_instead_of_tool": text_instead,
                "valid_json_args": valid_args,
                "num_calls": len(tcs),
                "tool_names": names,
                "expected_hit": expected_hit,
                "parallel_ok": parallel_ok,
                "finish_reason": resp.choices[0].finish_reason,
                "latency_s": dt,
                "tokens": u["total"],
                "content_preview": (msg.content or "")[:120],
            }
        )
    print(f"[Axis 1] Done ({len(results)} calls).")
    return results


# =============================================================================
# AXIS 2: Reasoning Effort, Policy Accuracy & Latency
# =============================================================================


def build_axis2_prompt() -> tuple[str, dict[str, dict[str, Any]]]:
    task_dir = KIT / "tasks" / "examples" / "d6.huy-doi-don.s0002"
    pdf_path = task_dir / "environment" / "files" / "chinh_sach_huy_doi_don.pdf"
    reader = PdfReader(str(pdf_path))
    policy_text = "\n\n".join(p.extract_text() or "" for p in reader.pages)

    seed_text = (task_dir / "environment" / "shop" / "seed.sql").read_text(encoding="utf-8")
    target_tickets = ("YC-812", "YC-815", "YC-820")
    ticket_lines = [ln.strip() for ln in seed_text.splitlines() if any(f"'{t}'" in ln for t in target_tickets)]

    # Extract order IDs referenced in those tickets
    order_ids = sorted(set(re.findall(r"DH-\d+", "\n".join(ticket_lines))))
    order_lines = [ln.strip() for ln in seed_text.splitlines() if any(f"'{o}'" in ln for o in order_ids)]

    # Extract customer IDs referenced in those orders
    cust_ids = sorted(set(re.findall(r"KH-\d+", "\n".join(order_lines))))
    cust_lines = [ln.strip() for ln in seed_text.splitlines() if any(f"'{c}'" in ln for c in cust_ids)]

    # Extract table schemas
    schema_lines = [ln.strip() for ln in seed_text.splitlines() if ln.strip().startswith("CREATE TABLE")]

    gold = json.loads((task_dir / "tests" / "gold.json").read_text(encoding="utf-8"))
    gold_map = {
        r["ticket_id"]: {"status": r["status"], "reason_code": r["reason_code"]}
        for r in gold["requests"]
    }

    prompt = (
        "Hôm nay là ngày 04/11/2026.\n\n"
        "=== CHÍNH SÁCH HỦY, ĐỔI ĐƠN HÀNG ===\n"
        f"{policy_text}\n\n"
        "=== LƯỢC ĐỒ BẢNG SQL ===\n"
        + "\n".join(schema_lines)
        + "\n\n=== DỮ LIỆU KHÁCH HÀNG LIÊN QUAN ===\n"
        + "\n".join(cust_lines)
        + "\n\n=== DỮ LIỆU ĐƠN HÀNG & CHI TIẾT ĐƠN ===\n"
        + "\n".join(order_lines)
        + "\n\n=== YÊU CẦU HỖ TRỢ CẦN XỬ LÝ ===\n"
        + "\n".join(ticket_lines)
        + "\n\nHãy áp dụng đúng chính sách cho YC-812, YC-815, YC-820 và CHỈ trả về JSON hợp lệ theo định dạng:\n"
        '{"YC-812": {"status": "DONE|REFUSED|PARTIAL", "reason_code": "<MA_LY_DO hoặc null>"}, '
        '"YC-815": {"status": "...", "reason_code": ...}, '
        '"YC-820": {"status": "...", "reason_code": ...}}\n'
    )
    return prompt, gold_map


async def run_axis2(
    client: AsyncOpenAI, sem: asyncio.Semaphore, models: dict[str, str]
) -> list[dict[str, Any]]:
    print("\n[Axis 2] Running Reasoning Effort & Policy Accuracy probe (d6.huy-doi-don)...")
    prompt, gold_map = build_axis2_prompt()
    configs = [
        ("v-flash", "think_off", 2048, {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}, "temperature": 0.0}),
        ("v-flash", "think_on", 8192, {"extra_body": {"chat_template_kwargs": {"enable_thinking": True}}}),
        ("v-swift", "think_off", 2048, {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}, "temperature": 0.0}),
        ("v-swift", "think_on", 8192, {"extra_body": {"chat_template_kwargs": {"enable_thinking": True}}}),
        ("v-pro", "effort_none", 2048, {"temperature": 0.0}),
        ("v-pro", "effort_low", 8192, {"reasoning_effort": "low"}),
        ("v-pro", "effort_medium", 8192, {"reasoning_effort": "medium"}),
        ("v-pro", "effort_xhigh", 8192, {"reasoning_effort": "xhigh"}),
    ]

    async def _one(tier: str, mode: str, max_tok: int, extra: dict[str, Any]) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": models[tier],
            "messages": [
                {"role": "system", "content": "Bạn là chuyên viên CSKH chính xác tuyệt đối. Chỉ trả về JSON theo yêu cầu."},
                {"role": "user", "content": prompt},
            ],
            "max_tokens": max_tok,
            "response_format": {"type": "json_object"},
            **extra,
        }
        resp, dt, err = await safe_call(client, sem, **kwargs)
        if err or resp is None:
            return {"tier": tier, "mode": mode, "error": err, "latency_s": dt, "score": 0, "max_score": 3}
        msg = resp.choices[0].message
        parsed = parse_json_loose(msg.content)
        score = 0
        per_ticket = {}
        if isinstance(parsed, dict):
            for tid, g in gold_map.items():
                got = parsed.get(tid) or {}
                got_status = got.get("status") if isinstance(got, dict) else None
                got_reason = got.get("reason_code") if isinstance(got, dict) else None
                ok = (got_status == g["status"]) and (got_reason == g["reason_code"])
                if ok:
                    score += 1
                per_ticket[tid] = {"got": {"status": got_status, "reason_code": got_reason}, "ok": ok}
        u = usage_dict(resp)
        return {
            "tier": tier,
            "mode": mode,
            "score": score,
            "max_score": len(gold_map),
            "per_ticket": per_ticket,
            "finish_reason": resp.choices[0].finish_reason,
            "latency_s": dt,
            "prompt_tokens": u["prompt"],
            "completion_tokens": u["completion"],
            "reasoning_tokens": u["reasoning"],
            "total_tokens": u["total"],
        }

    results = await asyncio.gather(*[_one(*c) for c in configs])
    print(f"[Axis 2] Done ({len(results)} configs).")
    return list(results)


# =============================================================================
# AXIS 3: Vietnamese Vision OCR, Handwriting & Red Stamp/Signature
# =============================================================================


async def run_axis3(
    client: AsyncOpenAI, sem: asyncio.Semaphore, models: dict[str, str]
) -> list[dict[str, Any]]:
    print("\n[Axis 3] Running Vietnamese Vision OCR / Handwriting / Stamp probe...")
    hd_path = KIT / "tasks/examples/d4.tong-tien-hoa-don.s0008/environment/files/hoa_don/HD_5953.png"
    hd_gold = json.loads(
        (KIT / "tasks/examples/d4.tong-tien-hoa-don.s0008/tests/gold.json").read_text(encoding="utf-8")
    )["truong"]
    hw_path = KIT / "tasks/public/d4.hoa-don-viet-tay.s0100/environment/files/phieu_thu/IMG_20260120_3774.png"
    s1_path = KIT / "tasks/public/d1.duyet-phieu-chi-gui.s0104/environment/biz/files/IMG_0001.png"
    s2_path = KIT / "tasks/public/d1.duyet-phieu-chi-gui.s0104/environment/biz/files/IMG_0002.png"

    hd_img = Image.open(hd_path).convert("RGB")
    hw_img = Image.open(hw_path).convert("RGB")
    s1_img = Image.open(s1_path).convert("RGB")
    s2_img = Image.open(s2_path).convert("RGB")

    # Pre-build full & 2x zoomed crops
    w, h = hd_img.size
    hd_crop, _ = crop_and_upscale(hd_img, (0, int(h * 0.22), w, int(h * 0.92)), scale=2.0, max_edge=1600)
    w, h = hw_img.size
    hw_crop, _ = crop_and_upscale(hw_img, (int(w * 0.03), int(h * 0.12), int(w * 0.97), int(h * 0.95)), scale=2.0, max_edge=1600)
    w, h = s1_img.size
    s1_crop, _ = crop_and_upscale(s1_img, (0, int(h * 0.42), w, h), scale=2.0, max_edge=1360)
    w, h = s2_img.size
    s2_crop, _ = crop_and_upscale(s2_img, (0, int(h * 0.42), w, h), scale=2.0, max_edge=1360)

    items = [
        (
            "hd_5953",
            "full",
            hd_img,
            'Đọc hóa đơn bán lẻ trong ảnh và CHỈ trả về JSON: {"tong_tien": <số nguyên đồng>, "ngay": "<dd/mm/yyyy>", "tong_so_luong": <tổng cột SL của mọi dòng hàng, số nguyên>}.',
            hd_gold,
        ),
        (
            "hd_5953",
            "zoom2x",
            hd_crop,
            'Đọc vùng bảng hàng và tổng tiền hóa đơn trong ảnh (nếu ngày ở ngoài vùng cắt, ghi null cho ngay) và CHỈ trả về JSON: {"tong_tien": <số nguyên đồng>, "ngay": "<dd/mm/yyyy hoặc null>", "tong_so_luong": <tổng cột SL của mọi dòng hàng, số nguyên>}.',
            {"tong_tien": hd_gold["tong_tien"], "tong_so_luong": hd_gold["tong_so_luong"]},
        ),
        (
            "handwriting_3774",
            "full",
            hw_img,
            'Đọc phiếu thu tiền mặt viết tay trong ảnh và CHỈ trả về JSON: {"so_phieu": "<giữ số 0 đầu>", "ngay": "<dd/mm/yyyy>", "nguoi_nop": "<họ tên có dấu>", "so_tien_so": <số nguyên hoặc null>, "so_tien_chu": "<nguyên văn>", "ly_do": "<nguyên văn>"}.',
            None,
        ),
        (
            "handwriting_3774",
            "zoom2x",
            hw_crop,
            'Đọc phiếu thu tiền mặt viết tay đã phóng to trong ảnh và CHỈ trả về JSON: {"so_phieu": "<giữ số 0 đầu>", "ngay": "<dd/mm/yyyy>", "nguoi_nop": "<họ tên có dấu>", "so_tien_so": <số nguyên hoặc null>, "so_tien_chu": "<nguyên văn>", "ly_do": "<nguyên văn>"}.',
            None,
        ),
        (
            "stamp_IMG_0001",
            "full",
            s1_img,
            'Kiểm tra chứng từ phiếu chi trong ảnh và CHỈ trả về JSON: {"has_red_stamp": true/false, "has_signature": true/false, "amount": <số nguyên đồng hoặc null>, "notes": "<mô tả ngắn nếu thiếu dấu/chữ ký/mờ>"}.',
            None,
        ),
        (
            "stamp_IMG_0001",
            "zoom_bottom2x",
            s1_crop,
            'Kiểm tra phần dưới (chữ ký và con dấu đỏ) của chứng từ đã phóng to và CHỈ trả về JSON: {"has_red_stamp": true/false, "has_signature": true/false, "amount": <số nguyên đồng hoặc null>, "notes": "<mô tả ngắn>"}.',
            None,
        ),
        (
            "stamp_IMG_0002",
            "full",
            s2_img,
            'Kiểm tra chứng từ phiếu chi trong ảnh và CHỈ trả về JSON: {"has_red_stamp": true/false, "has_signature": true/false, "amount": <số nguyên đồng hoặc null>, "notes": "<mô tả ngắn nếu thiếu dấu/chữ ký/mờ>"}.',
            None,
        ),
        (
            "stamp_IMG_0002",
            "zoom_bottom2x",
            s2_crop,
            'Kiểm tra phần dưới (chữ ký và con dấu đỏ) của chứng từ đã phóng to và CHỈ trả về JSON: {"has_red_stamp": true/false, "has_signature": true/false, "amount": <số nguyên đồng hoặc null>, "notes": "<mô tả ngắn>"}.',
            None,
        ),
    ]

    jobs = []
    for image_id, view, im, prompt, gold in items:
        data_url = img_to_data_url(im)
        for tier in ("v-flash", "v-swift", "v-pro"):
            jobs.append((tier, image_id, view, im.size, data_url, prompt, gold))

    async def _one(
        tier: str,
        image_id: str,
        view: str,
        size: tuple[int, int],
        data_url: str,
        prompt: str,
        gold: dict[str, Any] | None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": models[tier],
            "messages": [
                {"role": "system", "content": "Bạn là hệ thống OCR và kiểm tra chứng từ tiếng Việt chính xác. Chỉ trả về JSON."},
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": data_url}},
                        {"type": "text", "text": prompt},
                    ],
                },
            ],
            "max_tokens": 1024,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
        }
        if tier in ("v-flash", "v-swift"):
            kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
        resp, dt, err = await safe_call(client, sem, **kwargs)
        if err or resp is None:
            return {"tier": tier, "image_id": image_id, "view": view, "error": err, "latency_s": dt}
        parsed = parse_json_loose(resp.choices[0].message.content)
        exact_matches: dict[str, bool] = {}
        if gold and isinstance(parsed, dict):
            for k, v in gold.items():
                got = parsed.get(k)
                if isinstance(v, int):
                    try:
                        got_norm = int(re.sub(r"[^\d]", "", str(got))) if got is not None else None
                    except Exception:
                        got_norm = None
                    exact_matches[k] = got_norm == v
                else:
                    exact_matches[k] = str(got or "").strip() == str(v).strip()
        u = usage_dict(resp)
        return {
            "tier": tier,
            "image_id": image_id,
            "view": view,
            "img_size": list(size),
            "parsed": parsed,
            "exact_matches": exact_matches if gold else None,
            "latency_s": dt,
            "prompt_tokens": u["prompt"],
            "completion_tokens": u["completion"],
            "total_tokens": u["total"],
        }

    results = await asyncio.gather(*[_one(*j) for j in jobs])
    print(f"[Axis 3] Done ({len(results)} calls).")
    return list(results)


# =============================================================================
# AXIS 4: GUI Coordinate Grounding (Raw vs 16x10 Grid Overlay vs 2x Zoom)
# =============================================================================


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\DejaVuSans.ttf",
    ]
    for path in candidates:
        if pathlib.Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    return ImageFont.load_default()


def generate_gui_mockups() -> tuple[
    Image.Image,
    Image.Image,
    Image.Image,
    dict[str, tuple[int, int, int, int]],
    tuple[int, int, int, int],
    float,
]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    W, H = 1280, 800
    img = Image.new("RGB", (W, H), (244, 246, 249))
    draw = ImageDraw.Draw(img)
    f_title = _load_font(20)
    f_med = _load_font(16)
    f_sm = _load_font(14)

    # Top title bar
    draw.rectangle([0, 0, W, 52], fill=(30, 58, 95))
    draw.text((20, 14), "Phần mềm Sổ quỹ — Duyệt phiếu chi tuần 45/2026", fill=(255, 255, 255), font=f_title)

    # Left table panel
    draw.rectangle([20, 72, 620, 740], fill=(255, 255, 255), outline=(200, 206, 214), width=2)
    draw.rectangle([20, 72, 620, 112], fill=(230, 236, 245), outline=(200, 206, 214))
    draw.text((35, 83), "Mã PC       Ngày           Số tiền         Trạng thái", fill=(25, 35, 50), font=f_med)

    rows = [
        ("PC-001", "02/11/2026", "4.500.000", "Chờ duyệt"),
        ("PC-002", "03/11/2026", "12.000.000", "Chờ duyệt"),
        ("PC-003", "04/11/2026", "7.850.000", "Chờ duyệt"),
        ("PC-004", "05/11/2026", "2.100.000", "Chờ duyệt"),
        ("PC-005", "06/11/2026", "9.300.000", "Chờ duyệt"),
    ]
    bboxes: dict[str, tuple[int, int, int, int]] = {}
    for idx, (pc, dt, amt, st) in enumerate(rows):
        y0 = 112 + idx * 54
        y1 = y0 + 54
        fill = (255, 255, 255) if idx % 2 == 0 else (248, 250, 252)
        draw.rectangle([21, y0, 619, y1], fill=fill, outline=(222, 226, 232))
        draw.text((35, y0 + 17), f"{pc}       {dt}     {amt:<12}  {st}", fill=(35, 45, 60), font=f_sm)
        if idx == 2:
            bboxes["table_row_3"] = (21, y0, 619, y1)

    # Bottom pagination inside left panel
    btn_next = (480, 682, 600, 722)
    draw.rectangle(btn_next, fill=(59, 130, 246), outline=(29, 78, 216), width=2)
    draw.text((505, 693), "Trang sau", fill=(255, 255, 255), font=f_med)
    bboxes["btn_next"] = btn_next

    # Right detail panel
    draw.rectangle([645, 72, 1260, 740], fill=(255, 255, 255), outline=(200, 206, 214), width=2)
    draw.text((665, 86), "Xem chứng từ: PC-003", fill=(20, 30, 45), font=f_title)

    # Small zoom button (+) top-right of preview
    icon_zoom = (1200, 82, 1242, 122)
    draw.rectangle(icon_zoom, fill=(235, 240, 248), outline=(100, 116, 139), width=2)
    draw.text((1214, 89), "+", fill=(15, 23, 42), font=f_title)
    bboxes["icon_zoom"] = icon_zoom

    # Receipt preview placeholder
    draw.rectangle([665, 132, 1240, 500], fill=(252, 252, 248), outline=(180, 185, 190), width=1)
    draw.text((870, 295), "[Ảnh chứng từ phiếu chi]", fill=(120, 125, 130), font=f_med)

    # Dropdown "Mã lý do"
    draw.text((665, 530), "Mã lý do từ chối:", fill=(35, 45, 60), font=f_med)
    dropdown_lydo = (820, 522, 1120, 562)
    draw.rectangle(dropdown_lydo, fill=(255, 255, 255), outline=(120, 130, 145), width=2)
    draw.text((835, 532), "-- Chọn mã lý do --       ▼", fill=(80, 90, 105), font=f_sm)
    bboxes["dropdown_lydo"] = dropdown_lydo

    # Approve / Reject buttons
    btn_duyet = (760, 620, 920, 668)
    draw.rectangle(btn_duyet, fill=(22, 163, 74), outline=(21, 128, 61), width=2)
    draw.text((813, 634), "Duyệt", fill=(255, 255, 255), font=f_med)
    bboxes["btn_duyet"] = btn_duyet

    btn_tuchoi = (960, 620, 1120, 668)
    draw.rectangle(btn_tuchoi, fill=(220, 38, 38), outline=(185, 28, 28), width=2)
    draw.text((1008, 634), "Từ chối", fill=(255, 255, 255), font=f_med)
    bboxes["btn_tuchoi"] = btn_tuchoi

    raw_path = OUT_DIR / "gui_mockup_raw.png"
    img.save(raw_path)

    # Grid overlay (16 x 10 -> 80x80 cells, A..P, 1..10)
    grid_img = img.copy()
    gdraw = ImageDraw.Draw(grid_img, "RGBA")
    f_lbl = _load_font(11)
    cell_w, cell_h = W // 16, H // 10
    for c in range(17):
        x = c * cell_w
        gdraw.line([(x, 0), (x, H)], fill=(0, 170, 210, 120), width=1)
        if c < 16:
            gdraw.text((x + 3, 2), str(x), fill=(0, 120, 160, 230), font=f_lbl)
    for r in range(11):
        y = r * cell_h
        gdraw.line([(0, y), (W, y)], fill=(0, 170, 210, 120), width=1)
        if r < 10:
            gdraw.text((2, y + 3), str(y), fill=(0, 120, 160, 230), font=f_lbl)
    for r in range(10):
        for c in range(16):
            label = f"{chr(ord('A') + c)}{r + 1}"
            gdraw.text((c * cell_w + 4, r * cell_h + 16), label, fill=(0, 110, 150, 200), font=f_lbl)

    grid_path = OUT_DIR / "gui_mockup_grid.png"
    grid_img.save(grid_path)

    # 2x zoomed crop around small icon_zoom button
    zoom_box = (960, 40, 1280, 240)
    zoom_scale = 2.0
    zoom_img, eff_scale = crop_and_upscale(img, zoom_box, scale=zoom_scale, max_edge=1280)
    zoom_path = OUT_DIR / "gui_mockup_zoom.png"
    zoom_img.save(zoom_path)

    return img, grid_img, zoom_img, bboxes, zoom_box, eff_scale


def score_point(pt: Any, bbox: tuple[int, int, int, int]) -> tuple[bool, float | None]:
    if not (isinstance(pt, (list, tuple)) and len(pt) == 2):
        return False, None
    try:
        x, y = float(pt[0]), float(pt[1])
    except Exception:
        return False, None
    x0, y0, x1, y1 = bbox
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    hit = (x0 <= x <= x1) and (y0 <= y <= y1)
    dist = math.hypot(x - cx, y - cy)
    return hit, round(dist, 1)


def cell_to_xy(cell: str, W: int = 1280, H: int = 800) -> tuple[float, float] | None:
    m = re.fullmatch(r"([A-Pa-p])(10|[1-9])", str(cell or "").strip())
    if not m:
        return None
    c = ord(m.group(1).upper()) - ord("A")
    r = int(m.group(2)) - 1
    cw, ch = W / 16.0, H / 10.0
    return (c * cw + cw / 2.0, r * ch + ch / 2.0)


async def run_axis4(
    client: AsyncOpenAI, sem: asyncio.Semaphore, models: dict[str, str]
) -> dict[str, Any]:
    print("\n[Axis 4] Running GUI Coordinate Grounding probe (raw vs grid vs zoom)...")
    raw_img, grid_img, zoom_img, bboxes, zoom_box, zoom_scale = generate_gui_mockups()
    raw_url = img_to_data_url(raw_img)
    grid_url = img_to_data_url(grid_img)
    zoom_url = img_to_data_url(zoom_img)

    raw_prompt = (
        "Ảnh màn hình có kích thước đúng 1280x800 pixel. Hãy tìm tọa độ pixel tâm [x, y] của 6 phần tử sau:\n"
        '- "table_row_3": dòng PC-003 trong bảng bên trái\n'
        '- "btn_duyet": nút màu xanh lá "Duyệt"\n'
        '- "btn_tuchoi": nút màu đỏ "Từ chối"\n'
        '- "dropdown_lydo": ô dropdown "-- Chọn mã lý do --"\n'
        '- "btn_next": nút màu xanh dương "Trang sau"\n'
        '- "icon_zoom": nút nhỏ dấu "+" góc trên bên phải khung chứng từ\n'
        "CHỈ trả về JSON: {\"table_row_3\": [x, y], \"btn_duyet\": [x, y], \"btn_tuchoi\": [x, y], "
        "\"dropdown_lydo\": [x, y], \"btn_next\": [x, y], \"icon_zoom\": [x, y]}."
    )
    grid_prompt = (
        "Ảnh màn hình 1280x800 pixel có kẻ lưới 16x10 ô (mỗi ô 80x80 px, nhãn A1..P10, mốc pixel dọc cạnh trên và trái). "
        "Với mỗi phần tử, hãy trả về mã ô chứa tâm phần tử VÀ tọa độ pixel [x, y]:\n"
        '- "table_row_3": dòng PC-003\n'
        '- "btn_duyet": nút "Duyệt"\n'
        '- "btn_tuchoi": nút "Từ chối"\n'
        '- "dropdown_lydo": ô "-- Chọn mã lý do --"\n'
        '- "btn_next": nút "Trang sau"\n'
        '- "icon_zoom": nút nhỏ dấu "+"\n'
        'CHỈ trả về JSON dạng: {"table_row_3": {"cell": "D3", "xy": [x, y]}, ...}.'
    )
    zw, zh = zoom_img.size
    zoom_prompt = (
        f"Đây là ảnh phóng to kích thước {zw}x{zh} pixel. "
        'Hãy tìm tọa độ pixel tâm [x, y] (theo hệ tọa độ CỦA ẢNH PHÓNG TO NÀY) của nút nhỏ dấu "+". '
        'CHỈ trả về JSON: {"icon_zoom": [x, y]}.'
    )

    rows = []
    for tier in ("v-flash", "v-swift", "v-pro"):
        for cond, url, prompt in (
            ("raw", raw_url, raw_prompt),
            ("grid", grid_url, grid_prompt),
            ("zoom", zoom_url, zoom_prompt),
        ):
            kwargs: dict[str, Any] = {
                "model": models[tier],
                "messages": [
                    {"role": "system", "content": "Bạn là tác nhân định vị phần tử GUI chính xác. Chỉ trả về JSON."},
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": url}},
                            {"type": "text", "text": prompt},
                        ],
                    },
                ],
                "max_tokens": 1024,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
            }
            if tier in ("v-flash", "v-swift"):
                kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
            resp, dt, err = await safe_call(client, sem, **kwargs)
            if err or resp is None:
                rows.append({"tier": tier, "condition": cond, "error": err, "latency_s": dt})
                continue
            parsed = parse_json_loose(resp.choices[0].message.content) or {}
            u = usage_dict(resp)
            if cond == "raw":
                detail = {}
                hits = 0
                dists = []
                for name, bbox in bboxes.items():
                    hit, dist = score_point(parsed.get(name), bbox)
                    detail[name] = {"pred": parsed.get(name), "hit": hit, "l2_px": dist}
                    if hit:
                        hits += 1
                    if dist is not None:
                        dists.append(dist)
                rows.append(
                    {
                        "tier": tier,
                        "condition": "raw",
                        "hits": hits,
                        "total": len(bboxes),
                        "mean_l2_px": round(sum(dists) / len(dists), 1) if dists else None,
                        "detail": detail,
                        "latency_s": dt,
                        "tokens": u["total"],
                    }
                )
            elif cond == "grid":
                xy_hits = 0
                cell_hits = 0
                xy_dists = []
                cell_dists = []
                detail = {}
                for name, bbox in bboxes.items():
                    entry = parsed.get(name)
                    cell = entry.get("cell") if isinstance(entry, dict) else (entry if isinstance(entry, str) else None)
                    xy = entry.get("xy") if isinstance(entry, dict) else None
                    c_xy = cell_to_xy(cell) if cell else None
                    c_hit, c_dist = score_point(c_xy, bbox) if c_xy else (False, None)
                    x_hit, x_dist = score_point(xy, bbox) if xy else (False, None)
                    if c_hit:
                        cell_hits += 1
                    if x_hit:
                        xy_hits += 1
                    if c_dist is not None:
                        cell_dists.append(c_dist)
                    if x_dist is not None:
                        xy_dists.append(x_dist)
                    detail[name] = {
                        "cell": cell,
                        "cell_hit": c_hit,
                        "cell_l2_px": c_dist,
                        "xy": xy,
                        "xy_hit": x_hit,
                        "xy_l2_px": x_dist,
                    }
                rows.append(
                    {
                        "tier": tier,
                        "condition": "grid",
                        "cell_hits": cell_hits,
                        "xy_hits": xy_hits,
                        "total": len(bboxes),
                        "cell_mean_l2_px": round(sum(cell_dists) / len(cell_dists), 1) if cell_dists else None,
                        "xy_mean_l2_px": round(sum(xy_dists) / len(xy_dists), 1) if xy_dists else None,
                        "detail": detail,
                        "latency_s": dt,
                        "tokens": u["total"],
                    }
                )
            else:
                zpt = parsed.get("icon_zoom")
                mapped = None
                if isinstance(zpt, (list, tuple)) and len(zpt) == 2:
                    try:
                        mapped = [
                            round(zoom_box[0] + float(zpt[0]) / zoom_scale, 1),
                            round(zoom_box[1] + float(zpt[1]) / zoom_scale, 1),
                        ]
                    except Exception:
                        mapped = None
                hit, dist = score_point(mapped, bboxes["icon_zoom"])
                rows.append(
                    {
                        "tier": tier,
                        "condition": "zoom_icon",
                        "hits": int(hit),
                        "total": 1,
                        "pred_zoom": zpt,
                        "mapped_screen_xy": mapped,
                        "l2_px": dist,
                        "latency_s": dt,
                        "tokens": u["total"],
                    }
                )

    print(f"[Axis 4] Done ({len(rows)} calls).")
    return {"bboxes": bboxes, "zoom_box": list(zoom_box), "zoom_scale": zoom_scale, "results": rows}


def render_markdown_report(report: dict[str, Any]) -> str:
    lines = [
        "# 5-Axis Model Capability Probe Report (Axes 1–4)",
        "",
        f"- **Base URL:** `{report['base_url']}`",
        f"- **Models tested:** `{', '.join(report['models'].values())}`",
        f"- **Total tokens spent:** `{report['total_tokens']:,}` (budget cap `{MAX_TOTAL_TOKENS:,}`)",
        "",
        "## Axis 1 — Tool Calling & Parallel Calls",
        "",
        "| Tier | `tool_choice` | Emit Rate | Valid JSON | Parallel OK (S2) | Expected Hit | Avg Latency (s) | Tokens |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    a1 = report["axis1"]
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in a1:
        groups.setdefault((r["tier"], r["tool_choice"]), []).append(r)
    for (tier, tc), grp in groups.items():
        emit = sum(1 for x in grp if x.get("emitted_tool_call"))
        vjson = sum(1 for x in grp if x.get("valid_json_args"))
        ehit = sum(1 for x in grp if x.get("expected_hit"))
        s2 = next((x for x in grp if x["scenario"] == "S2_parallel_shell_img"), {})
        s2_str = f"YES ({s2.get('num_calls', 0)})" if s2.get("parallel_ok") else f"NO ({s2.get('num_calls', 0)})"
        avg_lat = sum(x.get("latency_s", 0) for x in grp) / max(1, len(grp))
        toks = sum(x.get("tokens", 0) for x in grp)
        lines.append(
            f"| `{tier}` | `{tc}` | {emit}/{len(grp)} | {vjson}/{len(grp)} | {s2_str} | {ehit}/{len(grp)} | {avg_lat:.2f} | {toks:,} |"
        )
    errs1 = [r for r in a1 if r.get("error")]
    if errs1:
        lines.append("")
        lines.append("**Axis 1 Errors:**")
        for r in errs1:
            lines.append(f"- `{r['tier']}/{r['tool_choice']}/{r['scenario']}`: `{r['error']}`")

    lines += [
        "",
        "## Axis 2 — Reasoning Effort, Policy Accuracy & Latency (`d6.huy-doi-don.s0002`)",
        "",
        "| Tier | Mode | Score | Finish | Latency (s) | Prompt | Completion | Reasoning | Total Tokens |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for r in report["axis2"]:
        if r.get("error"):
            lines.append(f"| `{r['tier']}` | `{r['mode']}` | ERR | - | {r.get('latency_s', 0):.2f} | - | - | - | `{r['error'][:80]}` |")
        else:
            lines.append(
                f"| `{r['tier']}` | `{r['mode']}` | **{r['score']}/{r['max_score']}** | `{r.get('finish_reason')}` | "
                f"{r['latency_s']:.2f} | {r['prompt_tokens']:,} | {r['completion_tokens']:,} | "
                f"{r['reasoning_tokens']:,} | {r['total_tokens']:,} |"
            )

    lines += [
        "",
        "## Axis 3 — Vietnamese Vision OCR, Handwriting & Red Stamp/Signature",
        "",
        "### 3a. Printed Invoice (`HD_5953.png` — Gold: `tong_tien=21433500`, `ngay=25/10/2026`, `tong_so_luong=20`)",
        "",
        "| Tier | View | `tong_tien` | `ngay` | `tong_so_luong` | Latency (s) | Tokens |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    for r in report["axis3"]:
        if r["image_id"] == "hd_5953":
            if r.get("error"):
                lines.append(f"| `{r['tier']}` | `{r['view']}` | ERR | ERR | ERR | {r['latency_s']:.2f} | `{r['error'][:60]}` |")
            else:
                p = r.get("parsed") or {}
                em = r.get("exact_matches") or {}
                def fmt(k: str) -> str:
                    if k not in em:
                        return f"`{p.get(k)}`"
                    mark = "OK" if em[k] else "WRONG"
                    return f"{mark} (`{p.get(k)}`)"
                lines.append(
                    f"| `{r['tier']}` | `{r['view']}` | {fmt('tong_tien')} | {fmt('ngay')} | {fmt('tong_so_luong')} | {r['latency_s']:.2f} | {r['total_tokens']:,} |"
                )

    lines += [
        "",
        "### 3b. Handwritten Receipt (`IMG_20260120_3774.png` — cross-model comparison)",
        "",
        "| Tier | View | `so_phieu` | `ngay` | `nguoi_nop` | `so_tien_so` | `so_tien_chu` | Tokens |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :---: |",
    ]
    for r in report["axis3"]:
        if r["image_id"] == "handwriting_3774":
            if r.get("error"):
                lines.append(f"| `{r['tier']}` | `{r['view']}` | ERR | - | - | - | `{r['error'][:50]}` | 0 |")
            else:
                p = r.get("parsed") or {}
                lines.append(
                    f"| `{r['tier']}` | `{r['view']}` | `{p.get('so_phieu')}` | `{p.get('ngay')}` | "
                    f"{p.get('nguoi_nop')} | `{p.get('so_tien_so')}` | {p.get('so_tien_chu')} | {r['total_tokens']:,} |"
                )

    lines += [
        "",
        "### 3c. Red Stamp & Signature (`d1.duyet-phieu-chi-gui` — `IMG_0001` & `IMG_0002`)",
        "",
        "| Image | Tier | View | Stamp | Signature | Amount | Notes | Tokens |",
        "| :--- | :--- | :--- | :---: | :---: | :---: | :--- | :---: |",
    ]
    for r in report["axis3"]:
        if r["image_id"].startswith("stamp_"):
            if r.get("error"):
                lines.append(f"| `{r['image_id']}` | `{r['tier']}` | `{r['view']}` | ERR | ERR | - | `{r['error'][:50]}` | 0 |")
            else:
                p = r.get("parsed") or {}
                notes = str(p.get("notes") or "").replace("|", "/")[:80]
                lines.append(
                    f"| `{r['image_id']}` | `{r['tier']}` | `{r['view']}` | `{p.get('has_red_stamp')}` | "
                    f"`{p.get('has_signature')}` | `{p.get('amount')}` | {notes} | {r['total_tokens']:,} |"
                )

    lines += [
        "",
        "## Axis 4 — GUI Coordinate Grounding (1280×800 Mockup)",
        "",
        "| Tier | Condition | Hit Rate | Mean L2 Error (px) | Latency (s) | Tokens |",
        "| :--- | :--- | :---: | :---: | :---: | :---: |",
    ]
    for r in report["axis4"]["results"]:
        if r.get("error"):
            lines.append(f"| `{r['tier']}` | `{r['condition']}` | ERR | - | {r['latency_s']:.2f} | `{r['error'][:60]}` |")
        elif r["condition"] == "raw":
            lines.append(
                f"| `{r['tier']}` | `raw` | {r['hits']}/{r['total']} | {r['mean_l2_px']} | {r['latency_s']:.2f} | {r['tokens']:,} |"
            )
        elif r["condition"] == "grid":
            lines.append(
                f"| `{r['tier']}` | `grid (cell)` | {r['cell_hits']}/{r['total']} | {r['cell_mean_l2_px']} | {r['latency_s']:.2f} | {r['tokens']:,} |"
            )
            lines.append(
                f"| `{r['tier']}` | `grid (xy)` | {r['xy_hits']}/{r['total']} | {r['xy_mean_l2_px']} | {r['latency_s']:.2f} | (same) |"
            )
        else:
            lines.append(
                f"| `{r['tier']}` | `zoom_icon (+)` | {r['hits']}/{r['total']} | {r['l2_px']} | {r['latency_s']:.2f} | {r['tokens']:,} |"
            )

    return "\n".join(lines) + "\n"


async def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    api_key, base_url, models = load_team_env(KIT / ".env.team")
    print(f"Loaded .env.team: base_url={base_url}, models={list(models.keys())}")

    client = AsyncOpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=REQ_TIMEOUT,
        max_retries=0,
    )
    sem = asyncio.Semaphore(CONCURRENCY)

    axis1 = await run_axis1(client, sem, models)
    axis2 = await run_axis2(client, sem, models)
    axis3 = await run_axis3(client, sem, models)
    axis4 = await run_axis4(client, sem, models)

    report = {
        "base_url": base_url,
        "models": models,
        "total_tokens": TOTAL_TOKENS,
        "axis1": axis1,
        "axis2": axis2,
        "axis3": axis3,
        "axis4": axis4,
    }
    json_path = OUT_DIR / "probe_report.json"
    md_path = OUT_DIR / "probe_report.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md = render_markdown_report(report)
    md_path.write_text(md, encoding="utf-8")
    print(f"\n=== PROBE COMPLETE: total_tokens={TOTAL_TOKENS:,} ===")
    print(md)


if __name__ == "__main__":
    asyncio.run(main())
