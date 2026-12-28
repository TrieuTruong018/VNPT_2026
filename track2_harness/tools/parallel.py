"""Conservative parallel executor for independent read-only tool calls.

Implements Parts 2 & 3 of GitHub Issue #28 (Sprint Round 2):
- Strict read-only classification (`is_parallel_safe_tool_call`):
  * `load_skill` and `inspect_image` are always parallel-safe.
  * `gui_action`, `finish_task`, and unknown tools are never parallel-safe.
  * `run_shell` uses a conservative allowlist of pure inspection commands with
    zero output redirection, command substitution, or mutating binaries/flags.
    When in doubt, returns `False` so the call runs sequentially.
- Ordered barrier-aware batch execution (`execute_tool_calls_batch`):
  * Contiguous runs of `>= 2` parallel-safe calls execute concurrently via
    `asyncio.gather(..., return_exceptions=True)` bounded by an
    `asyncio.Semaphore(max_concurrency)` (default 4).
  * Any non-parallel-safe call (or singleton call) acts as a strict ordering
    barrier and runs sequentially in exact emitted order.
  * Results are always returned in 1:1 original input order with per-branch
    exception isolation (`ToolResult(is_error=True)`).
  * When `enabled=False`, every call runs strictly sequentially with identical
    error isolation.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import posixpath
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from track2_harness.protocols import ToolResult

PARALLEL_READ_ENV_VAR = "TRACK2_ENABLE_PARALLEL_READ_TOOLS"
PARALLEL_MAX_CONCURRENCY_ENV_VAR = "TRACK2_PARALLEL_READ_MAX_CONCURRENCY"
PARALLEL_MAX_IMAGES_ENV_VAR = "TRACK2_PARALLEL_MAX_IMAGES_PER_TURN"
DEFAULT_MAX_CONCURRENCY = 4
MAX_CONCURRENCY_CAP = 16
DEFAULT_MAX_IMAGES_PER_TURN = 4

_TEXT_ONLY_EXTENSIONS = frozenset(
    {
        ".txt",
        ".csv",
        ".tsv",
        ".json",
        ".jsonl",
        ".md",
        ".xml",
        ".html",
        ".htm",
        ".py",
        ".sh",
        ".log",
        ".ini",
        ".cfg",
        ".toml",
        ".yaml",
        ".yml",
        ".docx",
        ".doc",
        ".xlsx",
        ".xls",
    }
)

_TRUTHY_ENV = frozenset({"1", "true", "yes", "on"})
_FALSY_ENV = frozenset({"0", "false", "no", "off"})

_ALWAYS_PARALLEL_SAFE_TOOLS = frozenset({"load_skill", "inspect_image"})
_NEVER_PARALLEL_SAFE_TOOLS = frozenset({"gui_action", "finish_task"})

_ALLOWED_SHELL_CONNECTORS = frozenset({"|", "&&", "||", ";"})
_ALLOWED_BIN_PREFIXES = ("/bin/", "/usr/bin/", "/usr/local/bin/")

_ALWAYS_READONLY_CMDS = frozenset(
    {
        "ls",
        "dir",
        "pwd",
        "cd",
        "cat",
        "head",
        "wc",
        "nl",
        "tac",
        "rev",
        "stat",
        "file",
        "du",
        "df",
        "readlink",
        "realpath",
        "basename",
        "dirname",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "ag",
        "cut",
        "tr",
        "comm",
        "diff",
        "cmp",
        "paste",
        "fold",
        "fmt",
        "column",
        "expand",
        "unexpand",
        "md5sum",
        "sha1sum",
        "sha256sum",
        "sha512sum",
        "cksum",
        "sum",
        "strings",
        "hexdump",
        "od",
        "base64",
        "jq",
        "pdfinfo",
        "echo",
        "printf",
        "true",
        "false",
        "test",
        "[",
        "expr",
        "seq",
        "which",
        "whereis",
        "whoami",
        "id",
        "uname",
        "printenv",
        "ps",
        "lsblk",
        "lscpu",
        "free",
        "uptime",
    }
)

_FIND_MUTATING_FLAGS = frozenset(
    {
        "-delete",
        "-exec",
        "-execdir",
        "-ok",
        "-okdir",
        "-fls",
        "-fprint",
        "-fprint0",
        "-fprintf",
    }
)

_SED_PRINT_SCRIPT_RE = re.compile(r"^\s*(?:\d+|\$)(?:,(?:\d+|\$|\+\d+))?p\s*$")

_CURL_MUTATING_LONG_FLAGS = frozenset(
    {
        "--data",
        "--data-raw",
        "--data-binary",
        "--data-urlencode",
        "--data-ascii",
        "--json",
        "--form",
        "--form-string",
        "--upload-file",
        "--output",
        "--remote-name",
        "--remote-name-all",
        "--dump-header",
        "--cookie-jar",
        "--config",
        "--trace",
        "--trace-ascii",
        "--libcurl",
        "--alt-svc",
        "--hsts",
        "--stderr",
    }
)
_CURL_MUTATING_SHORT_FLAGS = frozenset({"d", "F", "T", "o", "O", "D", "c", "K"})
_CURL_SAFE_VALUE_SHORT_FLAGS = frozenset({"H", "b", "u", "A", "e", "m", "w", "r", "E"})
_CURL_SAFE_VALUE_LONG_FLAGS = frozenset(
    {
        "--header",
        "--cookie",
        "--user",
        "--user-agent",
        "--referer",
        "--max-time",
        "--connect-timeout",
        "--write-out",
        "--range",
        "--resolve",
    }
)
_CURL_READONLY_METHODS = frozenset({"GET", "HEAD"})

_GIT_READONLY_SUBCOMMANDS = frozenset(
    {"status", "log", "diff", "show", "rev-parse", "ls-files"}
)


def parse_env_bool(name: str, default: bool = True) -> bool:
    """Parse a boolean environment variable with conservative fallback."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    norm = raw.strip().lower()
    if not norm:
        return default
    if norm in _TRUTHY_ENV:
        return True
    if norm in _FALSY_ENV:
        return False
    return default


