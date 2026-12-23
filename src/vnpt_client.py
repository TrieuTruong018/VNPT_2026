"""Thin VNPT httpx transport, 3-model openai-agents builder, Mock transport & smoke CLI."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import time
from contextvars import ContextVar
from typing import Any

import httpx
from agents import OpenAIChatCompletionsModel, set_tracing_disabled
from openai import AsyncOpenAI

from src.config import Settings
from src.schemas import ModelTier

os.environ.setdefault("OPENAI_AGENTS_DISABLE_TRACING", "1")
set_tracing_disabled(disabled=True)

LAST_CALL_LOGPROBS: ContextVar[dict[str, Any] | None] = ContextVar(
    "last_call_logprobs", default=None
)
# Mutable per-run container inside ContextVar so writes from child asyncio Tasks
# spawned by `openai-agents` Runner/guardrails remain visible to the parent coroutine.
LAST_CALL_HOLDER: ContextVar[dict[str, Any] | None] = ContextVar(
    "last_call_holder", default=None
)


def reset_last_call_logprobs() -> dict[str, Any]:
    """Reset logprobs capture slot for a fresh Runner.run() invocation."""
    holder: dict[str, Any] = {"logprobs": None}
    LAST_CALL_HOLDER.set(holder)
    LAST_CALL_LOGPROBS.set(None)
    return holder


def get_last_call_logprobs(holder: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if holder is not None:
        return holder.get("logprobs")
    active = LAST_CALL_HOLDER.get()
    if active is not None:
        return active.get("logprobs")
    return LAST_CALL_LOGPROBS.get()


def extract_answer_logprob_margin(
    logprobs_obj: dict[str, Any] | None,
    valid_labels: list[str],
) -> tuple[float | None, float | None]:
    """Compute (answer_logprob, top1_minus_top2_margin) for the emitted option letter."""
    if not logprobs_obj or not isinstance(logprobs_obj, dict):
        return None, None

    content = logprobs_obj.get("content")
    if not isinstance(content, list) or not content:
        return None, None

    allowed = {lbl.upper() for lbl in valid_labels}
    for entry in reversed(content):
        if not isinstance(entry, dict):
            continue
        tok = str(entry.get("token", "")).strip().strip('"\'.,:;').upper()
        if tok not in allowed:
            continue
        lp = entry.get("logprob")
        top_lps = entry.get("top_logprobs") or []
        if not isinstance(lp, (int, float)):
            continue
        alt_lps: list[float] = []
        for cand in top_lps:
            if not isinstance(cand, dict):
                continue
            ctok = str(cand.get("token", "")).strip().strip('"\'.,:;').upper()
            clp = cand.get("logprob")
            if isinstance(clp, (int, float)) and ctok != tok:
                alt_lps.append(float(clp))
        margin = float(lp) - max(alt_lps) if alt_lps else None
        return float(lp), round(margin, 6) if margin is not None else None

    return None, None


class VNPTTransport(httpx.AsyncBaseTransport):
    """Thin async httpx transport handling VNPT auth, optional URL rewrite & logprobs capture."""

    def __init__(
        self,
        settings: Settings,
        inner: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._inner = inner or httpx.AsyncHTTPTransport()

    def _rewrite_url_if_needed(self, request: httpx.Request) -> httpx.URL:
        if not self._settings.vnpt_path_rewrite:
            return request.url
        path = request.url.path.rstrip("/")
        if not path.endswith("/chat/completions"):
            return request.url
        try:
            payload = json.loads(request.content.decode("utf-8"))
            model_name = str(payload.get("model", ""))
        except Exception:
            return request.url
        slug = self._settings.endpoint_slug_for_model(model_name)
        return request.url.copy_with(path=f"{path}/{slug}")

    def _build_headers(self, request: httpx.Request) -> httpx.Headers:
        headers = httpx.Headers(request.headers)
        key = self._settings.effective_api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        if self._settings.vnpt_auth_mode == "legacy_headers":
            if self._settings.vnpt_token_id:
                headers["Token-id"] = self._settings.vnpt_token_id
            if self._settings.vnpt_token_key:
                headers["Token-key"] = self._settings.vnpt_token_key
        return headers

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        new_url = self._rewrite_url_if_needed(request)
        new_headers = self._build_headers(request)
        rewritten = httpx.Request(
            method=request.method,
            url=new_url,
            headers=new_headers,
            content=request.content,
            extensions=request.extensions,
        )
        response = await self._inner.handle_async_request(rewritten)
        raw_body = await response.aread()

        try:
            data = json.loads(raw_body.decode("utf-8"))
            choices = data.get("choices") or []
            lp = choices[0].get("logprobs") if (choices and isinstance(choices[0], dict)) else None
        except Exception:
            lp = None
        LAST_CALL_LOGPROBS.set(lp)
        holder = LAST_CALL_HOLDER.get()
        if holder is not None:
            holder["logprobs"] = lp

        return httpx.Response(
            status_code=response.status_code,
            headers=response.headers,
            content=raw_body,
            request=rewritten,
        )

    async def aclose(self) -> None:
        await self._inner.aclose()


class MockVNPTTransport(httpx.AsyncBaseTransport):
    """Deterministic offline Chat Completions transport for zero-quota unit & E2E tests."""

    def __init__(self, low_conf_qids: set[str] | None = None, default_answer: str = "A") -> None:
        self.low_conf_qids = low_conf_qids or set()
        self.default_answer = default_answer
        self.requests: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        self.requests.append(
            {
                "url": str(request.url),
                "path": request.url.path,
                "headers": dict(request.headers),
                "model": body.get("model"),
                "max_tokens": body.get("max_tokens"),
                "extra_body": {
                    k: body.get(k)
                    for k in (
                        "logprobs",
                        "top_logprobs",
                        "response_format",
                        "reasoning_effort",
                        "chat_template_kwargs",
                    )
                    if k in body
                },
            }
        )

        full_prompt = " ".join(str(m.get("content", "")) for m in body.get("messages", []))
        m_labels = re.search(r"Các nhãn hợp lệ:\s*\[([^\]]+)\]", full_prompt)
        labels = (
            [x.strip() for x in m_labels.group(1).split(",") if x.strip()]
            if m_labels
            else ["A", "B", "C", "D"]
        )
        ans = self.default_answer if self.default_answer in labels else labels[0]
        alt_tok = next((lbl for lbl in labels if lbl != ans), "A" if ans != "A" else "B")
        is_low_conf = any(tag in full_prompt for tag in self.low_conf_qids) or (
            "[LOW_CONF]" in full_prompt
        )
        top1_lp, top2_lp = (-0.80, -0.95) if is_low_conf else (-0.05, -2.50)

        payload = {
            "id": f"chatcmpl-mock-{len(self.requests)}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": body.get("model", "vnptai-hackathon-2026/v-swift"),
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            {"reasoning_brief": "mock deterministic response", "answer": ans},
                            ensure_ascii=False,
                        ),
                    },
                    "finish_reason": "stop",
                    "logprobs": {
                        "content": [
                            {
                                "token": ans,
                                "logprob": top1_lp,
                                "top_logprobs": [
                                    {"token": ans, "logprob": top1_lp},
                                    {"token": alt_tok, "logprob": top2_lp},
                                ],
                            }
                        ]
                    },
                }
            ],
            "usage": {"prompt_tokens": 24, "completion_tokens": 12, "total_tokens": 36},
        }
        return httpx.Response(
            status_code=200,
            headers={"Content-Type": "application/json"},
            content=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            request=request,
        )


def build_vnpt_models(
    settings: Settings,
    mock_transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[dict[ModelTier, OpenAIChatCompletionsModel], httpx.AsyncClient]:
    """Build {flash, swift, pro} OpenAIChatCompletionsModel dict bound to VNPTTransport."""
    set_tracing_disabled(disabled=settings.openai_agents_disable_tracing)
    transport = VNPTTransport(settings=settings, inner=mock_transport)
    http_client = httpx.AsyncClient(
        transport=transport,
        timeout=httpx.Timeout(settings.request_timeout_sec, connect=5.0),
    )
    api_key = settings.effective_api_key() or "mock-key"
    client = AsyncOpenAI(
        api_key=api_key,
        base_url=settings.resolved_chat_base_url(),
        max_retries=0,  # Retries strictly managed by src/quota.py (tenacity)
        http_client=http_client,
    )
    models: dict[ModelTier, OpenAIChatCompletionsModel] = {
        "flash": OpenAIChatCompletionsModel(
            model=settings.model_name_for_tier("flash"),
            openai_client=client,
        ),
        "swift": OpenAIChatCompletionsModel(
            model=settings.model_name_for_tier("swift"),
            openai_client=client,
        ),
        "pro": OpenAIChatCompletionsModel(
            model=settings.model_name_for_tier("pro"),
            openai_client=client,
        ),
    }
    return models, http_client


async def _run_smoke_test(tier: ModelTier) -> int:
    """Single-tier live smoke test against VNPT 2026 gateway. Never prints secrets."""
    cfg = Settings()
    if not cfg.effective_api_key():
        print("[smoke-test] ERROR: VNPTAI_API_KEY / VNPT_LLM_VIRTUAL_KEY is empty in .env")
        return 1

    model_name = cfg.model_name_for_tier(tier)
    url = f"{cfg.resolved_chat_base_url()}/chat/completions"
    payload: dict[str, Any] = {
        "model": model_name,
        "messages": [
            {
                "role": "system",
                "content": 'Return JSON only: {"reasoning_brief":"short","answer":"A"}',
            },
            {"role": "user", "content": "Smoke test: 1+1=? Choices: A. 2, B. 3"},
        ],
        "response_format": {"type": "json_object"},
        "logprobs": True,
        "top_logprobs": 5,
    }
    if tier == "pro":
        payload["max_tokens"] = cfg.pro_max_tokens
        if cfg.pro_reasoning_effort != "none":
            payload["reasoning_effort"] = cfg.pro_reasoning_effort
    else:
        if cfg.fast_enable_thinking:
            payload["max_tokens"] = cfg.fast_max_tokens
            payload["chat_template_kwargs"] = {"enable_thinking": True}
        else:
            payload["temperature"] = 0.0
            payload["max_tokens"] = min(cfg.fast_max_tokens, 512)
            payload["chat_template_kwargs"] = {"enable_thinking": False}

    reset_last_call_logprobs()
    transport = VNPTTransport(settings=cfg)
    t0 = time.time()
    try:
        async with httpx.AsyncClient(
            transport=transport, timeout=httpx.Timeout(cfg.request_timeout_sec, connect=5.0)
        ) as http:
            resp = await http.post(url, json=payload)
        elapsed = time.time() - t0
        has_lp = get_last_call_logprobs() is not None
        print(
            f"[smoke-test] tier={tier} model={model_name} status={resp.status_code} "
            f"latency={elapsed:.2f}s logprobs_present={has_lp}"
        )
        if resp.status_code == 200:
            data = resp.json()
            msg = data["choices"][0]["message"]
            content = msg.get("content") or ""
            finish = data["choices"][0].get("finish_reason")
            valid_json = False
            try:
                json.loads(content)
                valid_json = True
            except Exception:
                pass
            usage = data.get("usage") or {}
            comp_details = usage.get("completion_tokens_details") or {}
            r_tok = comp_details.get("reasoning_tokens")
            print(
                f"[smoke-test] SUCCESS valid_json={valid_json} finish={finish} "
                f"reasoning_tokens={r_tok} usage={usage} content={content[:200]!r}"
            )
            return 0
        print(f"[smoke-test] response_preview={resp.text[:300].replace(chr(10), ' ')}")
        return 2
    except Exception as exc:
        elapsed = time.time() - t0
        print(f"[smoke-test] tier={tier} error={type(exc).__name__}: {exc} latency={elapsed:.2f}s")
        return 2


def main() -> int:
    parser = argparse.ArgumentParser(description="VNPT adapter CLI")
    parser.add_argument("--smoke-test", action="store_true", help="Run 1-call live smoke test")
    parser.add_argument("--tier", choices=["flash", "swift", "pro"], default="swift")
    args = parser.parse_args()
    if args.smoke_test:
        return asyncio.run(_run_smoke_test(args.tier))
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
