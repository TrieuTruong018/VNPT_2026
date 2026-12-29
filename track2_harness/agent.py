"""Harbor BaseAgent entrypoint for the VNPT AI Hackathon 2026 Track 2 harness.

Owner: Lac Anh Doan Tran (Lead) — branch: feat/core-loop
Kết nối các module độc lập của 5 thành viên qua `track2_harness/protocols.py`.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import inspect
import json
import os
import pathlib
import re
import shlex
import time
import urllib.parse
from collections.abc import Callable
from typing import Any

import openai

from track2_harness.compactor import (
    ContextCompactor,
    PinnedFactTracker,
    _parse_piped_pdftotext_stdout_target,
    estimate_messages_tokens,
)
from track2_harness.critic_gate import env_flag, evaluate_fresh_critic_gate, run_fresh_critic
from track2_harness.fact_compactor import SUMMARY_SYSTEM_PROMPT, FactCompactor
from track2_harness.llm_client import (
    ROUND2_SURVIVE_ERRORS_ENV_VAR,
    Round2TransientExhaustedError,
    VNPTLLMClient,
    VNPTModelRegistry,
    get_shared_vpro_pacer,
    get_shared_vswift_pacer,
    is_round2_survive_errors_enabled,
    is_round2_transient_error,
    parse_vnpt_models,
)
from track2_harness.offline_packages import provision_offline_openpyxl
from track2_harness.page_reader import PageReader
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
from track2_harness.tools.gui import (
    UnifiedGuiTool,
    build_gui_action_spec,
    detect_gui_only_shell_violation,
    format_gui_only_block_message,
)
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
_SAVED_SHELL_PATH_RE = re.compile(r"/tmp/run_shell_[^\s\]|,;'\"]+")
_MUTATION_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_CURL_MUTATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<!\S)-X\s*(?i:POST|PUT|PATCH|DELETE)\b"),
    re.compile(r"--request(?:=|\s+)(?i:POST|PUT|PATCH|DELETE)\b"),
    re.compile(r"(?<!\S)(?:-d|--data|--data-raw|--data-binary|--data-urlencode|-F|--form)(?:=|\s|$)"),
)
_HTTP_MUTATION_PATTERNS: tuple[re.Pattern[str], ...] = _CURL_MUTATION_PATTERNS + (
    re.compile(
        r"urllib\.request\.Request\([^)]*(?:data\s*=|method\s*=\s*['\"](?i:POST|PUT|PATCH|DELETE)['\"])",
        re.DOTALL,
    ),
    re.compile(r"\.urlopen\([^,]+,\s*data\s*=", re.DOTALL),
    re.compile(r"\b(?:requests|httpx)\.(?:post|put|patch|delete)\s*\(", re.IGNORECASE),
    re.compile(r"\bmethod\s*=\s*['\"](?i:POST|PUT|PATCH|DELETE)['\"]"),
    re.compile(r"\.request\(\s*['\"](?i:POST|PUT|PATCH|DELETE)['\"]"),
)
_HEREDOC_START_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_EXEC_CMD_RE = re.compile(r"(?:^|[;&|(\n]\s*)(?:env\s+\S+=\S+\s+)*(?:python3?|bash|sh|curl|wget)\b")
_PYTHON_HEREDOC_HEADER_RE = re.compile(
    r"(?:^|[;&|(\n]\s*)(?:env\s+\S+=\S+\s+)*python3?\b[^\n]*<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1"
)
_PYTHON_DASH_C_RE = re.compile(
    r"\bpython3?\s+-c\s+(?:\"((?:\\.|[^\"\\])*)\"|'([^']*)')",
    re.DOTALL,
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
_FAST_GUI_ACTIONS = frozenset({"scroll", "type_text", "wait"})
_CURL_DATA_FLAGS = frozenset(
    {
        "-d",
        "--data",
        "--data-raw",
        "--data-binary",
        "--data-urlencode",
        "--data-ascii",
        "-F",
        "--form",
        "--form-string",
        "--json",
    }
)
_CURL_SAFE_BOOL_FLAGS = frozenset(
    {
        "-s",
        "-S",
        "-i",
        "-I",
        "-L",
        "-k",
        "-v",
        "-f",
        "-sS",
        "-si",
        "-sSL",
        "-fsSL",
        "--compressed",
        "--silent",
        "--show-error",
        "--location",
        "--include",
        "--fail",
    }
)
_CURL_SAFE_VALUE_FLAGS = frozenset(
    {
        "-H",
        "--header",
        "-b",
        "--cookie",
        "-c",
        "--cookie-jar",
        "-u",
        "--user",
        "-o",
        "--output",
        "-w",
        "--write-out",
        "-m",
        "--max-time",
        "--connect-timeout",
    }
)
_CURL_REJECT_FLAGS = frozenset({"-T", "--upload-file", "-K", "--config", "--next", ":"})
_CURL_GET_AUTH_FLAGS = frozenset({"-b", "--cookie", "-u", "--user", "-H", "--header"})
_PDFTOTEXT_VALUE_FLAGS = frozenset({"-f", "-l", "-r", "-x", "-y", "-W", "-H", "-enc", "-eol", "-opw", "-upw"})


def _scan_heredocs(command: str) -> tuple[str, list[str]]:
    """Split a shell command into (text_outside_heredocs, list_of_python_heredoc_bodies)."""
    lines = command.splitlines()
    outside_lines: list[str] = []
    python_bodies: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        outside_lines.append(line)
        m = _HEREDOC_START_RE.search(line)
        if not m:
            i += 1
            continue
        delim = m.group(2)
        is_python_hd = bool(_PYTHON_HEREDOC_HEADER_RE.search(line))
        body_lines: list[str] = []
        i += 1
        while i < len(lines) and lines[i].strip() != delim:
            body_lines.append(lines[i])
            i += 1
        if is_python_hd:
            python_bodies.append("\n".join(body_lines))
        i += 1
    return "\n".join(outside_lines), python_bodies


def _is_mutation_method_expr(node: ast.AST | None) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.strip().upper() in _MUTATION_METHODS
    return False


def _is_non_none_expr(node: ast.AST | None) -> bool:
    if node is None:
        return False
    return not (isinstance(node, ast.Constant) and node.value is None)


def _call_is_http_mutation(call: ast.Call) -> bool:
    func = call.func
    attr_name = func.attr.lower() if isinstance(func, ast.Attribute) else ""
    base_name = ""
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        base_name = func.value.id.lower()
    func_name = func.id.lower() if isinstance(func, ast.Name) else ""

    # requests.post/put/patch/delete or httpx.post/put/patch/delete
    if base_name in ("requests", "httpx") and attr_name in ("post", "put", "patch", "delete"):
        return True

    # urllib.request.Request(..., data=..., method='POST'...) or Request(...)
    if attr_name == "request" or func_name == "request":
        if call.args and _is_mutation_method_expr(call.args[0]):
            return True
        if len(call.args) >= 2 and _is_non_none_expr(call.args[1]):
            return True
        for kw in call.keywords:
            if kw.arg == "data" and _is_non_none_expr(kw.value):
                return True
            if kw.arg == "method" and _is_mutation_method_expr(kw.value):
                return True
        return False

    # urlopen(url, data=...)
    if attr_name == "urlopen" or func_name == "urlopen":
        if len(call.args) >= 2 and _is_non_none_expr(call.args[1]):
            return True
        for kw in call.keywords:
            if kw.arg == "data" and _is_non_none_expr(kw.value):
                return True
        return False

    # Generic method='POST'/'PUT'/'PATCH'/'DELETE' keyword
    for kw in call.keywords:
        if kw.arg == "method" and _is_mutation_method_expr(kw.value):
            return True

    return False


def _python_source_has_reachable_mutation(src: str) -> bool | None:
    """Return True if reachable AST performs HTTP mutation, False if safe, None on SyntaxError."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None

    funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    queue: list[ast.AST] = []
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs[stmt.name] = stmt
            # Default argument expressions & decorators execute at definition time
            for expr in stmt.decorator_list:
                queue.append(expr)
            for expr in stmt.args.defaults:
                queue.append(expr)
            for expr in stmt.args.kw_defaults:
                if expr is not None:
                    queue.append(expr)
        else:
            queue.append(stmt)

    visited_funcs: set[str] = set()
    while queue:
        node = queue.pop(0)
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call):
                if _call_is_http_mutation(sub):
                    return True
                if isinstance(sub.func, ast.Name) and sub.func.id in funcs:
                    fname = sub.func.id
                    if fname not in visited_funcs:
                        visited_funcs.add(fname)
                        queue.extend(funcs[fname].body)
            elif (
                isinstance(sub, ast.Name)
                and isinstance(sub.ctx, ast.Load)
                and sub.id in funcs
                and sub.id not in visited_funcs
            ):
                visited_funcs.add(sub.id)
                queue.extend(funcs[sub.id].body)
    return False