def resolve_parallel_read_flag(
    explicit: bool | None = None,
    *,
    default: bool = True,
) -> bool:
    """Resolve feature flag from explicit arg or `TRACK2_ENABLE_PARALLEL_READ_TOOLS`."""
    if explicit is not None:
        return bool(explicit)
    return parse_env_bool(PARALLEL_READ_ENV_VAR, default=default)


def resolve_max_concurrency(
    explicit: int | None = None,
    *,
    default: int = DEFAULT_MAX_CONCURRENCY,
) -> int:
    """Resolve max concurrent read-only calls from explicit arg or env var (clamped 1..16)."""
    if explicit is not None:
        return max(1, min(MAX_CONCURRENCY_CAP, int(explicit)))
    raw = os.environ.get(PARALLEL_MAX_CONCURRENCY_ENV_VAR)
    if raw is not None and raw.strip():
        try:
            return max(1, min(MAX_CONCURRENCY_CAP, int(raw.strip())))
        except ValueError:
            pass
    return max(1, min(MAX_CONCURRENCY_CAP, int(default)))


def resolve_max_images_per_turn(
    explicit: int | None = None,
    *,
    default: int = DEFAULT_MAX_IMAGES_PER_TURN,
) -> int:
    """Resolve max new inspect_image executions allowed per assistant turn."""
    if explicit is not None:
        return max(1, int(explicit))
    raw = os.environ.get(PARALLEL_MAX_IMAGES_ENV_VAR)
    if raw is not None and raw.strip():
        try:
            return max(1, int(raw.strip()))
        except ValueError:
            pass
    return max(1, int(default))


def _is_text_only_path(path_value: Any) -> bool:
    if not isinstance(path_value, str):
        return False
    norm = path_value.strip().lower()
    if not norm:
        return False
    _, ext = posixpath.splitext(norm)
    return ext in _TEXT_ONLY_EXTENSIONS


