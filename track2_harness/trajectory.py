"""ATIF v1.8 trajectory writer that strips raw base64 images to keep batch_*.zip < 200 MB.

Owner: Lac Anh Doan Tran (Lead) — branch: feat/core-loop
Tái sử dụng chuẩn schema `ATIF-v1.8` của `harbor==0.27.0` (`harbor.models.trajectories`).
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
from typing import Any

_BASE64_DATA_URL_RE = re.compile(r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]{120,}")


def sanitize_for_trajectory(obj: Any) -> Any:
    """Recursively replace inline base64 images with compact sha256 metadata placeholders."""
    if isinstance(obj, str):
        def _repl(match: re.Match[str]) -> str:
            raw = match.group(0)
            digest = hashlib.sha256(raw.encode("ascii", errors="ignore")).hexdigest()[:12]
            return f"[image omitted sha256={digest} len={len(raw)}]"
        return _BASE64_DATA_URL_RE.sub(_repl, obj)
    if isinstance(obj, list):
        return [sanitize_for_trajectory(x) for x in obj]
    if isinstance(obj, dict):
        return {k: sanitize_for_trajectory(v) for k, v in obj.items()}
    return obj


class TrajectoryWriter:
    """Incrementally writes `trajectory.json` into `logs_dir` after every step."""

    def __init__(
        self,
        logs_dir: pathlib.Path,
        *,
        agent_name: str = "vnpt-track2-harness",
        agent_version: str = "0.1.0",
        model_name: str = "",
        tool_definitions: list[dict[str, Any]] | None = None,
    ) -> None:
        self.logs_dir = pathlib.Path(logs_dir)
        self.path = self.logs_dir / "trajectory.json"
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
        clean = sanitize_for_trajectory(step)
        clean.setdefault("step_id", len(self.steps) + 1)
        self.steps.append(clean)
        self.flush()

    def flush(self) -> None:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "schema_version": "ATIF-v1.8",
            "agent": self.agent_meta,
            "steps": self.steps,
        }
        if self.final_metrics:
            payload["final_metrics"] = self.final_metrics
        self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