def _unescape_double_quoted_sh(raw: str) -> str:
    return (
        raw.replace('\\"', '"')
        .replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace("\\\\", "\\")
    )


def _is_external_http_mutation(command: str) -> bool:
    """Return True if `command` issues an HTTP write/mutation to a non-GUI `*.local` service."""
    if not command:
        return False
    hosts = [h.lower() for h in _LOCAL_HOST_RE.findall(command)]
    external_hosts = [h for h in hosts if h != "gui"]
    if not external_hosts:
        return False

    outside_heredocs, py_heredoc_bodies = _scan_heredocs(command)
    # File-write-only heredocs (e.g. `cat > foo.py <<'EOF' ... EOF` / `tee foo.py <<'EOF'`)
    # with no execution command outside heredoc bodies never issue an HTTP mutation.
    if not _EXEC_CMD_RE.search(outside_heredocs):
        return False

    # Check direct shell mutation commands (curl/wget) outside python inline code.
    shell_minus_inline = _PYTHON_DASH_C_RE.sub(" ", outside_heredocs)
    if any(pat.search(shell_minus_inline) for pat in _CURL_MUTATION_PATTERNS):
        return True

    # Collect inline Python scripts (heredoc + `python3 -c "..."`)
    inline_scripts: list[str] = list(py_heredoc_bodies)
    for m in _PYTHON_DASH_C_RE.finditer(outside_heredocs):
        if m.group(1) is not None:
            inline_scripts.append(_unescape_double_quoted_sh(m.group(1)))
        elif m.group(2) is not None:
            inline_scripts.append(m.group(2))

    if inline_scripts:
        for script in inline_scripts:
            ast_result = _python_source_has_reachable_mutation(script)
            if ast_result is True:
                return True
            if ast_result is None and any(pat.search(script) for pat in _HTTP_MUTATION_PATTERNS):
                return True
        # Also catch file-write heredoc immediately followed by `python3 /path.py`
        if not py_heredoc_bodies and re.search(r"\b(?:cat|tee)\b", outside_heredocs) and re.search(
            r"\bpython3?\s+(?!-c\b)(?!-\s*<<)\S+", outside_heredocs
        ):
            return any(pat.search(command) for pat in _HTTP_MUTATION_PATTERNS)
        return False

    return any(pat.search(command) for pat in _HTTP_MUTATION_PATTERNS)


def _strip_shell_env_prefix(tokens: list[str]) -> list[str]:
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "env":
            i += 1
            continue
        if "=" in tok and not tok.startswith("-") and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            i += 1
            continue
        break
    return tokens[i:]


def _normalize_payload_part(val: str) -> str:
    s = (val or "").strip()
    if s.startswith(("{", "[")):
        try:
            obj = json.loads(s)
            return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        except (json.JSONDecodeError, TypeError):
            pass
    return s