def make_inspect_image_key(arguments: Mapping[str, Any] | None) -> tuple[Any, ...] | None:
    """Build canonical dedup key for an `inspect_image` call.

    Calls with different `crop_box`, `rotate_deg`, or `enhance` produce distinct keys
    so zooming/enhancing a previously viewed image is ALWAYS permitted.
    """
    if not isinstance(arguments, Mapping):
        return None
    raw_path = arguments.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    norm_path = posixpath.normpath(raw_path.strip().replace("\\", "/"))
    raw_page = arguments.get("page")
    if raw_page is None:
        page = 1
    else:
        if isinstance(raw_page, bool):
            return None
        try:
            page = int(raw_page)
        except (TypeError, ValueError):
            return None
    raw_crop = arguments.get("crop_box")
    crop_key: tuple[int, ...] | None = None
    if raw_crop is not None:
        if not isinstance(raw_crop, (list, tuple)) or len(raw_crop) != 4:
            return None
        try:
            crop_key = tuple(int(round(float(v))) for v in raw_crop)
        except (TypeError, ValueError):
            return None
    raw_rot = arguments.get("rotate_deg")
    if raw_rot is None:
        rotate = 0
    else:
        if isinstance(raw_rot, bool):
            return None
        try:
            rotate = int(raw_rot)
        except (TypeError, ValueError):
            return None
    enhance = str(arguments.get("enhance", "none") or "none").strip().lower()
    return (norm_path, page, crop_key, rotate, enhance)


@dataclass(frozen=True)
class ToolCallItem:
    """Normalized representation of a single tool call in an assistant turn."""

    call_id: str
    name: str
    arguments: dict[str, Any]
    index: int = 0


@dataclass(frozen=True)
class ExecutionGroup:
    """Contiguous slice of tool calls executed either concurrently or sequentially."""

    mode: Literal["parallel", "sequential"]
    indices: tuple[int, ...]


@dataclass(frozen=True)
class BatchExecutionStats:
    """Execution telemetry for one assistant turn's tool call batch."""

    parallel_batches: int = 0
    parallel_calls: int = 0
    sequential_calls: int = 0
    error_count: int = 0
    dedup_image_calls: int = 0
    blocked_text_image_calls: int = 0
    deferred_image_calls: int = 0


@dataclass(frozen=True)
class BatchExecutionResult:
    """Ordered results aligned 1:1 with input `tool_calls` plus execution metadata."""

    results: list[ToolResult]
    stats: BatchExecutionStats
    group_plan: tuple[tuple[str, int], ...] = ()


# =============================================================================
# Conservative read-only shell classifier
# =============================================================================


def _tokenize_shell(command: str) -> list[tuple[str, bool]] | None:
    """Tokenize a single-line bash command into `(token, is_operator)` pairs.

    Returns `None` on multiline scripts, unclosed quotes, NUL bytes, or any
    command/process substitution (`$(`, backticks, `<(`, `>(`).
    """
    if not command or not command.strip():
        return None
    if "\n" in command or "\r" in command or "\x00" in command:
        return None

    tokens: list[tuple[str, bool]] = []
    buf: list[str] = []
    in_word = False
    i = 0
    n = len(command)

    def _flush() -> None:
        nonlocal in_word
        if in_word:
            tokens.append(("".join(buf), False))
            buf.clear()
            in_word = False

    while i < n:
        ch = command[i]

        if ch in (" ", "\t"):
            _flush()
            i += 1
            continue

        if ch == "#" and not in_word:
            break

        if ch == "'":
            in_word = True
            i += 1
            end = command.find("'", i)
            if end == -1:
                return None
            buf.append(command[i:end])
            i = end + 1
            continue

        if ch == '"':
            in_word = True
            i += 1
            closed = False
            while i < n:
                dc = command[i]
                if dc == '"':
                    i += 1
                    closed = True
                    break
                if dc == "\\":
                    if i + 1 >= n:
                        return None
                    buf.append(command[i + 1])
                    i += 2
                    continue
                if dc == "`":
                    return None
                if dc == "$" and i + 1 < n and (
                    command[i + 1] in ("(", "{", "*", "@", "#", "?", "-", "!")
                    or command[i + 1].isalnum()
                    or command[i + 1] == "_"
                ):
                    return None
                buf.append(dc)
                i += 1
            if not closed:
                return None
            continue

        if ch == "\\":
            if i + 1 >= n:
                return None
            in_word = True
            buf.append(command[i + 1])
            i += 2
            continue

        if ch == "`":
            return None
        if ch == "$" and i + 1 < n and (
            command[i + 1] in ("(", "{", "*", "@", "#", "?", "-", "!")
            or command[i + 1].isalnum()
            or command[i + 1] == "_"
        ):
            return None
        if ch in ("<", ">") and i + 1 < n and command[i + 1] == "(":
            return None

        two = command[i : i + 2]
        if two in ("&&", "||", ">>", "<<", ">|", "&>", "<>"):
            _flush()
            tokens.append((two, True))
            i += 2
            continue

        if ch in ("|", "&", ";", ">", "<", "(", ")"):
            _flush()
            tokens.append((ch, True))
            i += 1
            continue

        in_word = True
        buf.append(ch)
        i += 1

    _flush()
    return tokens if tokens else None


