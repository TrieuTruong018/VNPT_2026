"""ATIF v1.8 trajectory writer that strips raw base64 images & secrets atomically.

Owner: Lac Anh Doan Tran (Lead) — branch: feat/core-loop
Tái sử dụng chuẩn schema `ATIF-v1.8` của `harbor==0.27.0` (`harbor.models.trajectories`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import uuid
from typing import Any

_BASE64_DATA_URL_RE = re.compile(r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]{120,}")
_SECRET_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")
_RAW_BASE64_RE = re.compile(r"^[A-Za-z0-9+/=\s]{2048,}$")
_ALLOWED_METRIC_KEYS = ("prompt_tokens", "completion_tokens", "cached_tokens", "cost_usd", "extra")


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _sha256_short(raw: str) -> str:
    return hashlib.sha256(raw.encode("ascii", errors="ignore")).hexdigest()[:12]


def _sanitize_string(value: str) -> str:
    def _repl_img(match: re.Match[str]) -> str:
        raw = match.group(0)
        return f"[image omitted sha256={_sha256_short(raw)} len={len(raw)}]"

    cleaned = _BASE64_DATA_URL_RE.sub(_repl_img, value)
    cleaned = _SECRET_RE.sub("[REDACTED_SECRET]", cleaned)

    if len(cleaned) >= 2048 and _RAW_BASE64_RE.fullmatch(cleaned):
        compact_len = len("".join(cleaned.split()))
        if compact_len > 0 and (len(cleaned) - compact_len) / len(cleaned) < 0.05:
            return f"[raw base64 omitted sha256={_sha256_short(cleaned)} len={len(cleaned)}]"
    return cleaned


def sanitize_for_trajectory(obj: Any) -> Any:
    """Recursively strip inline base64 images, raw base64 blobs, and API secrets."""
    if isinstance(obj, str):
        return _sanitize_string(obj)
    if isinstance(obj, (bytes, bytearray)):
        try:
            return _sanitize_string(obj.decode("utf-8"))
        except UnicodeDecodeError:
            return f"[bytes omitted len={len(obj)}]"
    if isinstance(obj, list):
        return [sanitize_for_trajectory(x) for x in obj]
    if isinstance(obj, tuple):
        return tuple(sanitize_for_trajectory(x) for x in obj)
    if isinstance(obj, dict):
        out: dict[Any, Any] = {}
        for k, v in obj.items():
            if k == "base64_data" and isinstance(v, str) and len(v) > 32:
                out[k] = f"[raw base64 omitted sha256={_sha256_short(v)} len={len(v)}]"
            else:
                out[k] = sanitize_for_trajectory(v)
        return out
    return obj


def _normalize_tool_call(tc: dict[str, Any]) -> dict[str, Any]:
    raw_args = tc.get("arguments", {})
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args) if raw_args.strip() else {}
            args = parsed if isinstance(parsed, dict) else {"value": parsed}
        except json.JSONDecodeError as exc:
            args = {"_raw": raw_args, "_parse_error": str(exc)}
    elif isinstance(raw_args, dict):
        args = raw_args
    else:
        args = {"value": raw_args}

    return {
        "tool_call_id": str(tc.get("tool_call_id", "")),
        "function_name": str(tc.get("function_name", "")),
        "arguments": args,
    }


class TrajectoryWriter:
    """Incrementally and atomically writes ATIF v1.8 `trajectory.json` into `logs_dir`."""

    def __init__(
        self,
        logs_dir: pathlib.Path,
        *,
        agent_name: str = "vnpt-track2-harness",
        agent_version: str = "0.1.0",
        model_name: str = "",
        tool_definitions: list[dict[str, Any]] | None = None,
        session_id: str | None = None,
    ) -> None:
        self.logs_dir = pathlib.Path(logs_dir)
        self.path = self.logs_dir / "trajectory.json"
        self.session_id = session_id or uuid.uuid4().hex
        self.agent_meta: dict[str, Any] = {
            "name": agent_name,
            "version": agent_version,
            "model_name": model_name,
        }
        if tool_definitions:
            self.agent_meta["tool_definitions"] = tool_definitions
        self.steps: list[dict[str, Any]] = []
        self.final_metrics: dict[str, Any] = {}

    def append_step(self, step: dict[str, Any]) -> None:
        clean = sanitize_for_trajectory(dict(step))
        clean.setdefault("step_id", len(self.steps) + 1)
        self.steps.append(clean)
        self.flush()

    def record_step(
        self,
        source: str,
        message: str,
        *,
        model_name: str | None = None,
        reasoning_effort: str | None = None,
        reasoning_content: str | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        observation_results: list[dict[str, Any]] | None = None,
        metrics: dict[str, Any] | None = None,
        timestamp: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record a Harbor ATIF-v1.8 compatible step and flush atomically."""
        step: dict[str, Any] = {
            "step_id": len(self.steps) + 1,
            "timestamp": timestamp or _utc_now_iso(),
            "source": source,
            "message": message,
        }
        if source == "agent":
            if model_name is not None:
                step["model_name"] = model_name
            if reasoning_effort is not None:
                step["reasoning_effort"] = reasoning_effort
            if reasoning_content is not None:
                step["reasoning_content"] = reasoning_content
            if tool_calls:
                step["tool_calls"] = [_normalize_tool_call(tc) for tc in tool_calls]
            if metrics is not None:
                clean_metrics = {
                    k: metrics[k]
                    for k in _ALLOWED_METRIC_KEYS
                    if k in metrics and metrics[k] is not None
                }
                if clean_metrics:
                    step["metrics"] = clean_metrics

        if observation_results:
            results_out: list[dict[str, str]] = []
            for r in observation_results:
                item: dict[str, str] = {"content": str(r.get("content", ""))}
                if r.get("source_call_id") is not None:
                    item["source_call_id"] = str(r["source_call_id"])
                results_out.append(item)
            step["observation"] = {"results": results_out}
        if extra is not None:
            step["extra"] = extra

        self.append_step(step)
        return self.steps[-1]

    def set_final_metrics(
        self,
        *,
        total_prompt_tokens: int,
        total_completion_tokens: int,
        total_cached_tokens: int = 0,
        total_steps: int | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        fm: dict[str, Any] = {
            "total_prompt_tokens": int(total_prompt_tokens),
            "total_completion_tokens": int(total_completion_tokens),
            "total_cached_tokens": int(total_cached_tokens),
            "total_steps": len(self.steps) if total_steps is None else int(total_steps),
        }
        if extra is not None:
            fm["extra"] = sanitize_for_trajectory(extra)
        self.final_metrics = fm

    def flush(self) -> None:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "schema_version": "ATIF-v1.8",
            "session_id": self.session_id,
            "agent": sanitize_for_trajectory(self.agent_meta),
            "steps": self.steps,
        }
        if self.final_metrics:
            payload["final_metrics"] = self.final_metrics
        serialized = json.dumps(payload, ensure_ascii=True, indent=2, default=str) + "\n"
        tmp_path = self.logs_dir / f".{self.path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            tmp_path.write_text(serialized, encoding="utf-8")
            os.replace(tmp_path, self.path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