def _compute_mutation_fingerprint(command: str) -> str | None:
    """Conservatively compute `(method, host, path, normalized_payload)` fingerprint for a single curl mutation.

    Returns `None` whenever the command is chained, scripted, dynamic, or ambiguous so distinct
    requests are never falsely blocked.
    """
    cmd = (command or "").strip()
    if not cmd or "\n" in cmd or "&&" in cmd or "||" in cmd or ";" in cmd or "|" in cmd:
        return None
    try:
        tokens = shlex.split(cmd)
    except ValueError:
        return None
    tokens = _strip_shell_env_prefix(tokens)
    if not tokens or os.path.basename(tokens[0]).lower() != "curl":
        return None

    method: str | None = None
    data_parts: list[str] = []
    urls: list[str] = []
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if "$" in tok or "`" in tok:
            return None
        if tok in _CURL_REJECT_FLAGS or tok.startswith(("-T", "--upload-file=", "-K", "--config=")):
            return None
        if tok in ("-X", "--request") and i + 1 < len(tokens):
            val = tokens[i + 1]
            if "$" in val or "`" in val:
                return None
            method = val.strip().upper()
            i += 2
            continue
        if tok.startswith("--request="):
            method = tok.split("=", 1)[1].strip().upper()
            i += 1
            continue
        if tok.startswith("-X") and len(tok) > 2:
            method = tok[2:].strip().upper()
            i += 1
            continue
        if tok in _CURL_DATA_FLAGS and i + 1 < len(tokens):
            val = tokens[i + 1]
            if "$" in val or "`" in val or val.startswith("@"):
                return None
            data_parts.append(f"{tok}={_normalize_payload_part(val)}")
            i += 2
            continue
        matched_eq = False
        for flag in _CURL_DATA_FLAGS:
            if tok.startswith(flag + "="):
                val = tok.split("=", 1)[1]
                if "$" in val or "`" in val or val.startswith("@"):
                    return None
                data_parts.append(f"{flag}={_normalize_payload_part(val)}")
                matched_eq = True
                break
        if matched_eq:
            i += 1
            continue
        if tok.startswith(("-d", "-F")) and len(tok) > 2:
            flag = tok[:2]
            val = tok[2:]
            if "$" in val or "`" in val or val.startswith("@"):
                return None
            data_parts.append(f"{flag}={_normalize_payload_part(val)}")
            i += 1
            continue
        if tok in _CURL_SAFE_VALUE_FLAGS and i + 1 < len(tokens):
            val = tokens[i + 1]
            if "$" in val or "`" in val:
                return None
            i += 2
            continue
        if any(tok.startswith(f + "=") for f in _CURL_SAFE_VALUE_FLAGS if f.startswith("--")):
            i += 1
            continue
        if tok in _CURL_SAFE_BOOL_FLAGS:
            i += 1
            continue
        if tok.startswith(("http://", "https://")):
            urls.append(tok)
            i += 1
            continue
        if tok.startswith("-"):
            return None
        return None

    if len(urls) != 1:
        return None
    if method is None:
        method = "POST" if data_parts else None
    if method not in _MUTATION_METHODS:
        return None

    parsed = urllib.parse.urlsplit(urls[0])
    host = parsed.netloc.lower()
    if not host or host.startswith("gui.") or not host.split(":")[0].endswith(".local"):
        return None
    path = (parsed.path or "/").rstrip("/") or "/"
    if parsed.query:
        q_items = sorted(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
        path = f"{path}?{urllib.parse.urlencode(q_items)}"
    payload_str = "&".join(sorted(data_parts))
    payload_hash = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()[:16]
    return f"{method}|{host}|{path}|{payload_hash}"


def _extract_single_pdftotext_target(command: str) -> str | None:
    """Return PDF path iff `command` is a standalone `pdftotext <path>` (or safe stdout pipe)."""
    cmd = (command or "").strip()
    if not cmd or any(sep in cmd for sep in ("&&", "||", ";", "\n")) or "python" in cmd.lower():
        return None
    if "|" in cmd:
        target, _is_wc = _parse_piped_pdftotext_stdout_target(cmd)
        return target
    try:
        tokens = shlex.split(cmd)
    except ValueError:
        return None
    tokens = _strip_shell_env_prefix(tokens)
    if not tokens or os.path.basename(tokens[0]).lower() != "pdftotext":
        return None
    pos_args: list[str] = []
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in _PDFTOTEXT_VALUE_FLAGS and i + 1 < len(tokens):
            i += 2
            continue
        if tok.startswith("-") and tok != "-":
            i += 1
            continue
        pos_args.append(tok)
        i += 1
    if not pos_args:
        return None
    target = pos_args[0].strip()
    if target.lower().endswith(".pdf"):
        return target
    return None


def _extract_single_curl_get_url(command: str) -> str | None:
    """Return URL iff `command` is a single GET `curl` targeting exactly 1 URL."""
    cmd = (command or "").strip()
    if not cmd or any(sep in cmd for sep in ("&&", ";", "|", "\n")):
        return None
    if _is_external_http_mutation(cmd):
        return None
    try:
        tokens = shlex.split(cmd)
    except ValueError:
        return None
    tokens = _strip_shell_env_prefix(tokens)
    if not tokens or os.path.basename(tokens[0]).lower() != "curl":
        return None
    urls: list[str] = []
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in _CURL_GET_AUTH_FLAGS or any(
            tok.startswith(f + "=") for f in ("--cookie", "--user", "--header")
        ) or tok.startswith(("-b", "-u", "-H")):
            return None
        if tok in ("-X", "--request") and i + 1 < len(tokens):
            if tokens[i + 1].strip().upper() != "GET":
                return None
            i += 2
            continue
        if tok.startswith("--request="):
            if tok.split("=", 1)[1].strip().upper() != "GET":
                return None
            i += 1
            continue
        if tok in _CURL_DATA_FLAGS or any(tok.startswith(f + "=") for f in _CURL_DATA_FLAGS):
            return None
        if tok.startswith(("-d", "-F", "-T")) and len(tok) > 2:
            return None
        if tok in ("-c", "--cookie-jar", "-o", "--output", "-w", "--write-out", "-m", "--max-time", "--connect-timeout") and i + 1 < len(tokens):
            i += 2
            continue
        if tok.startswith(("http://", "https://")):
            urls.append(tok)
        i += 1
    return urls[0] if len(urls) == 1 else None


def _extract_saved_shell_path(output: str, metadata: dict[str, Any] | None = None) -> str | None:
    if isinstance(metadata, dict):
        for key in ("saved_path", "full_output_path", "output_path"):
            val = metadata.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    match = _SAVED_SHELL_PATH_RE.search(output or "")
    if match:
        return match.group(0).rstrip(").:")
    return None


async def _offload_large_shell_output(
    llm: Any,
    raw_output: str,
    saved_path: str | None,
    *,
    deadline: float,
) -> tuple[str | None, int, int, int, bool]:
    """Compress oversized `run_shell` output via `v-flash`.

    Returns `(formatted_digest_or_none, prompt_tokens, completion_tokens, cached_tokens, called)`.
    Fails open on timeout, `openai.APIError` (including `RateLimitError`,
    `InternalServerError`, `APIConnectionError`), or `ValueError` so a failed
    optional offload never clobbers an already-succeeded `run_shell` result.
    """
    sample = truncate_head_tail(raw_output, 24_000)
    timeout_sec = min(20.0, max(5.0, (deadline - time.monotonic()) - 15.0))
    try:
        resp = await llm.chat_completion(
            "flash",
            [
                {
                    "role": "system",
                    "content": (
                        "Summarize this verbose shell output into a concise 300-500 token "
                        "bullet or JSON digest. Preserve ALL key IDs, numbers, table headers, "
                        "HTML form actions/methods/field names, pagination totals, file paths, "
                        "and error messages verbatim. No preamble."
                    ),
                },
                {"role": "user", "content": sample},
            ],
            enable_thinking=False,
            max_tokens=512,
            timeout_sec=timeout_sec,
            deadline_ts=deadline - 10.0,
        )
    except (
        TimeoutError,
        openai.APITimeoutError,
        openai.APIError,
        Round2TransientExhaustedError,
        ValueError,
    ):
        return None, 0, 0, 0, True

    usage = _extract_usage(resp)
    pt, ct, cached = usage if usage is not None else (0, 0, 0)
    digest = str(getattr(resp.choices[0].message, "content", None) or "").strip()
    if not digest:
        return None, pt, ct, cached, True
    loc = saved_path or "disk"
    formatted = f"[v-flash digest | full output saved at {loc} ({len(raw_output)} chars)]\n{digest}"
    return formatted, pt, ct, cached, True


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
    last_gui_screen_diff_pct: float | None = None,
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
        if norm_action == "scroll" and (
            last_gui_screen_diff_pct is not None and float(last_gui_screen_diff_pct) >= 15.0
        ):
            return ("pro", None)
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


async def _call_gui_act(
    gui_tool: Any,
    env: Any,
    args: dict[str, Any],
) -> ToolResult:
    """Forward `gui_action` args, passing `actions` only when supported by the tool signature."""
    raw_action = str(args.get("action", ""))
    raw_amount = args.get("amount")
    raw_wait = args.get("wait_sec")
    kwargs: dict[str, Any] = {
        "action": raw_action,
        "x_norm": args.get("x_norm"),
        "y_norm": args.get("y_norm"),
        "text": args.get("text"),
        "key": args.get("key"),
        "direction": args.get("direction"),
        "amount": 3 if raw_amount is None else int(raw_amount),
        "end_x_norm": args.get("end_x_norm"),
        "end_y_norm": args.get("end_y_norm"),
        "crop_box": _normalize_crop_box_arg(args.get("crop_box")),
        "wait_sec": 0.5 if raw_wait is None else float(raw_wait),
    }
    if raw_action == "batch" or "actions" in args or ("enhance" in args and args.get("enhance") is not None):
        sig_params = inspect.signature(gui_tool.act).parameters
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
        if (raw_action == "batch" or "actions" in args) and (accepts_var_kw or "actions" in sig_params):
            kwargs["actions"] = args.get("actions")
        if args.get("enhance") is not None and (accepts_var_kw or "enhance" in sig_params):
            kwargs["enhance"] = args.get("enhance")
    return await gui_tool.act(env, **kwargs)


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
        enable_fresh_critic: bool | None = None,
        enable_conditional_critic_gate: bool | None = None,
        enable_offline_openpyxl: bool | None = None,
        enable_gui_batching: bool = True,
        enable_gui_oscillation_escalation: bool = True,
        enable_gui_only_shell_guard: bool = True,
        enable_parallel_read_tools: bool | None = None,
        parallel_read_max_concurrency: int | None = None,
        parallel_max_images_per_turn: int | None = None,
        enable_pinned_facts: bool = True,
        enable_fact_compactor: bool = True,
        enable_speculative_prefetch: bool = True,
        enable_scan_reader: bool = True,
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
        self.enable_fresh_critic = (
            env_flag("VNPT_ENABLE_FRESH_CRITIC", True)
            if enable_fresh_critic is None
            else bool(enable_fresh_critic)
        )
        self.enable_conditional_critic_gate = (
            env_flag("VNPT_ENABLE_CONDITIONAL_CRITIC_GATE", True)
            if enable_conditional_critic_gate is None
            else bool(enable_conditional_critic_gate)
        )
        self.enable_offline_openpyxl = (
            env_flag("VNPT_ENABLE_OFFLINE_OPENPYXL", True)
            if enable_offline_openpyxl is None
            else bool(enable_offline_openpyxl)
        )
        self.enable_gui_batching = bool(enable_gui_batching)
        self.enable_gui_oscillation_escalation = bool(enable_gui_oscillation_escalation)
        self.enable_gui_only_shell_guard = bool(enable_gui_only_shell_guard)
        self.enable_parallel_read_tools = resolve_parallel_read_flag(enable_parallel_read_tools)
        self.parallel_read_max_concurrency = resolve_max_concurrency(parallel_read_max_concurrency)
        self.parallel_max_images_per_turn = resolve_max_images_per_turn(parallel_max_images_per_turn)
        self.enable_pinned_facts = bool(enable_pinned_facts)
        self.enable_fact_compactor = bool(enable_fact_compactor)
        self.enable_speculative_prefetch = bool(enable_speculative_prefetch)
        self.enable_scan_reader = bool(enable_scan_reader)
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
            round2_survive_errors=is_round2_survive_errors_enabled(
                env={ROUND2_SURVIVE_ERRORS_ENV_VAR: _env(ROUND2_SURVIVE_ERRORS_ENV_VAR) or ""}
            ),
        )
        return client, reg

    async def run(self, instruction: str, environment: Any, context: Any) -> None:
        llm, registry = self._resolve_llm_and_registry()
        llm_round2_flag = getattr(llm, "round2_survive_errors", None)
        if llm_round2_flag is not None:
            round2_survive = bool(llm_round2_flag)
        else:
            round2_survive = is_round2_survive_errors_enabled(
                env={
                    ROUND2_SURVIVE_ERRORS_ENV_VAR: (
                        (getattr(self, "_extra_env", None) or {}).get(
                            ROUND2_SURVIVE_ERRORS_ENV_VAR
                        )
                        or os.environ.get(ROUND2_SURVIVE_ERRORS_ENV_VAR)
                        or ""
                    )
                }
            )

        bootstrapper = self._bootstrapper or Bootstrapper(
            instruction=instruction,
            enable_speculative_prefetch=self.enable_speculative_prefetch,
            enable_scan_reader=self.enable_scan_reader,
        )
        shell_tool = self._shell_tool or ShellTool()
        vision_tool = self._vision_tool or VisionTool()
        skill_store = self._skill_store or SkillStore()
        verifier = self._verifier or OutputVerifier()
        gui_factory = self._gui_tool_factory or (
            lambda mode: UnifiedGuiTool(mode=mode, enable_batching=self.enable_gui_batching)  # type: ignore[arg-type]
        )
        compactor = self._compactor or (
            FactCompactor(token_budget=self.token_budget_per_task, enable_pinned_facts=self.enable_pinned_facts)
            if self.enable_fact_compactor
            else ContextCompactor(enable_pinned_facts=self.enable_pinned_facts)
        )
        pinned_tracker = PinnedFactTracker()
        pinned_tracker.observe_instruction(instruction)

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
        fresh_critic_used = False
        fresh_critic_gate_reason: str | None = None
        fresh_critic_verdict: str | None = None
        fresh_critic_duration_sec: float | None = None
        fresh_critic_prompt_tokens = 0
        fresh_critic_f_hard_used = False
        fresh_critic_model_tier: str | None = None
        fresh_critic_fallback_attempted = False
        llm_summary_count = 0
        latest_scratchpad = ""
        offline_openpyxl_provisioned = False
        offline_openpyxl_reason: str | None = None
        duplicate_mutation_blocks = 0
        doc_offload_count = 0
        last_summary_pt = 0
        last_summary_ct = 0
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

            openpyxl_prov = await provision_offline_openpyxl(
                env,
                safe_bootstrap,
                instruction,
                enabled=self.enable_offline_openpyxl,
            )
            offline_openpyxl_provisioned = openpyxl_prov.provisioned
            offline_openpyxl_reason = openpyxl_prov.reason
            if openpyxl_prov.updated_bootstrap is not None:
                safe_bootstrap = openpyxl_prov.updated_bootstrap

            available_skills = skill_store.list_skills()
            tool_specs = [
                RUN_SHELL_SPEC,
                INSPECT_IMAGE_SPEC,
                build_load_skill_spec(available_skills),
                FINISH_TASK_SPEC,
            ]
            gui_tool: Any | None = None
            if safe_bootstrap.gui_mode in ("http", "x11"):
                tool_specs.append(build_gui_action_spec(enable_batching=self.enable_gui_batching))
                gui_tool = gui_factory(safe_bootstrap.gui_mode)

            openai_tools = [spec.to_openai_tool() for spec in tool_specs]
            writer.agent_meta["tool_definitions"] = openai_tools

            user_prompt = build_initial_user_prompt(instruction, safe_bootstrap, available_skills)
            user_prompt += getattr(bootstrap, "documents", "")
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": BASE_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ]
            writer.record_step("system", BASE_SYSTEM_PROMPT)
            writer.record_step("user", user_prompt)

            async def _summarize_with_flash(
                turns_text: str, *, ultra_compact: bool = False, feedback_note: str = ""
            ) -> dict[str, Any]:
                nonlocal total_prompt_tokens, total_completion_tokens, total_cached_tokens
                nonlocal last_summary_pt, last_summary_ct
                if (deadline - time.monotonic()) <= 20.0:
                    raise TimeoutError("insufficient time for compaction")
                sys_prompt = (
                    "Compress earlier steps into a STRICT valid DELTA JSON object using ONLY these optional keys:\n"
                    '{\n'
                    '  "goal": "<1-line task goal; omit if unchanged>",\n'
                    '  "entities": {"<new_or_changed_id_or_file>": "<latest verified status <= 120 chars>"},\n'
                    '  "output_requirements": {"<new_or_changed_output_path_or_field>": "<exact constraint>"},\n'
                    '  "completed_actions": {"<new_or_changed_action>": "<concise result>"},\n'
                    '  "add_open_items": ["<new pending action>"],\n'
                    '  "done_open_items": ["<exact existing open_item now completed>"]\n'
                    '}\n'
                    "Rules:\n"
                    "- Output ONLY valid JSON (no markdown fences, no commentary).\n"
                    "- Emit ONLY NEW or CHANGED entries; NEVER repeat unchanged keys from EXISTING STATE KEY INDEX.\n"
                    "- DO NOT list raw /tmp/run_shell_* paths in entities or completed_actions "
                    "(already pinned 100% in [PINNED FACTS]).\n"
                    "- You CANNOT see images: inspect_image results appear only as text markers like "
                    "[+N image(s)] or Loaded image ... NEVER infer, extrapolate, or sequentially fill "
                    "project IDs, dates, amounts, or statuses that are not explicitly written as text in the log.\n"
                    "- If an inspect_image turn has no text content transcribed by the main agent, record only "
                    "'image inspected (text not transcribed)' (or group image-only turns concisely by folder), "
                    "and ALWAYS preserve exact filenames with their extensions (e.g. tl_100_33.csv, not tl_100_33).\n"
                    "- PRIORITIZE business IDs, customer/document/request codes (especially values read from "
                    "inspect_image or PDFs), mandatory output filenames/format specs under output_requirements, "
                    "succeeded external mutations under completed_actions, and latest status changes.\n"
                    "- Group repetitive homogeneous files concisely instead of expanding 20+ redundant entries.\n"
                    "- NEVER write narrative prose or self-corrections (e.g. 'Actually, looking at Turn 5...', "
                    "'Earlier I thought...'); store ONLY the latest verified value per key.\n"
                    "- Keep each string value <= 120 chars."
                )
                if ultra_compact:
                    sys_prompt += (
                        "\n- ULTRA-COMPACT RETRY: keep ONLY critical new/changed IDs, output requirements, "
                        "mutations, and open item deltas, values <= 60 chars, omit secondary details."
                    )
                if feedback_note.strip():
                    sys_prompt += f"\n- CORRECTION REQUIRED: {feedback_note.strip()}"
                max_tokens = 1920 if (ultra_compact or feedback_note.strip()) else 1280
                summary_timeout = min(45.0, max(5.0, (deadline - time.monotonic()) - 5.0))
                s_resp = await llm.chat_completion(
                    "flash",
                    [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": turns_text},
                    ],
                    enable_thinking=False,
                    max_tokens=max_tokens,
                    timeout_sec=summary_timeout,
                    deadline_ts=deadline - 5.0,
                )
                model_tier_counts["flash"] = model_tier_counts.get("flash", 0) + 1
                s_usage = _extract_usage(s_resp)
                if s_usage is not None:
                    last_summary_pt += s_usage[0]
                    last_summary_ct += s_usage[1]
                    total_prompt_tokens += s_usage[0]
                    total_completion_tokens += s_usage[1]
                    total_cached_tokens += s_usage[2]
                choice = s_resp.choices[0] if getattr(s_resp, "choices", None) else None
                summary_text = str(
                    getattr(getattr(choice, "message", None), "content", "") or ""
                ).strip()
                finish_reason = getattr(choice, "finish_reason", None)
                return {"text": summary_text, "finish_reason": finish_reason}

            async def _ask_flash(system_prompt: str, content: Any, max_tokens: int) -> str:
                nonlocal total_prompt_tokens, total_completion_tokens, total_cached_tokens
                answer = await llm.chat_completion(
                    "flash",
                    [{"role": "system", "content": system_prompt}, {"role": "user", "content": content}],
                    enable_thinking=False,
                    max_tokens=max_tokens,
                    timeout_sec=min(45.0, max(5.0, (deadline - time.monotonic()) - 5.0)),
                    deadline_ts=deadline - 5.0,
                )
                model_tier_counts["flash"] = model_tier_counts.get("flash", 0) + 1
                used = _extract_usage(answer) or (0, 0, 0)
                total_prompt_tokens += used[0]
                total_completion_tokens += used[1]
                total_cached_tokens += used[2]
                return str(getattr(answer.choices[0].message, "content", "") or "")

            async def _write_handover(turns_text: str) -> str:
                nonlocal latest_scratchpad
                handover = (await _ask_flash(SUMMARY_SYSTEM_PROMPT, turns_text, 1_800)).strip()
                latest_scratchpad = handover or latest_scratchpad
                return handover

            summarizer: Any = _summarize_with_flash
            if isinstance(compactor, FactCompactor):
                summarizer = _write_handover
                if self.enable_scan_reader:
                    compactor.read_pages_with(PageReader(env, vision_tool, _ask_flash, deadline))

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
            last_gui_screen_diff_pct: float | None = None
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

                prev_msg_len = len(messages)
                last_summary_pt = 0
                last_summary_ct = 0
                pinned_facts_text = (
                    pinned_tracker.render_block() if self.enable_pinned_facts else ""
                )
                messages = await compactor.compact_with_llm(
                    messages,
                    summarizer=summarizer,
                    last_prompt_tokens=last_prompt_tokens,
                    last_msg_count=last_msg_count,
                    pinned_facts_text=pinned_facts_text,
                    can_retry_ungrounded=lambda: (deadline - time.monotonic()) > 35.0,
                )
                for event_text, event in getattr(compactor, "take_events", list)():
                    writer.record_step("system", event_text, extra=event)
                llm_summary_count = int(
                    getattr(compactor, "llm_summary_count", llm_summary_count) or 0
                )
                comp_event = getattr(compactor, "last_compaction_event", None)
                if isinstance(comp_event, dict):
                    ev_pinned = str(comp_event.get("pinned_facts_block", "") or "").strip()
                    if comp_event.get("status") == "fallback_masked":
                        fb_summary = str(comp_event.get("summary_text", "") or "").strip()
                        if fb_summary:
                            latest_scratchpad = fb_summary
                        fb_parts = ["[COMPACTION FALLBACK: masked + pinned facts preserved]"]
                        if fb_summary:
                            fb_parts.append(
                                f"[WORKING SCRATCHPAD]\n{fb_summary}\n[/WORKING SCRATCHPAD]"
                            )
                        if ev_pinned:
                            fb_parts.append(f"[PINNED FACTS]\n{ev_pinned}\n[/PINNED FACTS]")
                        writer.record_step(
                            "system",
                            "\n\n".join(fb_parts),
                            extra={
                                "event": "context_compaction",
                                "status": "fallback_masked",
                                "fallback_reason": comp_event.get("fallback_reason"),
                                "chunk_failed": comp_event.get("chunk_failed"),
                                "chunks_total": comp_event.get("chunks_total"),
                                "partial_chunks_merged": comp_event.get("partial_chunks_merged", 0),
                                "structured_state": comp_event.get("structured_state"),
                                "tokens_before": comp_event.get("tokens_before"),
                                "tokens_after": comp_event.get("tokens_after"),
                                "summary_model": registry.for_tier("flash"),
                                "summary_prompt_tokens": last_summary_pt,
                                "summary_completion_tokens": last_summary_ct,
                                "enable_pinned_facts": self.enable_pinned_facts,
                                "ungrounded_tokens_filtered": comp_event.get(
                                    "ungrounded_tokens_filtered", 0
                                ),
                                "ungrounded_tokens_before_filter": comp_event.get(
                                    "ungrounded_tokens_before_filter", 0
                                ),
                                "ungrounded_tokens_sample": comp_event.get(
                                    "ungrounded_tokens_sample", []
                                ),
                                "ungrounded_retry_triggered": comp_event.get(
                                    "ungrounded_retry_triggered", False
                                ),
                            },
                        )
                    else:
                        if comp_event.get("status", "compacted") == "compacted":
                            comp_sum_text = str(comp_event.get("summary_text", "") or "").strip()
                            if comp_sum_text:
                                latest_scratchpad = comp_sum_text
                        msg_parts = [
                            f"[WORKING SCRATCHPAD]\n{comp_event.get('summary_text', '')}\n[/WORKING SCRATCHPAD]"
                        ]
                        if ev_pinned:
                            msg_parts.append(f"[PINNED FACTS]\n{ev_pinned}\n[/PINNED FACTS]")
                        writer.record_step(
                            "system",
                            "\n\n".join(msg_parts),
                            extra={
                                "event": "context_compaction",
                                "status": comp_event.get("status", "compacted"),
                                "structured_state": comp_event.get("structured_state"),
                                "chunks_processed": comp_event.get("chunks_processed"),
                                "retries_used": comp_event.get("retries_used"),
                                "compaction_index": comp_event.get("compaction_index"),
                                "tokens_before": comp_event.get("tokens_before"),
                                "tokens_after": comp_event.get("tokens_after"),
                                "turns_compacted": comp_event.get("turns_compacted"),
                                "turns_kept": comp_event.get("turns_kept"),
                                "enable_pinned_facts": self.enable_pinned_facts,
                                "summary_model": registry.for_tier("flash"),
                                "summary_prompt_tokens": last_summary_pt,
                                "summary_completion_tokens": last_summary_ct,
                                "ungrounded_tokens_filtered": comp_event.get(
                                    "ungrounded_tokens_filtered", 0
                                ),
                                "ungrounded_tokens_before_filter": comp_event.get(
                                    "ungrounded_tokens_before_filter", 0
                                ),
                                "ungrounded_tokens_sample": comp_event.get(
                                    "ungrounded_tokens_sample", []
                                ),
                                "ungrounded_retry_triggered": comp_event.get(
                                    "ungrounded_retry_triggered", False
                                ),
                            },
                        )
                if len(messages) < prev_msg_len:
                    last_prompt_tokens = 0
                    last_msg_count = 0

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
                    last_gui_screen_diff_pct=last_gui_screen_diff_pct,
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

                # Let exhausted INFRA_ERRORS bubble in Round 1; survive gracefully in Round 2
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
                except Round2TransientExhaustedError as exc:
                    stop_reason = (
                        "time_budget"
                        if (deadline - time.monotonic()) <= 15.0
                        else exc.stop_reason
                    )
                    writer.record_step(
                        "system",
                        (
                            f"[Round 2 graceful stop ({stop_reason}): "
                            f"tiers_tried={list(exc.tiers_tried)} "
                            f"last_error={type(exc.last_error).__name__ if exc.last_error else 'unknown'}]"
                        ),
                        extra={
                            "event": "round2_graceful_stop",
                            "stop_reason": stop_reason,
                            "tiers_tried": list(exc.tiers_tried),
                            "last_error_type": (
                                type(exc.last_error).__name__ if exc.last_error else None
                            ),
                        },
                    )
                    break
                except (openai.APITimeoutError, TimeoutError) as exc:
                    if (deadline - time.monotonic()) <= 15.0:
                        stop_reason = "time_budget"
                        break
                    if round2_survive:
                        stop_reason = "api_error_exhausted"
                        writer.record_step(
                            "system",
                            (
                                f"[Round 2 graceful stop ({stop_reason}): "
                                f"tiers_tried=[{tier}] last_error={type(exc).__name__}]"
                            ),
                            extra={
                                "event": "round2_graceful_stop",
                                "stop_reason": stop_reason,
                                "tiers_tried": [tier],
                                "last_error_type": type(exc).__name__,
                            },
                        )
                        break
                    raise
                except openai.BadRequestError:
                    if not getattr(compactor, "reduce_images", bool)():
                        raise
                    continue
                except Exception as exc:
                    if round2_survive and is_round2_transient_error(exc):
                        stop_reason = (
                            "time_budget"
                            if (deadline - time.monotonic()) <= 15.0
                            else "api_error_exhausted"
                        )
                        writer.record_step(
                            "system",
                            (
                                f"[Round 2 graceful stop ({stop_reason}): "
                                f"tiers_tried=[{tier}] last_error={type(exc).__name__}]"
                            ),
                            extra={
                                "event": "round2_graceful_stop",
                                "stop_reason": stop_reason,
                                "tiers_tried": [tier],
                                "last_error_type": type(exc).__name__,
                            },
                        )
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

                # Execute tool calls sequentially in emitted order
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
                last_gui_screen_diff_pct = None
                pre_commit_held_this_turn = False
                pre_finish_held_this_turn = False
                turn_call_sigs: list[str] = []
                turn_had_dedup = False
                turn_ran_shell = False
                turn_had_shell_stall = False
                ran_shell_indices: set[int] = set()
                pre_offload_shell_outputs: dict[int, tuple[str, dict[str, Any]]] = {}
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
                    nonlocal last_gui_screen_diff_pct
                    nonlocal force_pro_next
                    nonlocal pre_commit_hold_used, pre_commit_held_this_turn
                    nonlocal pre_finish_audit_used, pre_finish_held_this_turn
                    nonlocal sticky_pro_turns_left, sticky_pro_mode
                    nonlocal fresh_critic_used, fresh_critic_gate_reason, fresh_critic_verdict
                    nonlocal fresh_critic_duration_sec, fresh_critic_prompt_tokens
                    nonlocal fresh_critic_f_hard_used, fresh_critic_model_tier
                    nonlocal fresh_critic_fallback_attempted
                    nonlocal total_prompt_tokens, total_completion_tokens, total_cached_tokens
                    nonlocal duplicate_mutation_blocks, doc_offload_count

                    fname = item.name
                    args = item.arguments
                    if finished:
                        return ToolResult(
                            output="Skipped: task already finished after passing finish_task.",
                            is_error=False,
                        )
                    if stop_reason == "time_budget":
                        return ToolResult(
                            output="Skipped: time budget exhausted.",
                            is_error=False,
                        )

                    try:
                        if fname == "run_shell":
                            cmd_str = str(args.get("command", ""))
                            blocked_gui_hosts: list[str] = []
                            if self.enable_gui_only_shell_guard and safe_bootstrap.gui_mode in ("http", "x11"):
                                raw_low = safe_bootstrap.raw_summary.lower()
                                probe_incomplete = (
                                    "environment probe incomplete" in raw_low
                                    or "bootstrap unavailable" in raw_low
                                )
                                blocked_gui_hosts = detect_gui_only_shell_violation(
                                    cmd_str,
                                    gui_mode=safe_bootstrap.gui_mode,
                                    reachable_services=safe_bootstrap.reachable_services,
                                    probe_incomplete=probe_incomplete,
                                )
                            is_mut_cmd = _is_external_http_mutation(cmd_str)
                            mut_fp = _compute_mutation_fingerprint(cmd_str) if is_mut_cmd else None
                            empty_pdf_target = (
                                _extract_single_pdftotext_target(cmd_str)
                                if self.enable_pinned_facts
                                else None
                            )
                            curl_get_url = (
                                _extract_single_curl_get_url(cmd_str)
                                if (self.enable_pinned_facts and not is_mut_cmd and not empty_pdf_target)
                                else None
                            )
                            if blocked_gui_hosts:
                                res = ToolResult(
                                    output=format_gui_only_block_message(
                                        blocked_gui_hosts,
                                        gui_mode=safe_bootstrap.gui_mode,
                                    ),
                                    is_error=True,
                                    metadata={
                                        "gui_only_blocked": True,
                                        "blocked_hosts": blocked_gui_hosts,
                                    },
                                )
                            elif (
                                is_mut_cmd
                                and mut_fp is not None
                                and pinned_tracker.has_mutation_fingerprint(mut_fp)
                            ):
                                duplicate_mutation_blocks += 1
                                res = ToolResult(
                                    output=(
                                        "[DUPLICATE MUTATION BLOCKED] This exact external HTTP "
                                        "mutation already succeeded earlier in this task. "
                                        "Do NOT re-POST/re-submit (duplicate submission risks g=0). "
                                        "Verify current state via GET or proceed to finish."
                                    ),
                                    is_error=False,
                                    metadata={"duplicate_mutation_blocked": True},
                                )
                            elif empty_pdf_target and pinned_tracker.is_empty_pdf(empty_pdf_target):
                                res = ToolResult(
                                    output=(
                                        f"[PINNED HINT] `{empty_pdf_target}` already returned "
                                        "`pdf_text=EMPTY` with `pdftotext` (exit_code=0). "
                                        f"Use `inspect_image(path=\"{empty_pdf_target}\", page=1)` instead."
                                    ),
                                    is_error=False,
                                    metadata={"pinned_hint": "empty_pdf"},
                                )
                            elif curl_get_url and pinned_tracker.is_known_404(curl_get_url):
                                res = ToolResult(
                                    output=(
                                        f"[PINNED HINT] `{curl_get_url}` already returned HTTP 404 / "
                                        "empty reply earlier. Read actual HTML `<form>` endpoints "
                                        "or saved `/tmp/run_shell_*` files instead of re-probing."
                                    ),
                                    is_error=False,
                                    metadata={"pinned_hint": "known_404"},
                                )
                            elif pre_commit_held_this_turn and is_mut_cmd:
                                res = ToolResult(
                                    output="[PRE-COMMIT HOLD] External mutation held pending senior review.",
                                    is_error=False,
                                    metadata={"pre_commit_hold": True},
                                )
                            elif (
                                self.enable_pre_commit_hold
                                and not pre_commit_hold_used
                                and tier != "pro"
                                and is_mut_cmd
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
                                pre_offload_shell_outputs[item.index] = (
                                    res.output or "",
                                    dict(res.metadata) if isinstance(res.metadata, dict) else {},
                                )

                                # Nấc 3: Optional v-flash digest offload for oversized shell output
                                raw_shell_out = res.output or ""
                                output_kind = (
                                    res.metadata.get("output_kind")
                                    if isinstance(res.metadata, dict)
                                    else None
                                )
                                if (
                                    not res.is_error
                                    and len(raw_shell_out) > 12_000
                                    and output_kind not in ("json", "table", "html", "log", "binary")
                                    and (deadline - time.monotonic()) > 45.0
                                    and estimate_messages_tokens(
                                        messages,
                                        last_prompt_tokens=last_prompt_tokens,
                                        last_msg_count=last_msg_count,
                                    )
                                    > 12_000
                                ):
                                    saved_path = _extract_saved_shell_path(
                                        raw_shell_out,
                                        res.metadata if isinstance(res.metadata, dict) else None,
                                    )
                                    (
                                        digest_out,
                                        off_pt,
                                        off_ct,
                                        off_cached,
                                        off_called,
                                    ) = await _offload_large_shell_output(
                                        llm,
                                        raw_shell_out,
                                        saved_path,
                                        deadline=deadline,
                                    )
                                    if off_called:
                                        model_tier_counts["flash"] = (
                                            model_tier_counts.get("flash", 0) + 1
                                        )
                                        total_prompt_tokens += off_pt
                                        total_completion_tokens += off_ct
                                        total_cached_tokens += off_cached
                                    if digest_out is not None:
                                        doc_offload_count += 1
                                        new_meta = dict(res.metadata or {})
                                        new_meta["doc_offloaded"] = True
                                        if saved_path:
                                            new_meta.setdefault("saved_path", saved_path)
                                        res = ToolResult(
                                            output=digest_out,
                                            is_error=res.is_error,
                                            images=res.images,
                                            metadata=new_meta,
                                        )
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
                                res = await _call_gui_act(gui_tool, env, args)
                                if (
                                    res.metadata.get("screen_changed") is False
                                    or res.metadata.get("loop_detected") is True
                                ):
                                    gui_stuck_or_loop = True
                                if (
                                    self.enable_gui_oscillation_escalation
                                    and res.metadata.get("oscillation_loop_escalated") is True
                                ):
                                    gui_stuck_or_loop = True
                                    force_pro_next = True
                                    regions = res.metadata.get("repeated_regions") or []
                                    regions_str = (
                                        ", ".join(
                                            f"({r.get('x_norm')}, {r.get('y_norm')}) x{r.get('count')}"
                                            for r in regions[:4]
                                        )
                                        if regions
                                        else "recent repeating controls"
                                    )
                                    res = ToolResult(
                                        output=(
                                            f"{res.output}\n[GUI STRATEGY SWITCH] Next turn routed to "
                                            f"v-pro (medium). Do NOT click [{regions_str}] again — "
                                            "switch strategy (search/filter box, Ctrl+F, scroll list, "
                                            "zoom labels, or open another tab)."
                                        ),
                                        images=res.images,
                                        is_error=res.is_error,
                                        metadata=res.metadata,
                                    )
                                elif (
                                    self.enable_gui_oscillation_escalation
                                    and res.metadata.get("zoom_loop_escalated") is True
                                ):
                                    gui_stuck_or_loop = True
                                    force_pro_next = True
                                    res = ToolResult(
                                        output=(
                                            f"{res.output}\n[GUI STRATEGY SWITCH] Too many consecutive zooms "
                                            "without screen progress. Next turn routed to v-pro (medium): "
                                            "STOP zooming — click an in-app Zoom+/navigation button, take ONE "
                                            "broad view, or proceed to fill/submit the form."
                                        ),
                                        images=res.images,
                                        is_error=res.is_error,
                                        metadata=res.metadata,
                                    )
                                if res.images:
                                    last_turn_had_gui_screenshot = True
                                    last_gui_action = str(args.get("action", "")).strip().lower() or None
                                    raw_diff = res.metadata.get("screen_diff_pct")
                                    last_gui_screen_diff_pct = (
                                        float(raw_diff)
                                        if isinstance(raw_diff, (int, float))
                                        and not isinstance(raw_diff, bool)
                                        else None
                                    )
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
                                    effective_summaries = max(
                                        llm_summary_count,
                                        int(getattr(compactor, "llm_summary_count", 0) or 0),
                                    )
                                    if self.enable_fresh_critic:
                                        gate = evaluate_fresh_critic_gate(
                                            enable_pre_finish_audit=self.enable_pre_finish_audit,
                                            enable_fresh_critic=self.enable_fresh_critic,
                                            enable_conditional_critic_gate=self.enable_conditional_critic_gate,
                                            pre_finish_audit_used=pre_finish_audit_used,
                                            tier=tier,
                                            step=step,
                                            remaining_sec=remaining_sec,
                                            remaining_steps=remaining_steps,
                                            total_tokens_now=total_tokens_now,
                                            token_budget_per_task=self.token_budget_per_task,
                                            verifier_result=res,
                                            llm_summary_count=effective_summaries,
                                        )
                                        if fresh_critic_gate_reason is None or gate.should_run:
                                            fresh_critic_gate_reason = gate.reason
                                        if gate.should_run:
                                            pre_finish_audit_used = True
                                            fresh_critic_used = True
                                            pinned_for_critic = (
                                                pinned_tracker.render_block(max_chars=900)
                                                if self.enable_pinned_facts
                                                else ""
                                            )
                                            if latest_scratchpad and pinned_for_critic:
                                                critic_scratchpad = (
                                                    truncate_head_tail(latest_scratchpad, 1_000)
                                                    + "\n\n=== PINNED FACTS ===\n"
                                                    + pinned_for_critic
                                                )
                                            elif pinned_for_critic:
                                                critic_scratchpad = (
                                                    "=== PINNED FACTS ===\n" + pinned_for_critic
                                                )
                                            else:
                                                critic_scratchpad = latest_scratchpad
                                            critic_start_ts = time.monotonic()
                                            try:
                                                outcome = await run_fresh_critic(
                                                    llm=llm,
                                                    registry=registry,
                                                    writer=writer,
                                                    instruction=instruction,
                                                    finish_summary=str(args.get("summary", "")),
                                                    verifier_result=res,
                                                    executed_mutations=executed_mutations,
                                                    executed_mutations_total=executed_mutations_total,
                                                    decision=gate,
                                                    deadline=deadline,
                                                    latest_scratchpad=critic_scratchpad,
                                                )
                                            except Round2TransientExhaustedError as exc:
                                                fresh_critic_duration_sec = round(
                                                    time.monotonic() - critic_start_ts, 3
                                                )
                                                fresh_critic_fallback_attempted = (
                                                    len(exc.tiers_tried) > 1
                                                )
                                                fresh_critic_f_hard_used = False
                                                fail_verdict = (
                                                    "TIMEOUT"
                                                    if exc.stop_reason == "time_budget"
                                                    else "API_ERROR"
                                                )
                                                writer.record_step(
                                                    "system",
                                                    f"[fresh critic fail-open ({fail_verdict}) — accepting verifier pass]",
                                                    extra={
                                                        "fresh_critic": True,
                                                        "verdict": fail_verdict,
                                                        "critic_error_type": (
                                                            type(exc.last_error).__name__
                                                            if exc.last_error
                                                            else type(exc).__name__
                                                        ),
                                                        "tiers_tried": list(exc.tiers_tried),
                                                        "fresh_critic_gate_reason": gate.reason,
                                                    },
                                                )
                                                fresh_critic_verdict = fail_verdict
                                                res = ToolResult(
                                                    output=(
                                                        f"{res.output}\n\n[FRESH CRITIC: {fail_verdict}] "
                                                        "Critic exhausted transient retries; accepting verified outputs."
                                                    ),
                                                    is_error=False,
                                                    metadata={
                                                        **(res.metadata or {}),
                                                        "fresh_critic": True,
                                                        "verdict": fail_verdict,
                                                        "fresh_critic_gate_reason": gate.reason,
                                                    },
                                                )
                                                finished = True
                                                sticky_pro_turns_left = 0
                                                sticky_pro_mode = None
                                            else:
                                                if outcome.model_tier_used in model_tier_counts:
                                                    model_tier_counts[outcome.model_tier_used] = (
                                                        model_tier_counts.get(outcome.model_tier_used, 0) + 1
                                                    )
                                                total_prompt_tokens += outcome.prompt_tokens
                                                total_completion_tokens += outcome.completion_tokens
                                                total_cached_tokens += outcome.cached_tokens
                                                fresh_critic_verdict = outcome.verdict
                                                fresh_critic_duration_sec = outcome.duration_sec
                                                fresh_critic_prompt_tokens += outcome.prompt_tokens
                                                fresh_critic_f_hard_used = outcome.f_hard_used
                                                fresh_critic_model_tier = outcome.model_tier_used
                                                fresh_critic_fallback_attempted = outcome.fallback_attempted
                                                res = outcome.tool_result
                                                if outcome.accepted:
                                                    finished = True
                                                    sticky_pro_turns_left = 0
                                                    sticky_pro_mode = None
                                                else:
                                                    pre_finish_held_this_turn = outcome.hold_this_turn
                                                    sticky_pro_turns_left = outcome.sticky_pro_turns
                                                    sticky_pro_mode = "pre_finish"
                                        else:
                                            finished = True
                                            sticky_pro_turns_left = 0
                                            sticky_pro_mode = None
                                    elif (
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
                        raw_out, raw_meta = pre_offload_shell_outputs.get(
                            item.index,
                            (
                                res.output or "",
                                dict(res.metadata) if isinstance(res.metadata, dict) else {},
                            ),
                        )
                        turn_ran_shell = True
                        if raw_meta.get("dedup_of_call") is not None:
                            turn_had_dedup = True
                        is_stall, last_no_output_prefix = _detect_shell_stall(
                            cmd_str,
                            raw_out,
                            last_no_output_prefix,
                        )
                        if is_stall:
                            turn_had_shell_stall = True
                        raw_rc = raw_meta.get("exit_code")
                        shell_exit_code = (
                            raw_rc
                            if isinstance(raw_rc, int) and not isinstance(raw_rc, bool)
                            else None
                        )
                        shell_timed_out = bool(raw_meta.get("timed_out", False))
                        obs_saved_path = _extract_saved_shell_path(
                            raw_out,
                            raw_meta or None,
                        )
                        pinned_tracker.observe_shell_turn(
                            cmd_str,
                            raw_out,
                            exit_code=shell_exit_code,
                            is_error=res.is_error,
                            timed_out=shell_timed_out,
                            saved_path=obs_saved_path,
                        )
                        is_mut_cmd = _is_external_http_mutation(cmd_str)
                        mutation_succeeded = (
                            is_mut_cmd
                            and not res.is_error
                            and not _HTTP_ERROR_OUT_RE.search(raw_out)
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
                            mut_fp = _compute_mutation_fingerprint(cmd_str)
                            pinned_tracker.record_succeeded_mutation(mut_summary, mut_fp)
                        if active_sticky_mode == "pre_commit" and mutation_succeeded:
                            sticky_pro_turns_left = 0
                            sticky_pro_mode = None
                    elif item.name == "inspect_image":
                        v_meta = res.metadata if isinstance(res.metadata, dict) else {}
                        if not (
                            v_meta.get("blocked_text_image")
                            or v_meta.get("dedup_inspect_image")
                            or v_meta.get("deferred_image_burst")
                        ):
                            try:
                                raw_v_page = item.arguments.get("page")
                                v_page = 1 if raw_v_page is None else int(raw_v_page)
                            except (ValueError, TypeError):
                                v_page = None
                            if v_page is not None:
                                pinned_tracker.observe_vision_turn(
                                    str(item.arguments.get("path", "")),
                                    v_page,
                                    output=res.output or "",
                                    is_error=res.is_error,
                                )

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

                if stop_reason == "time_budget":
                    break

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
                "fresh_critic_used": fresh_critic_used,
                "fresh_critic_gate_reason": fresh_critic_gate_reason,
                "fresh_critic_verdict": fresh_critic_verdict,
                "fresh_critic_duration_sec": fresh_critic_duration_sec,
                "fresh_critic_prompt_tokens": fresh_critic_prompt_tokens,
                "fresh_critic_f_hard_used": fresh_critic_f_hard_used,
                "fresh_critic_model_tier": fresh_critic_model_tier,
                "fresh_critic_fallback_attempted": fresh_critic_fallback_attempted,
                "compaction_count": max(
                    llm_summary_count,
                    int(getattr(compactor, "llm_summary_count", 0) or 0),
                ),
                "llm_summary_count": max(
                    llm_summary_count,
                    int(getattr(compactor, "llm_summary_count", 0) or 0),
                ),
                "enable_pinned_facts": self.enable_pinned_facts,
                "duplicate_mutation_blocks": duplicate_mutation_blocks,
                "doc_offload_count": doc_offload_count,
                "offline_openpyxl_provisioned": offline_openpyxl_provisioned,
                "offline_openpyxl_reason": offline_openpyxl_reason,
                "wrapup_nudge_sent": wrapup_nudge_sent,
                "parallel_read_batches": parallel_read_batches,
                "parallel_read_calls": parallel_read_calls,
                "sequential_tool_calls": sequential_tool_calls,
                "dedup_image_calls": dedup_image_calls,
                "deferred_image_calls": deferred_image_calls,
                "round2_survive_errors": round2_survive,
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