def _split_readonly_segments(tokens: list[tuple[str, bool]]) -> list[list[str]] | None:
    """Split tokens on safe connectors (`|`, `&&`, `||`, `;`); reject all other operators."""
    segments: list[list[str]] = []
    current: list[str] = []

    for tok, is_op in tokens:
        if is_op:
            if tok not in _ALLOWED_SHELL_CONNECTORS:
                return None
            if not current:
                return None
            segments.append(current)
            current = []
        else:
            current.append(tok)

    if not current:
        return None
    segments.append(current)
    return segments


def _has_short_flag(arg: str, disallowed: frozenset[str]) -> bool:
    if not arg.startswith("-") or arg.startswith("--") or arg == "-":
        return False
    return any(ch in disallowed for ch in arg[1:])


def _is_readonly_sort(args: list[str]) -> bool:
    for arg in args:
        if arg == "--":
            break
        if arg == "--output" or arg.startswith("--output="):
            return False
        if _has_short_flag(arg, frozenset({"o"})):
            return False
    return True


def _is_readonly_tail(args: list[str]) -> bool:
    for arg in args:
        if arg == "--":
            break
        if arg == "--follow" or arg.startswith("--follow="):
            return False
        if _has_short_flag(arg, frozenset({"f", "F"})):
            return False
    return True


def _is_readonly_tree(args: list[str]) -> bool:
    for arg in args:
        if arg == "--":
            break
        if _has_short_flag(arg, frozenset({"o"})):
            return False
    return True


def _is_readonly_date(args: list[str]) -> bool:
    for arg in args:
        if arg == "--":
            break
        if arg == "--set" or arg.startswith("--set="):
            return False
        if _has_short_flag(arg, frozenset({"s"})):
            return False
    return True


def _is_readonly_uniq(args: list[str]) -> bool:
    """Allow `uniq` only when at most 1 positional arg is supplied (2nd is output file)."""
    positional = 0
    skip_next = False
    after_dd = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if not after_dd and arg == "--":
            after_dd = True
            continue
        if not after_dd and arg.startswith("-") and arg != "-":
            if arg in ("-f", "-s", "-w", "--skip-fields", "--skip-chars", "--check-chars"):
                skip_next = True
            continue
        positional += 1
        if positional > 1:
            return False
    return True


def _is_readonly_find(args: list[str]) -> bool:
    return not any(arg in _FIND_MUTATING_FLAGS for arg in args)


def _is_readonly_sed(args: list[str]) -> bool:
    """Allow `sed` strictly for read-only `-n '<range>p'` line slicing."""
    has_quiet = False
    scripts: list[str] = []
    i = 0
    n = len(args)
    while i < n:
        arg = args[i]
        if arg == "--":
            break
        if arg in ("--in-place", "--file") or arg.startswith(("--in-place=", "--file=")):
            return False
        if arg in ("--quiet", "--silent"):
            has_quiet = True
            i += 1
            continue
        if arg == "--expression":
            if i + 1 >= n:
                return False
            scripts.append(args[i + 1])
            i += 2
            continue
        if arg.startswith("--expression="):
            scripts.append(arg.split("=", 1)[1])
            i += 1
            continue
        if arg.startswith("--"):
            i += 1
            continue
        if arg.startswith("-") and arg != "-":
            flags = arg[1:]
            if "i" in flags or "f" in flags:
                return False
            if "n" in flags:
                has_quiet = True
            if "e" in flags:
                e_idx = flags.index("e")
                rest = flags[e_idx + 1 :]
                if rest:
                    scripts.append(rest)
                else:
                    if i + 1 >= n:
                        return False
                    scripts.append(args[i + 1])
                    i += 1
            i += 1
            continue
        if not scripts:
            scripts.append(arg)
        i += 1

    if not has_quiet or not scripts:
        return False
    return all(_SED_PRINT_SCRIPT_RE.match(s) is not None for s in scripts)


