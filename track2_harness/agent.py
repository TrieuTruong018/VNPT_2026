"""Harbor BaseAgent entrypoint for the VNPT AI Hackathon 2026 Track 2 harness.

Owner: Lac Anh Doan Tran (Lead) — branch: feat/core-loop
Kết nối các module độc lập của 5 thành viên qua `track2_harness/protocols.py`.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import pathlib
import re
import time
from collections.abc import Callable
from typing import Any

import openai

from track2_harness.compactor import ContextCompactor
from track2_harness.llm_client import (
    VNPTLLMClient,
    VNPTModelRegistry,
    get_shared_vpro_pacer,
    get_shared_vswift_pacer,
    parse_vnpt_models,
)
from track2_harness.prompts import BASE_SYSTEM_PROMPT, build_initial_user_prompt
from track2_harness.protocols import (
    BootstrapInfo,
    ExecResult,
    ImagePayload,
    ModelTier,
    ToolResult,
    truncate_head_tail,
)
from track2_harness.tools.bootstrap import Bootstrapper
from track2_harness.tools.gui import GUI_ACTION_SPEC, UnifiedGuiTool
from track2_harness.tools.parallel import (
    ToolCallItem,
    execute_tool_calls_batch,
    resolve_max_concurrency,
    resolve_max_images_per_turn,
    resolve_parallel_read_flag,
)
from track2_harness.tools.shell import RUN_SHELL_SPEC, ShellTool
from track2_harness.tools.skills import SkillStore, build_load_skill_spec
from track2_harness.tools.verifier import FINISH_TASK_SPEC, OutputVerifier
from track2_harness.tools.vision import INSPECT_IMAGE_SPEC, VisionTool
from track2_harness.trajectory import TrajectoryWriter

try:
    from harbor.agents.base import AgentCapabilities, BaseAgent
    from harbor.agents.terminus_2.terminus_2 import Terminus2
except ImportError:

    class AgentCapabilities:  # type: ignore[no-redef]
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

    class Terminus2:  # type: ignore[no-redef]
        MODEL_CONNECTION = None

    class BaseAgent:  # type: ignore[no-redef]
        def __init__(
            self,
            logs_dir: pathlib.Path | str,
            model_name: str | None = None,
            logger: Any | None = None,
            base_url: str | None = None,
            **kwargs: Any,
        ) -> None:
            self.logs_dir = pathlib.Path(logs_dir)
            self.model_name = model_name
            self.logger = logger
            self.base_url = base_url
            self.model_connection = None


class HarborEnvAdapter:
    """Adapter mapping Harbor `BaseEnvironment` (or `MockEnvironment`) to `EnvAdapter`."""

    def __init__(self, env: Any) -> None:
        self._env = env

    async def exec(self, command: str, timeout_sec: int | None = None) -> ExecResult:
        try:
            if timeout_sec is not None:
                raw = await asyncio.wait_for(
                    self._env.exec(command, timeout_sec=timeout_sec),
                    timeout=float(timeout_sec) + 5.0,
                )
            else:
                raw = await self._env.exec(command)
        except asyncio.TimeoutError:
            return ExecResult(
                stdout="",
                stderr="Command timed out",
                exit_code=124,
                timed_out=True,
            )

        if hasattr(raw, "exit_code"):
            exit_code = int(raw.exit_code)
        else:
            rc = getattr(raw, "return_code", 0)
            exit_code = int(rc) if rc is not None else 0

        stdout = "" if getattr(raw, "stdout", None) is None else str(raw.stdout)
        stderr = "" if getattr(raw, "stderr", None) is None else str(raw.stderr)
        timed_out = bool(getattr(raw, "timed_out", False))
        return ExecResult(
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            timed_out=timed_out,
        )

    async def upload_file(
        self,
        source_path: str | pathlib.Path,
        target_path: str | pathlib.Path,
    ) -> None:
        await self._env.upload_file(str(source_path), str(target_path))

    async def download_file(
        self,
        source_path: str | pathlib.Path,
        target_path: str | pathlib.Path,
    ) -> None:
        await self._env.download_file(str(source_path), str(target_path))


_LOCAL_HOST_RE = re.compile(r"\b([a-z0-9-]+)\.local\b", re.IGNORECASE)
_HTTP_MUTATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<!\S)-X\s*(?i:POST|PUT|PATCH|DELETE)\b"),
    re.compile(r"--request(?:=|\s+)(?i:POST|PUT|PATCH|DELETE)\b"),
    re.compile(r"(?<!\S)(?:-d|--data|--data-raw|--data-binary|--data-urlencode|-F|--form)(?:=|\s|$)"),
    re.compile(
        r"urllib\.request\.Request\([^)]*(?:data\s*=|method\s*=\s*['\"](?i:POST|PUT|PATCH|DELETE)['\"])",
        re.DOTALL,
    ),
    re.compile(r"\.urlopen\([^,]+,\s*data\s*=", re.DOTALL),
    re.compile(r"\b(?:requests|httpx)\.(?:post|put|patch|delete)\s*\(", re.IGNORECASE),
    re.compile(r"\bmethod\s*=\s*['\"](?i:POST|PUT|PATCH|DELETE)['\"]"),
    re.compile(r"\.request\(\s*['\"](?i:POST|PUT|PATCH|DELETE)['\"]"),
)


_HTTP_ERROR_OUT_RE = re.compile(
    r"\bHTTP(?:/[\d.]+|\s+Error)?\s+[45]\d\d\b|\"ok\"\s*:\s*false|\bSTATUS\s+[45]\d\d\b|\bhttp=[45]\d\d\b",
    re.IGNORECASE,
)
_SHELL_STALL_RE = re.compile(
    r"\bHTTP(?:/[\d.]+|\s+Error)?\s+404\b"
    r"|Không tìm thấy"
    r"|Không có tài nguyên"
    r"|['\"]status['\"]\s*:\s*404\b"
    r"|curl:\s*\(52\)"
    r"|Empty reply from server"
    r"|Could not resolve host",
    re.IGNORECASE,
)
_FAST_GUI_ACTIONS = frozenset({"scroll", "key", "type_text", "wait"})


def _is_external_http_mutation(command: str) -> bool:
    """Return True if `command` issues an HTTP write/mutation to a non-GUI `*.local` service."""
    if not command:
        return False
    hosts = [h.lower() for h in _LOCAL_HOST_RE.findall(command)]
    external_hosts = [h for h in hosts if h != "gui"]
    if not external_hosts:
        return False
    return any(pat.search(command) for pat in _HTTP_MUTATION_PATTERNS)


def _is_empty_shell_output(output: str) -> bool:
    """Return True when `run_shell` returned `(no output)` (with or without exit header)."""
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    if not lines:
        return True
    if lines[-1] != "(no output)":
        return False
    return len(lines) == 1 or (len(lines) == 2 and lines[0].startswith("[exit_code="))


def _detect_shell_stall(
    command: str,
    output: str,
    prev_no_output_prefix: str | None = None,
) -> tuple[bool, str | None]:
    """Detect blind-probing / stalled `run_shell` results (404, curl 52, repeated empty output).

    Returns `(is_stall, next_no_output_prefix)`.
    """
    if _SHELL_STALL_RE.search(output):
        return True, None
    if _is_empty_shell_output(output):
        prefix = command.strip()[:60]
        if prefix and prev_no_output_prefix is not None and prefix == prev_no_output_prefix:
            return True, prefix
        return False, prefix or None
    return False, None


def select_turn_tier(
    *,
    step: int,
    consecutive_errors: int,
    repeated_call_streak: int,
    last_finish_rejected: bool,
    gui_stuck_or_loop: bool,
    last_turn_had_gui_screenshot: bool,
    last_gui_action: str | None = None,
) -> tuple[ModelTier, str | None]:
    """Deterministic selective routing across `v-pro` and `v-swift`."""
    if step == 1:
        return ("pro", "medium")
    if (
        consecutive_errors >= 2
        or repeated_call_streak >= 2
        or last_finish_rejected
        or gui_stuck_or_loop
    ):
        return ("pro", "medium")
    if last_turn_had_gui_screenshot:
        norm_action = last_gui_action.strip().lower() if isinstance(last_gui_action, str) else ""
        if norm_action in _FAST_GUI_ACTIONS:
            return ("swift", None)
        return ("pro", None)
    return ("swift", None)


def _normalize_crop_box_arg(raw: Any) -> tuple[int, int, int, int] | None:
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        vals: list[int] = []
        for item in raw:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise ValueError(f"Invalid crop_box element: {item!r}; expected number.")
            vals.append(int(round(item)))
        return (vals[0], vals[1], vals[2], vals[3])
    raise ValueError(f"Invalid crop_box: {raw!r}; expected 4 numeric values.")


async def _call_vision_inspect(
    vision_tool: Any,
    env: Any,
    args: dict[str, Any],
) -> ToolResult:
    """Forward `inspect_image` args, supporting optional `rotate_deg`/`enhance` when present."""
    sig_params = inspect.signature(vision_tool.inspect_image).parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
    raw_page = args.get("page")
    kwargs: dict[str, Any] = {
        "path": str(args.get("path", "")),
        "page": 1 if raw_page is None else int(raw_page),
        "crop_box": _normalize_crop_box_arg(args.get("crop_box")),
    }
    for extra_key in ("rotate_deg", "enhance"):
        if extra_key in args and args[extra_key] is not None:
            if accepts_var_kw or extra_key in sig_params:
                kwargs[extra_key] = args[extra_key]
    return await vision_tool.inspect_image(env, **kwargs)


async def _call_verify_outputs(
    verifier: Any,
    env: Any,
    summary: str,
    *,
    instruction: str = "",
) -> ToolResult:
    """Forward `instruction` to `verifier.verify_outputs` when supported by its signature."""
    sig_params = inspect.signature(verifier.verify_outputs).parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
    if accepts_var_kw or "instruction" in sig_params:
        return await verifier.verify_outputs(env, summary, instruction=instruction)
    return await verifier.verify_outputs(env, summary)


def _parse_tool_call_args(raw_args: Any) -> tuple[dict[str, Any] | None, str | None]:
    if isinstance(raw_args, dict):
        return raw_args, None
    if raw_args is None or raw_args == "":
        return {}, None
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
        except json.JSONDecodeError as exc:
            return None, f"Invalid JSON tool arguments: {exc}"
        if not isinstance(parsed, dict):
            return None, f"Tool arguments must be a JSON object, got {type(parsed).__name__}"
        return parsed, None
    return None, f"Unsupported tool arguments type: {type(raw_args).__name__}"


def _extract_usage(resp: Any) -> tuple[int, int, int] | None:
    usage = getattr(resp, "usage", None)
    if usage is None:
        return None
    prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
    completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
    details = getattr(usage, "prompt_tokens_details", None)
    cached_tokens = int(getattr(details, "cached_tokens", 0) or 0) if details is not None else 0
    return prompt_tokens, completion_tokens, cached_tokens


class VNPTAgent(BaseAgent):
    """Adaptive Track 2 harness (native tool calling + VProPacer + observation masking)."""

    MODEL_CONNECTION = Terminus2.MODEL_CONNECTION
    capabilities = AgentCapabilities(base_url=True, atif=True)

    def __init__(
        self,
        logs_dir: pathlib.Path | str,
        model_name: str | None = None,
        logger: Any | None = None,
        base_url: str | None = None,
        *,
        llm_client: Any | None = None,
        max_steps: int = 64,
        time_budget_sec: float = 550.0,
        token_budget_per_task: int = 700_000,
        max_finish_rejections: int = 3,
        enable_pre_commit_hold: bool = True,
        enable_pre_finish_audit: bool = True,
        enable_parallel_read_tools: bool | None = None,
        parallel_read_max_concurrency: int | None = None,
        parallel_max_images_per_turn: int | None = None,
        bootstrapper: Any | None = None,
        shell_tool: Any | None = None,
        vision_tool: Any | None = None,
        skill_store: Any | None = None,
        verifier: Any | None = None,
        gui_tool_factory: Callable[[str], Any] | None = None,
        compactor: Any | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            logs_dir=pathlib.Path(logs_dir),
            model_name=model_name,
            logger=logger,
            base_url=base_url,
            **kwargs,
        )
        self._llm_client = llm_client
        self.max_steps = max(1, int(max_steps))
        self.time_budget_sec = float(time_budget_sec)
        self.token_budget_per_task = max(1, int(token_budget_per_task))
        self.max_finish_rejections = max(1, int(max_finish_rejections))
        self.enable_pre_commit_hold = bool(enable_pre_commit_hold)
        self.enable_pre_finish_audit = bool(enable_pre_finish_audit)
        self.enable_parallel_read_tools = resolve_parallel_read_flag(enable_parallel_read_tools)
        self.parallel_read_max_concurrency = resolve_max_concurrency(parallel_read_max_concurrency)
        self.parallel_max_images_per_turn = resolve_max_images_per_turn(parallel_max_images_per_turn)
        self._bootstrapper = bootstrapper
        self._shell_tool = shell_tool
        self._vision_tool = vision_tool
        self._skill_store = skill_store
        self._verifier = verifier
        self._gui_tool_factory = gui_tool_factory
        self._compactor = compactor

    @staticmethod
    def name() -> str:
        return "vnpt-track2-harness"

    def version(self) -> str:
        return "0.1.0"

    async def setup(self, environment: Any) -> None:
        return None

    def _resolve_llm_and_registry(self) -> tuple[Any, VNPTModelRegistry]:
        extra_env = getattr(self, "_extra_env", None) or {}

        def _env(key: str) -> str | None:
            val = extra_env.get(key)
            if val is None or val == "":
                val = os.environ.get(key)
            return val

        conn = getattr(self, "model_connection", None)
        models_csv = _env("VNPTAI_MODELS")
        default_model = (
            getattr(conn, "model_id", None)
            or getattr(self, "_parsed_model_name", None)
            or self.model_name
        )
        if self._llm_client is not None:
            reg = getattr(self._llm_client, "registry", None)
            if isinstance(reg, VNPTModelRegistry):
                return self._llm_client, reg
            try:
                reg = parse_vnpt_models(models_csv, default_model or "v-swift")
            except ValueError:
                reg = VNPTModelRegistry(flash="v-flash", swift="v-swift", pro="v-pro")
            return self._llm_client, reg

        base_url = (
            getattr(conn, "resolved_base_url", None)
            or getattr(conn, "execution_base_url", None)
            or getattr(self, "_base_url", None)
            or getattr(self, "base_url", None)
            or _env("VNPTAI_BASE_URL")
        )
        api_key = getattr(conn, "api_key", None) or _env("VNPTAI_API_KEY")
        if not api_key or not base_url:
            raise ValueError(
                "Missing VNPT API credentials: both api_key and base_url are required."
            )
        reg = parse_vnpt_models(models_csv, default_model)
        client = VNPTLLMClient(
            api_key=api_key,
            base_url=base_url,
            registry=reg,
            pacer=get_shared_vpro_pacer(),
            swift_pacer=get_shared_vswift_pacer(),
        )
        return client, reg

    async def run(self, instruction: str, environment: Any, context: Any) -> None:
        llm, registry = self._resolve_llm_and_registry()

        bootstrapper = self._bootstrapper or Bootstrapper()
        shell_tool = self._shell_tool or ShellTool()
        vision_tool = self._vision_tool or VisionTool()
        skill_store = self._skill_store or SkillStore()
        verifier = self._verifier or OutputVerifier()
        gui_factory = self._gui_tool_factory or (lambda mode: UnifiedGuiTool(mode=mode))  # type: ignore[arg-type]
        compactor = self._compactor or ContextCompactor()

        writer = TrajectoryWriter(
            self.logs_dir,
            agent_name=self.name(),
            agent_version=self.version(),
            model_name=registry.swift,
        )
        env = HarborEnvAdapter(environment)

        start_ts = time.monotonic()
        deadline = start_ts + self.time_budget_sec

        total_prompt_tokens = 0
        total_completion_tokens = 0
        total_cached_tokens = 0
        last_prompt_tokens = 0
        last_msg_count = 0
        steps_executed = 0
        finished = False
        finish_rejections = 0
        stop_reason: str | None = None
        pre_commit_hold_used = False
        pre_finish_audit_used = False
        wrapup_nudge_sent = False
        parallel_read_batches = 0
        parallel_read_calls = 0
        sequential_tool_calls = 0
        dedup_image_calls = 0
        deferred_image_calls = 0
        seen_image_keys: set[tuple[Any, ...]] = set()
        model_tier_counts: dict[str, int] = {"flash": 0, "swift": 0, "pro": 0}
        propagating_exc = False

        try:
            # Turn 0 environment snapshot (0 LLM tokens)
            try:
                bootstrap = await asyncio.wait_for(bootstrapper.inspect(env), timeout=20.0)
            except Exception:
                bootstrap = BootstrapInfo(
                    cwd="/app",
                    files_tree="",
                    has_session_cookie=False,
                    has_gui_token=False,
                    has_x11_display=False,
                    gui_mode="none",
                    reachable_services=(),
                    installed_tools={},
                    raw_summary="bootstrap unavailable",
                )

            safe_bootstrap = BootstrapInfo(
                cwd=bootstrap.cwd,
                files_tree=truncate_head_tail(bootstrap.files_tree, 4_000),
                has_session_cookie=bootstrap.has_session_cookie,
                has_gui_token=bootstrap.has_gui_token,
                has_x11_display=bootstrap.has_x11_display,
                gui_mode=bootstrap.gui_mode,
                reachable_services=bootstrap.reachable_services,
                installed_tools=bootstrap.installed_tools,
                raw_summary=truncate_head_tail(bootstrap.raw_summary, 3_000),
            )

            available_skills = skill_store.list_skills()
            tool_specs = [
                RUN_SHELL_SPEC,
                INSPECT_IMAGE_SPEC,
                build_load_skill_spec(available_skills),
                FINISH_TASK_SPEC,
            ]
            gui_tool: Any | None = None
            if safe_bootstrap.gui_mode in ("http", "x11"):
                tool_specs.append(GUI_ACTION_SPEC)
                gui_tool = gui_factory(safe_bootstrap.gui_mode)

            openai_tools = [spec.to_openai_tool() for spec in tool_specs]
            writer.agent_meta["tool_definitions"] = openai_tools

            user_prompt = build_initial_user_prompt(instruction, safe_bootstrap, available_skills)
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": BASE_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ]
            writer.record_step("system", BASE_SYSTEM_PROMPT)
            writer.record_step("user", user_prompt)

            async def _summarize_with_flash(turns_text: str) -> str:
                nonlocal total_prompt_tokens, total_completion_tokens, total_cached_tokens
                summary_timeout = min(45.0, max(5.0, (deadline - time.monotonic()) - 5.0))
                s_resp = await llm.chat_completion(
                    "flash",
                    [
                        {
                            "role": "system",
                            "content": (
                                "Tóm tắt ngắn gọn lịch sử các bước trước, giữ lại file, ID, "
                                "con số đã xác minh và lỗi còn tồn đọng."
                            ),
                        },
                        {"role": "user", "content": turns_text},
                    ],
                    enable_thinking=False,
                    max_tokens=1024,
                    timeout_sec=summary_timeout,
                    deadline_ts=deadline - 5.0,
                )
                model_tier_counts["flash"] = model_tier_counts.get("flash", 0) + 1
                s_usage = _extract_usage(s_resp)
                if s_usage is not None:
                    total_prompt_tokens += s_usage[0]
                    total_completion_tokens += s_usage[1]
                    total_cached_tokens += s_usage[2]
                return str(getattr(s_resp.choices[0].message, "content", "") or "")

            consecutive_errors = 0
            repeated_call_streak = 0
            last_call_sig: str | None = None
            repeated_turn_streak = 0
            last_turn_sig: tuple[str, ...] | None = None
            dedup_repeat_streak = 0
            shell_fail_streak = 0
            last_no_output_prefix: str | None = None
            last_finish_rejected = False
            gui_stuck_or_loop = False
            last_turn_had_gui_screenshot = False
            last_gui_action: str | None = None
            executed_mutations: list[str] = []
            executed_mutations_total = 0
            empty_nudges = 0
            force_pro_next = False
            sticky_pro_turns_left = 0
            sticky_pro_mode: str | None = None
            next_tool_choice: str = "auto"

            for step in range(1, self.max_steps + 1):
                remaining = deadline - time.monotonic()
                if remaining <= 15.0:
                    stop_reason = "time_budget"
                    break
                if (total_prompt_tokens + total_completion_tokens) >= self.token_budget_per_task:
                    stop_reason = "token_budget"
                    break

                messages = await compactor.compact_with_llm(
                    messages,
                    summarizer=_summarize_with_flash,
                    last_prompt_tokens=last_prompt_tokens,
                    last_msg_count=last_msg_count,
                )

                remaining = deadline - time.monotonic()
                if remaining <= 15.0:
                    stop_reason = "time_budget"
                    break

                tier, effort = select_turn_tier(
                    step=step,
                    consecutive_errors=consecutive_errors,
                    repeated_call_streak=max(
                        repeated_call_streak,
                        repeated_turn_streak,
                        dedup_repeat_streak,
                    ),
                    last_finish_rejected=last_finish_rejected,
                    gui_stuck_or_loop=gui_stuck_or_loop,
                    last_turn_had_gui_screenshot=last_turn_had_gui_screenshot,
                    last_gui_action=last_gui_action,
                )
                active_sticky_mode: str | None = None
                if sticky_pro_turns_left > 0:
                    tier, effort = "pro", "medium"
                    active_sticky_mode = sticky_pro_mode
                    sticky_pro_turns_left -= 1
                    if sticky_pro_turns_left == 0:
                        sticky_pro_mode = None
                    force_pro_next = False
                elif force_pro_next:
                    tier, effort = "pro", "medium"
                    force_pro_next = False

                tool_choice = next_tool_choice
                next_tool_choice = "auto"
                llm_timeout = min(60.0, max(5.0, remaining - 5.0))

                # Let exhausted INFRA_ERRORS (and mid-run timeouts > 15s left) bubble honestly
                try:
                    resp = await llm.chat_completion(
                        tier,
                        messages,
                        tools=openai_tools,
                        tool_choice=tool_choice,
                        enable_thinking=False,
                        reasoning_effort=effort,
                        timeout_sec=llm_timeout,
                        deadline_ts=deadline - 5.0,
                    )
                except (openai.APITimeoutError, TimeoutError):
                    if (deadline - time.monotonic()) <= 15.0:
                        stop_reason = "time_budget"
                        break
                    raise
                steps_executed = step
                model_tier_counts[tier] = model_tier_counts.get(tier, 0) + 1

                usage = _extract_usage(resp)
                step_metrics: dict[str, Any] | None = None
                if usage is not None:
                    total_prompt_tokens += usage[0]
                    total_completion_tokens += usage[1]
                    total_cached_tokens += usage[2]
                    last_prompt_tokens = usage[0]
                    last_msg_count = len(messages)
                    step_metrics = {
                        "prompt_tokens": usage[0],
                        "completion_tokens": usage[1],
                        "cached_tokens": usage[2],
                    }

                choice = resp.choices[0]
                msg = choice.message
                finish_reason = getattr(choice, "finish_reason", None)
                assistant_text = str(getattr(msg, "content", None) or "")
                reasoning_content = getattr(msg, "reasoning_content", None)
                raw_tool_calls = list(getattr(msg, "tool_calls", None) or [])

                if finish_reason == "length":
                    messages.append({"role": "assistant", "content": assistant_text})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "Phản hồi trước bị cắt do giới hạn độ dài (finish_reason=length). "
                                "Hãy viết script ngắn hơn hoặc ghi từng phần vào file thay vì in dài."
                            ),
                        }
                    )
                    consecutive_errors += 1
                    writer.record_step(
                        "agent",
                        assistant_text or "[truncated response]",
                        model_name=registry.for_tier(tier),
                        reasoning_effort=effort,
                        reasoning_content=reasoning_content,
                        metrics=step_metrics,
                        extra={"finish_reason": "length"},
                    )
                    continue

                if not raw_tool_calls:
                    messages.append({"role": "assistant", "content": assistant_text})
                    if empty_nudges == 0:
                        empty_nudges += 1
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "Bạn chưa gọi công cụ nào. Hãy thực thi bước tiếp theo bằng "
                                    "tool_calls hoặc gọi `finish_task` nếu đã hoàn thành."
                                ),
                            }
                        )
                        next_tool_choice = "auto"
                        writer.record_step(
                            "agent",
                            assistant_text,
                            model_name=registry.for_tier(tier),
                            reasoning_effort=effort,
                            reasoning_content=reasoning_content,
                            metrics=step_metrics,
                            extra={"empty_nudge": 1},
                        )
                        continue
                    if empty_nudges == 1:
                        empty_nudges += 1
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "Bắt buộc gọi một công cụ trong lượt này. "
                                    "Nếu đã hoàn tất nhiệm vụ, gọi `finish_task`."
                                ),
                            }
                        )
                        next_tool_choice = "required"
                        force_pro_next = True
                        writer.record_step(
                            "agent",
                            assistant_text,
                            model_name=registry.for_tier(tier),
                            reasoning_effort=effort,
                            reasoning_content=reasoning_content,
                            metrics=step_metrics,
                            extra={"empty_nudge": 2},
                        )
                        continue
                    writer.record_step(
                        "agent",
                        assistant_text,
                        model_name=registry.for_tier(tier),
                        reasoning_effort=effort,
                        reasoning_content=reasoning_content,
                        metrics=step_metrics,
                        extra={"stopped_reason": "empty_tool_calls"},
                    )
                    stop_reason = "empty_tool_calls"
                    break

                empty_nudges = 0

                parsed_calls: list[tuple[str, str, str, dict[str, Any] | None, str | None]] = []
                any_parse_error = False
                for idx, tc in enumerate(raw_tool_calls):
                    call_id = str(getattr(tc, "id", None) or f"call_{step}_{idx}")
                    fn_obj = getattr(tc, "function", None)
                    fn_name = str(getattr(fn_obj, "name", "") if fn_obj is not None else "")
                    raw_args = getattr(fn_obj, "arguments", "") if fn_obj is not None else ""
                    args_dict, parse_err = _parse_tool_call_args(raw_args)
                    raw_args_str = (
                        raw_args
                        if isinstance(raw_args, str)
                        else json.dumps(raw_args, ensure_ascii=False)
                    )
                    if parse_err is not None:
                        any_parse_error = True
                    parsed_calls.append((call_id, fn_name, raw_args_str, args_dict, parse_err))

                if any_parse_error:
                    openai_tool_calls = [
                        {
                            "id": cid,
                            "type": "function",
                            "function": {"name": fname, "arguments": rargs},
                        }
                        for cid, fname, rargs, _adict, _perr in parsed_calls
                    ]
                    atif_calls = [
                        {
                            "tool_call_id": cid,
                            "function_name": fname,
                            "arguments": adict
                            if adict is not None
                            else {"_raw": rargs, "_parse_error": perr},
                        }
                        for cid, fname, rargs, adict, perr in parsed_calls
                    ]
                    messages.append(
                        {
                            "role": "assistant",
                            "content": assistant_text or None,
                            "tool_calls": openai_tool_calls,
                        }
                    )
                    obs_results: list[dict[str, str]] = []
                    for cid, _fname, _rargs, _adict, perr in parsed_calls:
                        err_text = (
                            f"{perr}. Hãy chia nhỏ lệnh hoặc ghi script vào file thay vì truyền JSON quá dài."
                            if perr is not None
                            else "Skipped due to malformed JSON arguments in another tool call of this turn."
                        )
                        messages.append({"role": "tool", "tool_call_id": cid, "content": err_text})
                        obs_results.append({"source_call_id": cid, "content": err_text})

                    consecutive_errors += 1
                    writer.record_step(
                        "agent",
                        assistant_text or "[malformed tool arguments]",
                        model_name=registry.for_tier(tier),
                        reasoning_effort=effort,
                        reasoning_content=reasoning_content,
                        tool_calls=atif_calls,
                        observation_results=obs_results,
                        metrics=step_metrics,
                        extra={"parse_error": True},
                    )
                    continue

                # Execute tool calls (concurrently for contiguous read-only runs when enabled)
                turn_had_error = False
                turn_images: list[tuple[str, ImagePayload]] = []
                openai_tool_calls = []
                atif_calls = []
                tool_messages: list[dict[str, Any]] = []
                obs_results = []

                last_finish_rejected = False
                gui_stuck_or_loop = False
                last_turn_had_gui_screenshot = False
                last_gui_action = None
                pre_commit_held_this_turn = False
                pre_finish_held_this_turn = False
                turn_call_sigs: list[str] = []
                turn_had_dedup = False
                turn_ran_shell = False
                turn_had_shell_stall = False
                ran_shell_indices: set[int] = set()
                turn_items: list[ToolCallItem] = []

                for idx, (cid, fname, rargs, adict, _perr) in enumerate(parsed_calls):
                    args = adict or {}
                    call_sig = f"{fname}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                    turn_call_sigs.append(call_sig)
                    if call_sig == last_call_sig:
                        repeated_call_streak += 1
                    else:
                        repeated_call_streak = 0
                        last_call_sig = call_sig

                    openai_tool_calls.append(
                        {
                            "id": cid,
                            "type": "function",
                            "function": {"name": fname, "arguments": rargs},
                        }
                    )
                    atif_calls.append(
                        {
                            "tool_call_id": cid,
                            "function_name": fname,
                            "arguments": args,
                        }
                    )
                    turn_items.append(
                        ToolCallItem(call_id=cid, name=fname, arguments=args, index=idx)
                    )

                async def _execute_one_tool(item: ToolCallItem) -> ToolResult:
                    nonlocal finished, finish_rejections, last_finish_rejected
                    nonlocal gui_stuck_or_loop, last_turn_had_gui_screenshot, last_gui_action
                    nonlocal pre_commit_hold_used, pre_commit_held_this_turn
                    nonlocal pre_finish_audit_used, pre_finish_held_this_turn
                    nonlocal sticky_pro_turns_left, sticky_pro_mode

                    fname = item.name
                    args = item.arguments
                    if finished:
                        return ToolResult(
                            output="Skipped: task already finished after passing finish_task.",
                            is_error=False,
                        )

                    try:
                        if fname == "run_shell":
                            cmd_str = str(args.get("command", ""))
                            if pre_commit_held_this_turn and _is_external_http_mutation(cmd_str):
                                res = ToolResult(
                                    output="[PRE-COMMIT HOLD] External mutation held pending senior review.",
                                    is_error=False,
                                    metadata={"pre_commit_hold": True},
                                )
                            elif (
                                self.enable_pre_commit_hold
                                and not pre_commit_hold_used
                                and tier != "pro"
                                and _is_external_http_mutation(cmd_str)
                            ):
                                pre_commit_hold_used = True
                                pre_commit_held_this_turn = True
                                sticky_pro_turns_left = 2
                                sticky_pro_mode = "pre_commit"
                                res = ToolResult(
                                    output=(
                                        "[PRE-COMMIT HOLD] External state-changing request detected on "
                                        "v-swift. Next turns are routed to v-pro (medium): verify ALL "
                                        "task constraints, IDs, recipients, AND exact string/date/field/"
                                        "endpoint formats required by the task (e.g., YYYY-MM-DD, reason "
                                        "codes, exact endpoints). If already verified, execute the "
                                        "mutation immediately in this turn."
                                    ),
                                    is_error=False,
                                    metadata={"pre_commit_hold": True},
                                )
                            else:
                                raw_to = args.get("timeout_sec")
                                requested_to = 60 if raw_to is None else int(raw_to)
                                clamped_to = min(
                                    requested_to,
                                    max(5, int((deadline - time.monotonic()) - 5.0)),
                                )
                                res = await shell_tool.run(
                                    env,
                                    cmd_str,
                                    timeout_sec=clamped_to,
                                )
                                ran_shell_indices.add(item.index)
                        elif fname == "inspect_image":
                            res = await _call_vision_inspect(vision_tool, env, args)
                        elif fname == "gui_action":
                            if gui_tool is None:
                                res = ToolResult(
                                    output=(
                                        "Error: gui_action is unavailable in this environment "
                                        "(gui_mode='none')."
                                    ),
                                    is_error=True,
                                )
                            else:
                                raw_amount = args.get("amount")
                                amount = 3 if raw_amount is None else int(raw_amount)
                                raw_wait = args.get("wait_sec")
                                wait_sec = 0.5 if raw_wait is None else float(raw_wait)
                                res = await gui_tool.act(
                                    env,
                                    action=str(args.get("action", "")),
                                    x_norm=args.get("x_norm"),
                                    y_norm=args.get("y_norm"),
                                    text=args.get("text"),
                                    key=args.get("key"),
                                    direction=args.get("direction"),
                                    amount=amount,
                                    end_x_norm=args.get("end_x_norm"),
                                    end_y_norm=args.get("end_y_norm"),
                                    crop_box=_normalize_crop_box_arg(args.get("crop_box")),
                                    wait_sec=wait_sec,
                                )
                                if (
                                    res.metadata.get("screen_changed") is False
                                    or res.metadata.get("loop_detected") is True
                                ):
                                    gui_stuck_or_loop = True
                                if res.images:
                                    last_turn_had_gui_screenshot = True
                                    last_gui_action = str(args.get("action", "")).strip().lower() or None
                        elif fname == "load_skill":
                            res = skill_store.load_skill(str(args.get("name", "")))
                        elif fname == "finish_task":
                            if pre_commit_held_this_turn:
                                res = ToolResult(
                                    output=(
                                        "[PRE-COMMIT HOLD] Pending senior review of held mutation "
                                        "before finishing."
                                    ),
                                    is_error=False,
                                    metadata={"pre_commit_hold": True},
                                )
                            elif pre_finish_held_this_turn:
                                res = ToolResult(
                                    output="[PRE-FINISH AUDIT] Pending senior audit before finishing.",
                                    is_error=False,
                                    metadata={"pre_finish_audit": True},
                                )
                            elif turn_had_error:
                                res = ToolResult(
                                    output=(
                                        "Earlier tool in this turn failed; fix it before finishing."
                                    ),
                                    is_error=True,
                                )
                            else:
                                res = await _call_verify_outputs(
                                    verifier,
                                    env,
                                    str(args.get("summary", "")),
                                    instruction=instruction,
                                )
                                if not res.is_error:
                                    remaining_sec = deadline - time.monotonic()
                                    remaining_steps = self.max_steps - step
                                    total_tokens_now = total_prompt_tokens + total_completion_tokens
                                    if (
                                        self.enable_pre_finish_audit
                                        and not pre_finish_audit_used
                                        and tier != "pro"
                                        and step >= 4
                                        and remaining_sec > 120.0
                                        and remaining_steps >= 2
                                        and total_tokens_now < int(self.token_budget_per_task * 0.90)
                                    ):
                                        pre_finish_audit_used = True
                                        pre_finish_held_this_turn = True
                                        sticky_pro_turns_left = 3
                                        sticky_pro_mode = "pre_finish"
                                        if executed_mutations_total == 0:
                                            mutation_audit_note = (
                                                "\n[EXTERNAL MUTATIONS RECORDED: 0] No external HTTP "
                                                "POST/PUT/PATCH/DELETE mutation has succeeded yet — "
                                                "verify whether the task requires an external "
                                                "POST/submit/reply/close action before finishing."
                                            )
                                        else:
                                            recent_muts = "; ".join(
                                                f"({i}) {m}"
                                                for i, m in enumerate(executed_mutations, start=1)
                                            )
                                            mutation_audit_note = (
                                                f"\n[EXTERNAL MUTATIONS RECORDED: {executed_mutations_total} succeeded] "
                                                f"Recent: {recent_muts}. "
                                                "DO NOT duplicate or re-POST already-succeeded records "
                                                "(duplicate submission risks g=0); only fix missing "
                                                "items or local /app/output/ files."
                                            )
                                        res = ToolResult(
                                            output=(
                                                f"{res.output}\n\n[PRE-FINISH AUDIT] Basic checks passed "
                                                "on v-swift. Next turns (up to 3) are routed to v-pro "
                                                "(medium) — YOU own the full audit-fix-finish cycle "
                                                "(do NOT leave edits for later turns): if every number, "
                                                "rule, format, and external state is already verified, "
                                                "call `finish_task` immediately. Otherwise, run ONE "
                                                "Python verification script checking ALL required "
                                                "questions/fields/constraints against the task rules, "
                                                "overwrite /app/output/ directly with the corrected "
                                                "result, and call `finish_task` yourself."
                                                f"{mutation_audit_note}"
                                            ),
                                            is_error=False,
                                            metadata={**(res.metadata or {}), "pre_finish_audit": True},
                                        )
                                    else:
                                        finished = True
                                        sticky_pro_turns_left = 0
                                        sticky_pro_mode = None
                                else:
                                    finish_rejections += 1
                                    last_finish_rejected = True
                        else:
                            res = ToolResult(
                                output=f"Unknown tool: {fname!r}",
                                is_error=True,
                            )
                    except (ValueError, TypeError) as exc:
                        res = ToolResult(
                            output=f"Invalid arguments for {fname}: {exc}",
                            is_error=True,
                        )
                    return res

                def _record_tool_result(item: ToolCallItem, res: ToolResult) -> None:
                    nonlocal turn_had_error, turn_ran_shell, turn_had_dedup
                    nonlocal turn_had_shell_stall, last_no_output_prefix
                    nonlocal executed_mutations_total, executed_mutations
                    nonlocal sticky_pro_turns_left, sticky_pro_mode

                    if item.index in ran_shell_indices:
                        cmd_str = str(item.arguments.get("command", ""))
                        turn_ran_shell = True
                        if (
                            isinstance(res.metadata, dict)
                            and res.metadata.get("dedup_of_call") is not None
                        ):
                            turn_had_dedup = True
                        is_stall, last_no_output_prefix = _detect_shell_stall(
                            cmd_str,
                            res.output or "",
                            last_no_output_prefix,
                        )
                        if is_stall:
                            turn_had_shell_stall = True
                        mutation_succeeded = (
                            _is_external_http_mutation(cmd_str)
                            and not res.is_error
                            and not _HTTP_ERROR_OUT_RE.search(res.output or "")
                        )
                        if mutation_succeeded:
                            executed_mutations_total += 1
                            mut_summary = " ".join(cmd_str.split())
                            if len(mut_summary) > 120:
                                mut_summary = mut_summary[:117] + "..."
                            if mut_summary and mut_summary not in executed_mutations:
                                executed_mutations.append(mut_summary)
                                if len(executed_mutations) > 10:
                                    executed_mutations = executed_mutations[-10:]
                        if active_sticky_mode == "pre_commit" and mutation_succeeded:
                            sticky_pro_turns_left = 0
                            sticky_pro_mode = None

                    if res.is_error:
                        turn_had_error = True
                    for img in res.images:
                        label = f"{item.name}: {img.source_ref}" if img.source_ref else item.name
                        turn_images.append((label, img))

                    tool_messages.append(
                        {"role": "tool", "tool_call_id": item.call_id, "content": res.output}
                    )
                    obs_results.append({"source_call_id": item.call_id, "content": res.output})

                batch_outcome = await execute_tool_calls_batch(
                    turn_items,
                    _execute_one_tool,
                    enabled=self.enable_parallel_read_tools,
                    max_concurrency=self.parallel_read_max_concurrency,
                    on_result=_record_tool_result,
                    seen_image_keys=seen_image_keys,
                    max_images_per_turn=self.parallel_max_images_per_turn,
                )
                parallel_read_batches += batch_outcome.stats.parallel_batches
                parallel_read_calls += batch_outcome.stats.parallel_calls
                sequential_tool_calls += batch_outcome.stats.sequential_calls
                dedup_image_calls += batch_outcome.stats.dedup_image_calls
                deferred_image_calls += batch_outcome.stats.deferred_image_calls

                turn_sig = tuple(turn_call_sigs)
                if turn_sig and turn_sig == last_turn_sig:
                    repeated_turn_streak += 1
                else:
                    repeated_turn_streak = 0
                    last_turn_sig = turn_sig if turn_sig else None

                dedup_repeat_streak = dedup_repeat_streak + 1 if turn_had_dedup else 0

                if turn_had_shell_stall:
                    shell_fail_streak += 1
                elif turn_ran_shell:
                    shell_fail_streak = 0

                if (
                    turn_had_shell_stall
                    and shell_fail_streak >= 3
                    and not finished
                    and tool_messages
                ):
                    force_pro_next = True
                    strategy_note = (
                        "\n[STRATEGY SWITCH] Repeated shell stall/blind-probing detected "
                        f"(streak={shell_fail_streak}). Stop repeating blind probes or "
                        "empty commands — inspect actual HTML `<form>`/`<a href>` endpoints, "
                        "read saved output files, or switch to `gui_action` if available."
                    )
                    tool_messages[-1]["content"] = (
                        str(tool_messages[-1].get("content", "")) + strategy_note
                    )
                    if obs_results:
                        obs_results[-1]["content"] = (
                            str(obs_results[-1].get("content", "")) + strategy_note
                        )

                if (
                    sticky_pro_turns_left == 1
                    and sticky_pro_mode in ("pre_commit", "pre_finish")
                    and not finished
                    and tool_messages
                ):
                    if sticky_pro_mode == "pre_commit":
                        final_turn_note = (
                            "\n[PRE-COMMIT FINAL TURN] Review complete — verify exact "
                            "string/date/field formats from the task instruction and execute "
                            "the mutation in this turn (or skip if not needed)."
                        )
                    else:
                        final_turn_note = (
                            "\n[PRE-FINISH FINAL TURN] Audit complete — write any remaining "
                            "fixes to /app/output/ (or execute final required actions) and "
                            "call `finish_task` in this turn."
                        )
                    tool_messages[-1]["content"] = (
                        str(tool_messages[-1].get("content", "")) + final_turn_note
                    )
                    if obs_results:
                        obs_results[-1]["content"] = (
                            str(obs_results[-1].get("content", "")) + final_turn_note
                        )

                consecutive_errors = consecutive_errors + 1 if turn_had_error else 0

                # Multimodal ordering: assistant(tool_calls) -> ALL role="tool" -> ONE role="user" images
                messages.append(
                    {
                        "role": "assistant",
                        "content": assistant_text or None,
                        "tool_calls": openai_tool_calls,
                    }
                )
                messages.extend(tool_messages)
                if turn_images:
                    img_parts: list[dict[str, Any]] = []
                    for label, img in turn_images:
                        img_parts.append({"type": "text", "text": f"[Image from {label}]"})
                        img_parts.append(
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:{img.media_type};base64,{img.base64_data}"
                                },
                            }
                        )
                    messages.append({"role": "user", "content": img_parts})

                if (
                    not finished
                    and finish_rejections < self.max_finish_rejections
                    and step < self.max_steps
                    and not wrapup_nudge_sent
                ):
                    elapsed_sec = time.monotonic() - start_ts
                    total_tokens_now = total_prompt_tokens + total_completion_tokens
                    steps_left = self.max_steps - step
                    if (
                        steps_left <= 6
                        or elapsed_sec >= (self.time_budget_sec - 120.0)
                        or total_tokens_now >= int(self.token_budget_per_task * 0.80)
                    ):
                        wrapup_nudge_sent = True
                        nudge_text = (
                            f"[BUDGET WARNING] Còn {steps_left} bước, "
                            f"{max(0, int(deadline - time.monotonic()))}s, "
                            f"{total_tokens_now:,}/{self.token_budget_per_task:,} tokens. "
                            "Hãy ngừng khám phá, hoàn tất kiểm tra bắt buộc, ghi đầy đủ "
                            "/app/output/ và gọi `finish_task` ngay."
                        )
                        if messages and messages[-1].get("role") == "user":
                            last_content = messages[-1].get("content")
                            if isinstance(last_content, list):
                                last_content.append({"type": "text", "text": nudge_text})
                            else:
                                messages[-1]["content"] = (
                                    f"{last_content}\n\n{nudge_text}"
                                    if last_content
                                    else nudge_text
                                )
                        else:
                            messages.append({"role": "user", "content": nudge_text})

                writer.record_step(
                    "agent",
                    assistant_text,
                    model_name=registry.for_tier(tier),
                    reasoning_effort=effort,
                    reasoning_content=reasoning_content,
                    tool_calls=atif_calls,
                    observation_results=obs_results,
                    metrics=step_metrics,
                )

                if finished:
                    stop_reason = "finished"
                    break
                if finish_rejections >= self.max_finish_rejections:
                    stop_reason = "max_finish_rejections"
                    break
            if stop_reason is None:
                stop_reason = "max_steps"
        except BaseException:
            propagating_exc = True
            raise
        finally:
            duration_sec = round(time.monotonic() - start_ts, 3)
            run_meta = {
                "steps": steps_executed,
                "finished": finished,
                "finish_rejections": finish_rejections,
                "duration_sec": duration_sec,
                "model_tier_counts": dict(model_tier_counts),
                "stop_reason": stop_reason,
                "pre_commit_hold_used": pre_commit_hold_used,
                "pre_finish_audit_used": pre_finish_audit_used,
                "wrapup_nudge_sent": wrapup_nudge_sent,
                "parallel_read_batches": parallel_read_batches,
                "parallel_read_calls": parallel_read_calls,
                "sequential_tool_calls": sequential_tool_calls,
                "dedup_image_calls": dedup_image_calls,
                "deferred_image_calls": deferred_image_calls,
            }
            if context is not None:
                if hasattr(context, "n_input_tokens"):
                    context.n_input_tokens = total_prompt_tokens
                if hasattr(context, "n_output_tokens"):
                    context.n_output_tokens = total_completion_tokens
                if hasattr(context, "n_cache_tokens"):
                    context.n_cache_tokens = total_cached_tokens
                if hasattr(context, "metadata"):
                    existing = getattr(context, "metadata")
                    if isinstance(existing, dict):
                        existing.update(run_meta)
                    else:
                        context.metadata = dict(run_meta)

            try:
                if not writer.steps:
                    writer.record_step("system", "Run exited before Turn 0 completed.")
                writer.set_final_metrics(
                    total_prompt_tokens=total_prompt_tokens,
                    total_completion_tokens=total_completion_tokens,
                    total_cached_tokens=total_cached_tokens,
                    extra=run_meta,
                )
                writer.flush()
            except Exception:
                if not propagating_exc:
                    raise