def _is_readonly_curl(args: list[str]) -> bool:
    """Allow `curl` strictly for read-only GET/HEAD requests writing to stdout."""
    i = 0
    n = len(args)
    while i < n:
        arg = args[i]
        if arg == "--":
            break
        if arg.startswith("--"):
            flag_name, has_eq, flag_val = arg.partition("=")
            if flag_name in _CURL_MUTATING_LONG_FLAGS:
                return False
            if flag_name == "--request":
                method = flag_val if has_eq else (args[i + 1] if i + 1 < n else "")
                if method.upper() not in _CURL_READONLY_METHODS:
                    return False
                if not has_eq:
                    i += 1
            elif not has_eq and flag_name in _CURL_SAFE_VALUE_LONG_FLAGS:
                i += 1
            i += 1
            continue

        if arg.startswith("-") and arg != "-":
            j = 1
            while j < len(arg):
                ch = arg[j]
                if ch in _CURL_MUTATING_SHORT_FLAGS:
                    return False
                if ch == "X":
                    attached = arg[j + 1 :]
                    method = attached if attached else (args[i + 1] if i + 1 < n else "")
                    if method.upper() not in _CURL_READONLY_METHODS:
                        return False
                    if not attached:
                        i += 1
                    break
                if ch in _CURL_SAFE_VALUE_SHORT_FLAGS:
                    if j + 1 == len(arg):
                        i += 1
                    break
                j += 1
            i += 1
            continue

        i += 1
    return True


def _is_readonly_pdftotext(args: list[str]) -> bool:
    """Allow `pdftotext` only when final positional argument is `-` (stdout)."""
    positionals: list[str] = []
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if arg in ("-f", "-l", "-r", "-x", "-y", "-W", "-H", "-enc", "-eol", "-opw", "-upw"):
            skip_next = True
            continue
        if arg.startswith("-") and arg != "-":
            continue
        positionals.append(arg)
    return len(positionals) >= 2 and positionals[-1] == "-"


def _is_readonly_env(args: list[str]) -> bool:
    return len(args) == 0


def _is_readonly_command(args: list[str]) -> bool:
    return len(args) >= 2 and args[0] in ("-v", "-V")


def _is_readonly_git(args: list[str]) -> bool:
    subcmd: str | None = None
    i = 0
    n = len(args)
    while i < n:
        arg = args[i]
        if subcmd is None:
            if arg == "-C":
                i += 2
                continue
            if arg in ("--no-pager",):
                i += 1
                continue
            if arg.startswith(("--git-dir=", "--work-tree=")):
                i += 1
                continue
            if arg.startswith("-"):
                return False
            subcmd = arg
            if subcmd not in _GIT_READONLY_SUBCOMMANDS:
                return False
        else:
            if arg in ("-o", "--output") or arg.startswith("--output="):
                return False
        i += 1
    return subcmd is not None


def _is_readonly_unzip(args: list[str]) -> bool:
    """Allow `unzip` strictly for read-only listing (`-l` / `-Z`) or stdout pipe (`-p`)."""
    has_ro_mode = False
    for arg in args:
        if arg == "--":
            break
        if arg in ("-d", "-o", "-n", "-u", "-f", "-j"):
            return False
        if arg.startswith("-") and arg != "-":
            flags = arg[1:]
            if any(ch in ("d", "o", "n", "u", "f", "j") for ch in flags):
                return False
            if any(ch in ("l", "p", "Z") for ch in flags):
                has_ro_mode = True
    return has_ro_mode


_VALIDATED_READONLY_HANDLERS: dict[str, Callable[[list[str]], bool]] = {
    "sort": _is_readonly_sort,
    "tail": _is_readonly_tail,
    "tree": _is_readonly_tree,
    "date": _is_readonly_date,
    "uniq": _is_readonly_uniq,
    "find": _is_readonly_find,
    "sed": _is_readonly_sed,
    "curl": _is_readonly_curl,
    "pdftotext": _is_readonly_pdftotext,
    "unzip": _is_readonly_unzip,
    "env": _is_readonly_env,
    "command": _is_readonly_command,
    "git": _is_readonly_git,
}


def _is_readonly_segment(words: list[str]) -> bool:
    if not words:
        return False
    exe = words[0]
    if not exe or "=" in exe or exe in ("{", "}"):
        return False

    if "/" in exe:
        if ".." in exe or not exe.startswith(_ALLOWED_BIN_PREFIXES):
            return False
        cmd = posixpath.basename(exe)
    else:
        cmd = exe

    args = words[1:]
    if cmd in _ALWAYS_READONLY_CMDS:
        return True
    handler = _VALIDATED_READONLY_HANDLERS.get(cmd)
    if handler is not None:
        return handler(args)
    return False


def is_readonly_shell_command(command: str) -> bool:
    """Return True iff `command` is provably a pure read-only shell inspection command."""
    if not isinstance(command, str):
        return False
    tokens = _tokenize_shell(command)
    if tokens is None:
        return False
    segments = _split_readonly_segments(tokens)
    if segments is None:
        return False
    return all(_is_readonly_segment(seg) for seg in segments)


def is_parallel_safe_tool_call(
    name: str,
    arguments: Mapping[str, Any] | None = None,
) -> bool:
    """Classify whether a tool call is safe to run concurrently with sibling reads.

    - `load_skill`, `inspect_image`: always `True`.
    - `gui_action`, `finish_task`, unknown tools: always `False`.
    - `run_shell`: `True` ONLY if `command` passes the conservative read-only allowlist.
    """
    if not isinstance(name, str) or not name:
        return False
    if name in _ALWAYS_PARALLEL_SAFE_TOOLS:
        return True
    if name in _NEVER_PARALLEL_SAFE_TOOLS:
        return False
    if name == "run_shell":
        if not isinstance(arguments, Mapping):
            return False
        cmd = arguments.get("command")
        return isinstance(cmd, str) and is_readonly_shell_command(cmd)
    return False


# =============================================================================
# Partitioning & async batch execution with error isolation
# =============================================================================


def _normalize_tool_call(
    raw: ToolCallItem | Mapping[str, Any] | tuple[str, dict[str, Any]],
    index: int,
) -> ToolCallItem:
    if isinstance(raw, ToolCallItem):
        return ToolCallItem(
            call_id=raw.call_id,
            name=raw.name,
            arguments=dict(raw.arguments),
            index=index,
        )
    if isinstance(raw, Mapping):
        args = raw.get("arguments")
        return ToolCallItem(
            call_id=str(raw.get("call_id") or raw.get("id") or f"call_{index}"),
            name=str(raw.get("name") or raw.get("function_name") or ""),
            arguments=dict(args) if isinstance(args, Mapping) else {},
            index=index,
        )
    if isinstance(raw, tuple) and len(raw) == 2:
        name, args = raw
        return ToolCallItem(
            call_id=f"call_{index}",
            name=str(name),
            arguments=dict(args) if isinstance(args, Mapping) else {},
            index=index,
        )
    raise TypeError(f"Unsupported tool call entry at index {index}: {type(raw).__name__}")


def partition_tool_calls(
    tool_calls: Sequence[ToolCallItem],
    *,
    enabled: bool = True,
    classifier: Callable[[str, Mapping[str, Any] | None], bool] = is_parallel_safe_tool_call,
) -> list[ExecutionGroup]:
    """Partition calls into contiguous parallel (`>=2` safe reads) and sequential barriers."""
    if not tool_calls:
        return []
    if not enabled:
        return [ExecutionGroup(mode="sequential", indices=(i,)) for i in range(len(tool_calls))]

    groups: list[ExecutionGroup] = []
    safe_run: list[int] = []

    def _flush_safe_run() -> None:
        if not safe_run:
            return
        if len(safe_run) >= 2:
            groups.append(ExecutionGroup(mode="parallel", indices=tuple(safe_run)))
        else:
            groups.append(ExecutionGroup(mode="sequential", indices=(safe_run[0],)))
        safe_run.clear()

    for idx, item in enumerate(tool_calls):
        if classifier(item.name, item.arguments):
            safe_run.append(idx)
        else:
            _flush_safe_run()
            groups.append(ExecutionGroup(mode="sequential", indices=(idx,)))

    _flush_safe_run()
    return groups


def _exception_to_tool_result(item: ToolCallItem, exc: BaseException) -> ToolResult:
    if isinstance(exc, (ValueError, TypeError)):
        msg = f"Invalid arguments for {item.name}: {exc}"
    else:
        msg = f"Tool execution error for {item.name}: {type(exc).__name__}: {exc}"
    return ToolResult(
        output=msg,
        is_error=True,
        metadata={
            "parallel_isolated_error": True,
            "exception_type": type(exc).__name__,
        },
    )


async def execute_tool_calls_batch(
    tool_calls: Sequence[ToolCallItem | Mapping[str, Any] | tuple[str, dict[str, Any]]],
    executor: Callable[[ToolCallItem], Awaitable[ToolResult] | ToolResult],
    *,
    enabled: bool = True,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    classifier: Callable[[str, Mapping[str, Any] | None], bool] = is_parallel_safe_tool_call,
    on_result: Callable[[ToolCallItem, ToolResult], None] | None = None,
    seen_image_keys: set[tuple[Any, ...]] | None = None,
    max_images_per_turn: int | None = None,
) -> BatchExecutionResult:
    """Execute one assistant turn's tool calls with barrier-safe read parallelism.

    - Preserves exact 1:1 original input ordering in `results`.
    - Runs contiguous `>= 2` parallel-safe read-only calls concurrently via
      `asyncio.gather(..., return_exceptions=True)` bounded by
      `asyncio.Semaphore(max_concurrency)`.
    - Non-parallel-safe calls (writes, GUI, `finish_task`, unknown tools) and
      isolated singletons run strictly sequentially as ordering barriers.
    - Isolates branch exceptions into `ToolResult(is_error=True)` without
      crashing the turn or dropping sibling results.
    - Optionally guards `inspect_image` (when `enabled=True` and `seen_image_keys`
      or `max_images_per_turn` is provided): blocks plain-text files, deduplicates
      identical `(path, page, crop_box, rotate_deg, enhance)` re-views, and caps
      new image loads per turn to avoid context bloat / TPM bursts.
    - If `on_result` is provided, invokes it in exact original index order
      after each execution group completes (so state transitions before any
      subsequent barrier remain 100% deterministic).
    """
    normalized = [_normalize_tool_call(raw, idx) for idx, raw in enumerate(tool_calls)]
    if not normalized:
        return BatchExecutionResult(results=[], stats=BatchExecutionStats(), group_plan=())

    groups = partition_tool_calls(normalized, enabled=enabled, classifier=classifier)
    results: list[ToolResult | None] = [None] * len(normalized)
    sem = asyncio.Semaphore(max(1, min(MAX_CONCURRENCY_CAP, int(max_concurrency))))

    # Pre-screen inspect_image calls when image guards are active
    prefilled: dict[int, ToolResult] = {}
    image_keys_by_idx: dict[int, tuple[Any, ...]] = {}
    dedup_image_calls = 0
    blocked_text_image_calls = 0
    deferred_image_calls = 0
    if enabled and (seen_image_keys is not None or max_images_per_turn is not None):
        turn_seen_keys: set[tuple[Any, ...]] = set(seen_image_keys) if seen_image_keys is not None else set()
        new_images_scheduled = 0
        img_cap = max(1, int(max_images_per_turn)) if max_images_per_turn is not None else None
        for idx, item in enumerate(normalized):
            if item.name != "inspect_image":
                continue
            raw_path = item.arguments.get("path")
            if _is_text_only_path(raw_path):
                blocked_text_image_calls += 1
                prefilled[idx] = ToolResult(
                    output=(
                        f"Blocked: {raw_path} là file văn bản thuần (text/csv/json), "
                        "KHÔNG dùng `inspect_image`. Hãy đọc toàn bộ file text trong 1 script Python qua `run_shell`."
                    ),
                    is_error=True,
                    metadata={"blocked_text_image": True},
                )
                continue
            img_key = make_inspect_image_key(item.arguments)
            is_redundant_auto_enhance = (
                img_key is not None
                and seen_image_keys is not None
                and img_key[2] is None  # no crop_box
                and img_key[3] == 0  # no rotate_deg
                and img_key[4] in ("auto", "none")
                and (img_key[0], img_key[1], None, 0, "none" if img_key[4] == "auto" else "auto") in turn_seen_keys
            )
            if img_key is not None and seen_image_keys is not None and (
                img_key in turn_seen_keys or is_redundant_auto_enhance
            ):
                dedup_image_calls += 1
                if is_redundant_auto_enhance:
                    dedup_msg = (
                        f"Dedup: ảnh toàn trang {img_key[0]} (page={img_key[1]}) đã xem trước đó; "
                        "không tải lại toàn trang chỉ để đổi `enhance='auto'`. Hãy đọc lại `canonical_state` / `/tmp/work_notes.json`, "
                        "hoặc truyền `crop_box` (phóng to vùng nhỏ) / `rotate_deg` / `enhance='red_stamp'` nếu cần soi chi tiết."
                    )
                else:
                    dedup_msg = (
                        f"Dedup: ảnh {img_key[0]} (page={img_key[1]}) đã được xem trước đó với cùng thông số. "
                        "Không tải lại để tiết kiệm token; hãy đọc lại `canonical_state` / `/tmp/work_notes.json`, "
                        "hoặc truyền `crop_box` (phóng to vùng cụ thể) / `rotate_deg` / `enhance='red_stamp'` nếu thực sự cần soi chi tiết."
                    )
                prefilled[idx] = ToolResult(
                    output=dedup_msg,
                    is_error=False,
                    metadata={"dedup_inspect_image": True},
                )
                continue
            if img_cap is not None and new_images_scheduled >= img_cap:
                deferred_image_calls += 1
                prefilled[idx] = ToolResult(
                    output=(
                        f"Deferred: giới hạn tối đa {img_cap} ảnh mới/lượt để tránh phình ngữ cảnh và quá tải TPM. "
                        "Hãy xử lý & lưu tóm tắt các ảnh trên vào `/tmp/` rồi mới xem tiếp nếu thực sự cần."
                    ),
                    is_error=False,
                    metadata={"deferred_image_burst": True},
                )
                continue
            new_images_scheduled += 1
            if img_key is not None:
                image_keys_by_idx[idx] = img_key
                if seen_image_keys is not None:
                    turn_seen_keys.add(img_key)

    parallel_batches = 0
    parallel_calls = 0
    sequential_calls = 0

    async def _invoke(item: ToolCallItem) -> ToolResult:
        if item.index in prefilled:
            return prefilled[item.index]
        try:
            maybe = executor(item)
            res = await maybe if inspect.isawaitable(maybe) else maybe
            if not isinstance(res, ToolResult):
                return ToolResult(
                    output=(
                        f"Tool execution error for {item.name}: "
                        f"unexpected result type {type(res).__name__}"
                    ),
                    is_error=True,
                    metadata={"parallel_isolated_error": True},
                )
            return res
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return _exception_to_tool_result(item, exc)

    async def _bounded_invoke(item: ToolCallItem) -> ToolResult:
        if item.index in prefilled:
            return prefilled[item.index]
        async with sem:
            return await _invoke(item)

    for group in groups:
        if group.mode == "parallel":
            exec_indices = [idx for idx in group.indices if idx not in prefilled]
            if len(exec_indices) >= 2:
                parallel_batches += 1
                parallel_calls += len(exec_indices)
            elif len(exec_indices) == 1:
                sequential_calls += 1
            raw_outcomes = await asyncio.gather(
                *(_bounded_invoke(normalized[idx]) for idx in group.indices),
                return_exceptions=True,
            )
            for idx, outcome in zip(group.indices, raw_outcomes):
                if isinstance(outcome, BaseException):
                    if isinstance(outcome, asyncio.CancelledError):
                        raise outcome
                    results[idx] = _exception_to_tool_result(normalized[idx], outcome)
                else:
                    results[idx] = outcome
        else:
            idx = group.indices[0]
            if idx not in prefilled:
                sequential_calls += 1
            results[idx] = await _invoke(normalized[idx])

        for idx in group.indices:
            res = results[idx]
            assert res is not None
            if (
                seen_image_keys is not None
                and idx in image_keys_by_idx
                and not res.is_error
            ):
                seen_image_keys.add(image_keys_by_idx[idx])
            if on_result is not None:
                on_result(normalized[idx], res)

    final_results = [r for r in results if r is not None]
    error_count = sum(1 for r in final_results if r.is_error)
    stats = BatchExecutionStats(
        parallel_batches=parallel_batches,
        parallel_calls=parallel_calls,
        sequential_calls=sequential_calls,
        error_count=error_count,
        dedup_image_calls=dedup_image_calls,
        blocked_text_image_calls=blocked_text_image_calls,
        deferred_image_calls=deferred_image_calls,
    )
    plan = tuple((g.mode, len(g.indices)) for g in groups)
    return BatchExecutionResult(results=final_results, stats=stats, group_plan=plan)
