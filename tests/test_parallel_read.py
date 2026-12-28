"""Tests for conservative parallel read-only tool execution (Issue #28 Parts 2 & 3)."""

from __future__ import annotations

import asyncio
import json
import pathlib
from types import SimpleNamespace
from typing import Any

import pytest

from track2_harness.agent import VNPTAgent
from track2_harness.llm_client import VNPTModelRegistry
from track2_harness.protocols import BootstrapInfo, ImagePayload, ToolResult
from track2_harness.tools.parallel import (
    PARALLEL_READ_ENV_VAR,
    BatchExecutionStats,
    ToolCallItem,
    execute_tool_calls_batch,
    is_parallel_safe_tool_call,
    is_readonly_shell_command,
    partition_tool_calls,
    resolve_max_concurrency,
    resolve_parallel_read_flag,
)


# =============================================================================
# Local test helpers (0 Docker, 0 API tokens)
# =============================================================================


def _make_resp(
    *,
    content: str | None = "",
    tool_calls: list[tuple[str, str, str | dict[str, Any]]] | None = None,
    finish_reason: str = "tool_calls",
) -> Any:
    tc_objs = []
    for cid, fname, args in tool_calls or []:
        raw_args = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
        tc_objs.append(
            SimpleNamespace(
                id=cid,
                function=SimpleNamespace(name=fname, arguments=raw_args),
            )
        )
    msg = SimpleNamespace(
        content=content,
        tool_calls=tc_objs if tool_calls is not None else [],
        reasoning_content=None,
    )
    usage = SimpleNamespace(
        prompt_tokens=100,
        completion_tokens=20,
        prompt_tokens_details=SimpleNamespace(cached_tokens=0),
    )
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish_reason)], usage=usage)


class FakeLLMClient:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.registry = VNPTModelRegistry(
            flash="vnptai-hackathon-2026/v-flash",
            swift="vnptai-hackathon-2026/v-swift",
            pro="vnptai-hackathon-2026/v-pro",
        )

    async def chat_completion(self, tier: str, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        snapshot = json.loads(json.dumps(messages, ensure_ascii=False))
        self.calls.append({"tier": tier, "messages": snapshot, **kwargs})
        if not self.responses:
            raise AssertionError("FakeLLMClient ran out of scripted responses")
        return self.responses.pop(0)


class FakeBootstrapper:
    async def inspect(self, env: Any) -> BootstrapInfo:
        return BootstrapInfo(
            cwd="/app",
            files_tree="/app/files/a.txt\n/app/files/b.txt",
            has_session_cookie=False,
            has_gui_token=False,
            has_x11_display=False,
            gui_mode="none",
            reachable_services=(),
            installed_tools={"curl": True},
            raw_summary="cwd=/app | gui_mode=none",
        )


class FakeSkillStore:
    def __init__(self) -> None:
        self.loaded: list[str] = []

    def list_skills(self) -> list[str]:
        return ["web_cookie_erp", "excel_libreoffice"]

    def load_skill(self, name: str) -> ToolResult:
        self.loaded.append(name)
        return ToolResult(output=f"skill:{name}", metadata={"skill": name})


class FakeVerifier:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def verify_outputs(
        self,
        env: Any,
        summary: str,
        instruction: str = "",
    ) -> ToolResult:
        self.calls.append(summary)
        return ToolResult(output="[finish_verify ok=True]\nVERIFY_OK", is_error=False)


class FakeContext:
    def __init__(self) -> None:
        self.n_input_tokens = 0
        self.n_output_tokens = 0
        self.n_cache_tokens = 0
        self.metadata: dict[str, Any] = {}


# =============================================================================
# 1. Conservative read-only classifier tests
# =============================================================================


@pytest.mark.parametrize(
    "tool_name,args,expected",
    [
        ("load_skill", {"name": "web_cookie_erp"}, True),
        ("load_skill", {}, True),
        ("inspect_image", {"path": "/app/files/doc.png", "page": 1}, True),
        ("gui_action", {"action": "screenshot"}, False),
        ("gui_action", {"action": "click", "x_norm": 500, "y_norm": 500}, False),
        ("finish_task", {"summary": "done"}, False),
        ("unknown_tool", {"x": 1}, False),
        ("", {}, False),
        ("run_shell", None, False),
        ("run_shell", {}, False),
        ("run_shell", {"command": ""}, False),
        ("run_shell", {"command": 123}, False),
    ],
)
def test_tool_level_parallel_safety_classification(
    tool_name: str, args: dict[str, Any] | None, expected: bool
) -> None:
    assert is_parallel_safe_tool_call(tool_name, args) is expected


@pytest.mark.parametrize(
    "cmd",
    [
        "ls -la /app/files",
        "cat /app/files/report.txt",
        "head -n 50 /app/files/data.csv",
        "tail -n 30 /app/files/app.log",
        "grep -rn 'total' /app/files | head -n 20",
        "find /app/files -maxdepth 3 -type f",
        "sed -n '1,40p' /app/files/doc.txt",
        "curl -s -b /tmp/cookies.txt http://erp.local/api/orders",
        "curl -s -X GET http://erp.local/api/orders | jq '.items'",
        "curl -s --request=HEAD http://erp.local/health",
        "curl -sSL -H 'Accept: application/json' http://erp.local/api/v1/list",
        "pdftotext /app/files/invoice.pdf - | head -n 40",
        "ls /app && cat /app/README.md",
        "wc -l /app/files/a.csv; sha256sum /app/files/a.csv",
        'echo "a > b" | wc -c',
        "grep '$(not_executed)' /app/files/a.txt",
        "/usr/bin/cat /app/files/a.txt",
        "sort -u /app/files/a.txt | uniq -c",
        "git -C /app status",
        "git log -n 5 --oneline",
        "pdfinfo /app/files/doc.pdf",
        "command -v pdftoppm",
        "env",
    ],
)
def test_readonly_shell_allowlist_accepts_pure_inspection(cmd: str) -> None:
    assert is_readonly_shell_command(cmd) is True
    assert is_parallel_safe_tool_call("run_shell", {"command": cmd}) is True


@pytest.mark.parametrize(
    "cmd",
    [
        # Output redirections
        "echo hi > /tmp/out.txt",
        "cat /app/a.txt >> /tmp/out.txt",
        "ls /app 2>/tmp/err.txt",
        "ls /app &>/tmp/all.txt",
        "ls /app >| /tmp/clobber.txt",
        "cat <<EOF",
        # Mutating binaries
        "rm -f /tmp/a.txt",
        "mv /tmp/a /tmp/b",
        "cp /app/a /app/output/a",
        "mkdir -p /app/output",
        "touch /tmp/flag",
        "cat /app/a.txt | tee /tmp/copy.txt",
        "chmod +x /tmp/run.sh",
        "chown root:root /tmp/run.sh",
        "ln -s /app/a /tmp/a",
        # Mutating flags on otherwise read-only commands
        "sed -i 's/foo/bar/g' /app/a.txt",
        "sed --in-place 's/foo/bar/' /app/a.txt",
        "sed -ni '1p' /app/a.txt",
        "sed '1w /tmp/leak.txt' /app/a.txt",
        "find /app -name '*.tmp' -delete",
        "find /app -exec rm {} \\;",
        "sort -o /tmp/sorted.txt /app/a.txt",
        "sort --output=/tmp/sorted.txt /app/a.txt",
        "uniq /app/a.txt /tmp/out.txt",
        "tail -f /var/log/app.log",
        "tail --follow /var/log/app.log",
        "tree -o /tmp/tree.txt /app",
        "date -s '2026-01-01'",
        "pdftotext /app/invoice.pdf",
        "pdftotext /app/invoice.pdf /tmp/invoice.txt",
        "env rm -f /tmp/x",
        "command rm -f /tmp/x",
        "git commit -m 'msg'",
        "git diff --output=/tmp/a.patch",
        # Mutating / file-writing curl
        "curl -X POST http://erp.local/api/orders",
        "curl -XPUT http://erp.local/api/orders/1",
        "curl --request=DELETE http://erp.local/api/orders/1",
        "curl -X PATCH http://erp.local/api/orders/1",
        "curl -d 'a=1' http://erp.local/api/orders",
        "curl --data-raw '{\"ok\":true}' http://erp.local/api/orders",
        "curl --json '{\"ok\":true}' http://erp.local/api/orders",
        "curl -F 'file=@/app/a.pdf' http://erp.local/upload",
        "curl -o /tmp/page.html http://erp.local/",
        "curl -sLo /tmp/page.html http://erp.local/",
        "curl -O http://erp.local/data.zip",
        "curl -c /tmp/cookies.txt http://erp.local/login",
        "curl -D /tmp/headers.txt http://erp.local/",
        # Scripting / office / untrusted / ambiguous binaries
        "python -c 'print(1)'",
        "python3 -c \"open('/tmp/x','w').write('1')\"",
        "libreoffice --headless --convert-to pdf /app/a.docx",
        "wget http://erp.local/file.pdf",
        "awk '{print $1}' /app/a.txt",
        "xargs ls",
        "/tmp/cat /app/a.txt",
        # Shell syntax traps
        "echo $(rm -f /tmp/x)",
        'echo "$(id)"',
        "echo `whoami`",
        "diff <(ls /app) <(ls /tmp)",
        "ls /app\nrm -f /tmp/x",
        "ls /app &",
        "(ls /app)",
        "ls /app && rm -f /tmp/x",
        "FOO=bar ls /app",
        "cat 'unclosed",
    ],
)
def test_readonly_shell_classifier_rejects_mutating_or_ambiguous(cmd: str) -> None:
    assert is_readonly_shell_command(cmd) is False
    assert is_parallel_safe_tool_call("run_shell", {"command": cmd}) is False


# =============================================================================
# 2. True concurrency proof & semaphore bounding
# =============================================================================


def test_parallel_read_calls_truly_overlap_and_preserve_order() -> None:
    async def _run() -> None:
        in_flight = 0
        max_in_flight = 0
        all_entered = asyncio.Event()
        finish_order: list[str] = []

        calls = [
            ToolCallItem("c0", "load_skill", {"name": "web_cookie_erp"}, index=0),
            ToolCallItem("c1", "inspect_image", {"path": "/app/1.png"}, index=1),
            ToolCallItem("c2", "run_shell", {"command": "cat /app/a.txt"}, index=2),
        ]

        async def executor(item: ToolCallItem) -> ToolResult:
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            if in_flight == 3:
                all_entered.set()
            # Would deadlock if executed sequentially!
            await asyncio.wait_for(all_entered.wait(), timeout=2.0)
            # Finish in reverse order to prove output ordering is preserved
            await asyncio.sleep((2 - item.index) * 0.02)
            finish_order.append(item.call_id)
            in_flight -= 1
            return ToolResult(output=f"out:{item.call_id}")

        batch = await execute_tool_calls_batch(calls, executor, enabled=True, max_concurrency=4)
        assert max_in_flight == 3
        assert finish_order == ["c2", "c1", "c0"]
        assert [r.output for r in batch.results] == ["out:c0", "out:c1", "out:c2"]
        assert batch.stats == BatchExecutionStats(
            parallel_batches=1,
            parallel_calls=3,
            sequential_calls=0,
            error_count=0,
        )
        assert batch.group_plan == (("parallel", 3),)

    asyncio.run(_run())


def test_parallel_batch_respects_max_concurrency_semaphore() -> None:
    async def _run() -> None:
        in_flight = 0
        max_in_flight = 0
        two_entered = asyncio.Event()

        calls = [
            ToolCallItem(f"c{i}", "run_shell", {"command": f"cat /app/f{i}.txt"}, index=i)
            for i in range(5)
        ]

        async def executor(item: ToolCallItem) -> ToolResult:
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            if in_flight >= 2:
                two_entered.set()
            await asyncio.wait_for(two_entered.wait(), timeout=2.0)
            await asyncio.sleep(0.02)
            in_flight -= 1
            return ToolResult(output=f"ok:{item.call_id}")

        batch = await execute_tool_calls_batch(calls, executor, enabled=True, max_concurrency=2)
        assert max_in_flight == 2
        assert [r.output for r in batch.results] == [f"ok:c{i}" for i in range(5)]
        assert batch.stats.parallel_batches == 1
        assert batch.stats.parallel_calls == 5

    asyncio.run(_run())


# =============================================================================
# 3. Strict sequential execution & mixed barrier ordering
# =============================================================================


def test_non_readonly_tools_run_strictly_sequentially() -> None:
    async def _run() -> None:
        in_flight = 0
        max_in_flight = 0
        timeline: list[str] = []

        calls = [
            ToolCallItem("w1", "run_shell", {"command": "rm -f /tmp/a"}, index=0),
            ToolCallItem("g1", "gui_action", {"action": "click", "x_norm": 100, "y_norm": 200}, index=1),
            ToolCallItem("f1", "finish_task", {"summary": "done"}, index=2),
        ]

        async def executor(item: ToolCallItem) -> ToolResult:
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            timeline.append(f"start:{item.call_id}")
            await asyncio.sleep(0.015)
            timeline.append(f"end:{item.call_id}")
            in_flight -= 1
            return ToolResult(output=f"done:{item.call_id}")

        batch = await execute_tool_calls_batch(calls, executor, enabled=True)
        assert max_in_flight == 1
        assert timeline == ["start:w1", "end:w1", "start:g1", "end:g1", "start:f1", "end:f1"]
        assert batch.stats == BatchExecutionStats(
            parallel_batches=0,
            parallel_calls=0,
            sequential_calls=3,
            error_count=0,
        )

    asyncio.run(_run())


def test_mixed_read_write_read_preserves_strict_barrier_ordering() -> None:
    async def _run() -> None:
        events: list[str] = []
        batch1_ready = asyncio.Event()
        batch2_ready = asyncio.Event()
        b1_active = 0
        b2_active = 0

        calls = [
            ToolCallItem("r1", "run_shell", {"command": "cat /app/1.txt"}, index=0),
            ToolCallItem("r2", "inspect_image", {"path": "/app/1.png"}, index=1),
            ToolCallItem("w1", "run_shell", {"command": "mkdir -p /app/output"}, index=2),
            ToolCallItem("r3", "load_skill", {"name": "web_cookie_erp"}, index=3),
            ToolCallItem("r4", "run_shell", {"command": "ls /app/output"}, index=4),
        ]

        async def executor(item: ToolCallItem) -> ToolResult:
            nonlocal b1_active, b2_active
            events.append(f"start:{item.call_id}")
            if item.call_id in ("r1", "r2"):
                b1_active += 1
                if b1_active == 2:
                    batch1_ready.set()
                await asyncio.wait_for(batch1_ready.wait(), timeout=2.0)
                await asyncio.sleep(0.01)
            elif item.call_id == "w1":
                await asyncio.sleep(0.01)
            elif item.call_id in ("r3", "r4"):
                b2_active += 1
                if b2_active == 2:
                    batch2_ready.set()
                await asyncio.wait_for(batch2_ready.wait(), timeout=2.0)
                await asyncio.sleep(0.01)
            events.append(f"end:{item.call_id}")
            return ToolResult(output=f"res:{item.call_id}")

        on_result_order: list[str] = []
        batch = await execute_tool_calls_batch(
            calls,
            executor,
            enabled=True,
            on_result=lambda item, _res: on_result_order.append(item.call_id),
        )

        # Verify barrier ordering: both r1 & r2 finished before w1 started
        w1_start = events.index("start:w1")
        w1_end = events.index("end:w1")
        assert events.index("end:r1") < w1_start
        assert events.index("end:r2") < w1_start
        # Verify barrier ordering: w1 finished before either r3 or r4 started
        assert w1_end < events.index("start:r3")
        assert w1_end < events.index("start:r4")

        assert on_result_order == ["r1", "r2", "w1", "r3", "r4"]
        assert [r.output for r in batch.results] == [
            "res:r1",
            "res:r2",
            "res:w1",
            "res:r3",
            "res:r4",
        ]
        assert batch.group_plan == (("parallel", 2), ("sequential", 1), ("parallel", 2))
        assert batch.stats == BatchExecutionStats(
            parallel_batches=2,
            parallel_calls=4,
            sequential_calls=1,
            error_count=0,
        )

    asyncio.run(_run())


def test_partition_singleton_read_is_sequential() -> None:
    calls = [
        ToolCallItem("w1", "run_shell", {"command": "touch /tmp/a"}, index=0),
        ToolCallItem("r1", "load_skill", {"name": "web_cookie_erp"}, index=1),
        ToolCallItem("w2", "finish_task", {"summary": "done"}, index=2),
    ]
    groups = partition_tool_calls(calls, enabled=True)
    assert [(g.mode, g.indices) for g in groups] == [
        ("sequential", (0,)),
        ("sequential", (1,)),
        ("sequential", (2,)),
    ]


# =============================================================================
# 4. Branch exception isolation
# =============================================================================


@pytest.mark.parametrize("enabled", [True, False])
def test_branch_exception_is_isolated_without_dropping_siblings(enabled: bool) -> None:
    async def _run() -> None:
        calls = [
            ToolCallItem("c0", "run_shell", {"command": "cat /app/a.txt"}, index=0),
            ToolCallItem("c1", "inspect_image", {"path": "/app/bad.png"}, index=1),
            ToolCallItem("c2", "load_skill", {"name": "web_cookie_erp"}, index=2),
            ToolCallItem("c3", "inspect_image", {"path": "/app/bad_arg.png"}, index=3),
        ]

        async def executor(item: ToolCallItem) -> ToolResult:
            await asyncio.sleep(0.01)
            if item.call_id == "c1":
                raise RuntimeError("transient read boom")
            if item.call_id == "c3":
                raise ValueError("bad crop_box")
            return ToolResult(output=f"ok:{item.call_id}", is_error=False)

        batch = await execute_tool_calls_batch(calls, executor, enabled=enabled)
        assert len(batch.results) == 4
        assert batch.results[0].is_error is False
        assert batch.results[0].output == "ok:c0"

        assert batch.results[1].is_error is True
        assert "RuntimeError" in batch.results[1].output
        assert "transient read boom" in batch.results[1].output

        assert batch.results[2].is_error is False
        assert batch.results[2].output == "ok:c2"

        assert batch.results[3].is_error is True
        assert "Invalid arguments for inspect_image: bad crop_box" in batch.results[3].output

        assert batch.stats.error_count == 2

    asyncio.run(_run())


# =============================================================================
# 5. Feature flag & env var resolution
# =============================================================================


def test_enabled_false_forces_strictly_sequential_execution() -> None:
    async def _run() -> None:
        in_flight = 0
        max_in_flight = 0
        order: list[str] = []

        calls = [
            ToolCallItem("r0", "load_skill", {"name": "web_cookie_erp"}, index=0),
            ToolCallItem("r1", "inspect_image", {"path": "/app/1.png"}, index=1),
            ToolCallItem("r2", "run_shell", {"command": "ls /app"}, index=2),
        ]

        async def executor(item: ToolCallItem) -> ToolResult:
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            order.append(f"start:{item.call_id}")
            await asyncio.sleep(0.01)
            order.append(f"end:{item.call_id}")
            in_flight -= 1
            return ToolResult(output=f"seq:{item.call_id}")

        batch = await execute_tool_calls_batch(calls, executor, enabled=False)
        assert max_in_flight == 1
        assert order == ["start:r0", "end:r0", "start:r1", "end:r1", "start:r2", "end:r2"]
        assert batch.stats == BatchExecutionStats(
            parallel_batches=0,
            parallel_calls=0,
            sequential_calls=3,
            error_count=0,
        )

    asyncio.run(_run())


def test_env_flag_override_and_explicit_precedence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.delenv(PARALLEL_READ_ENV_VAR, raising=False)
    assert resolve_parallel_read_flag(None) is True
    assert VNPTAgent(logs_dir=tmp_path).enable_parallel_read_tools is True

    monkeypatch.setenv(PARALLEL_READ_ENV_VAR, "0")
    assert resolve_parallel_read_flag(None) is False
    assert VNPTAgent(logs_dir=tmp_path).enable_parallel_read_tools is False
    # Explicit constructor arg overrides env var
    assert VNPTAgent(logs_dir=tmp_path, enable_parallel_read_tools=True).enable_parallel_read_tools is True

    monkeypatch.setenv(PARALLEL_READ_ENV_VAR, "false")
    assert resolve_parallel_read_flag(None) is False

    monkeypatch.setenv(PARALLEL_READ_ENV_VAR, "1")
    assert resolve_parallel_read_flag(None) is True
    assert VNPTAgent(logs_dir=tmp_path, enable_parallel_read_tools=False).enable_parallel_read_tools is False


# =============================================================================
# 6. VNPTAgent integration tests
# =============================================================================


def test_vnpt_agent_parallel_reads_overlap_and_preserve_trajectory_and_image_order(
    tmp_path: pathlib.Path,
) -> None:
    async def _run() -> None:
        in_flight = 0
        max_in_flight = 0
        all_four_entered = asyncio.Event()

        class ConcurrentVisionTool:
            async def inspect_image(
                self,
                env: Any,
                path: str,
                page: int = 1,
                crop_box: tuple[int, int, int, int] | None = None,
            ) -> ToolResult:
                nonlocal in_flight, max_in_flight
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                if in_flight == 4:
                    all_four_entered.set()
                await asyncio.wait_for(all_four_entered.wait(), timeout=2.0)
                # Make img1 slower than img2 to prove ordering is preserved
                await asyncio.sleep(0.03 if "1.png" in path else 0.005)
                in_flight -= 1
                img = ImagePayload(
                    media_type="image/png",
                    base64_data="AAAA" if "1.png" in path else "BBBB",
                    width=100,
                    height=100,
                    source_ref=path,
                )
                return ToolResult(output=f"viewed:{path}", images=(img,))

        class ConcurrentShellTool:
            async def run(self, env: Any, command: str, timeout_sec: int = 60) -> ToolResult:
                nonlocal in_flight, max_in_flight
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                if in_flight == 4:
                    all_four_entered.set()
                await asyncio.wait_for(all_four_entered.wait(), timeout=2.0)
                await asyncio.sleep(0.025 if "a.txt" in command else 0.005)
                in_flight -= 1
                return ToolResult(output=f"[exit_code=0]\nran:{command}")

        llm = FakeLLMClient(
            [
                _make_resp(
                    content="Inspecting images and files in parallel",
                    tool_calls=[
                        ("c1", "inspect_image", {"path": "/app/files/1.png"}),
                        ("c2", "inspect_image", {"path": "/app/files/2.png"}),
                        ("c3", "run_shell", {"command": "cat /app/files/a.txt"}),
                        ("c4", "run_shell", {"command": "cat /app/files/b.txt"}),
                    ],
                ),
                _make_resp(
                    content="Done",
                    tool_calls=[("c5", "finish_task", {"summary": "all verified"})],
                ),
            ]
        )

        agent = VNPTAgent(
            logs_dir=tmp_path,
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=ConcurrentShellTool(),
            vision_tool=ConcurrentVisionTool(),
            skill_store=FakeSkillStore(),
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
            enable_parallel_read_tools=True,
        )
        ctx = FakeContext()
        await agent.run("Read all files and finish", environment=object(), context=ctx)

        assert max_in_flight == 4
        assert ctx.metadata["finished"] is True
        assert ctx.metadata["parallel_read_batches"] == 1
        assert ctx.metadata["parallel_read_calls"] == 4
        assert ctx.metadata["sequential_tool_calls"] == 1

        # Verify step 2 LLM messages received tool results & images in EXACT original order
        step2_msgs = llm.calls[1]["messages"]
        tool_msgs = [m for m in step2_msgs if m.get("role") == "tool"]
        assert [(m["tool_call_id"], m["content"]) for m in tool_msgs] == [
            ("c1", "viewed:/app/files/1.png"),
            ("c2", "viewed:/app/files/2.png"),
            ("c3", "[exit_code=0]\nran:cat /app/files/a.txt"),
            ("c4", "[exit_code=0]\nran:cat /app/files/b.txt"),
        ]
        # Multimodal user message preserves image order (1.png before 2.png)
        img_user_msg = step2_msgs[-1]
        assert img_user_msg["role"] == "user"
        text_labels = [p["text"] for p in img_user_msg["content"] if p.get("type") == "text"]
        assert text_labels[:2] == [
            "[Image from inspect_image: /app/files/1.png]",
            "[Image from inspect_image: /app/files/2.png]",
        ]

        # Verify ATIF trajectory preserves exact observation order
        traj = json.loads((tmp_path / "trajectory.json").read_text(encoding="utf-8"))
        step1_agent = [s for s in traj["steps"] if s["source"] == "agent"][0]
        obs_ids = [r["source_call_id"] for r in step1_agent["observation"]["results"]]
        assert obs_ids == ["c1", "c2", "c3", "c4"]

    asyncio.run(_run())


def test_vnpt_agent_mixed_barrier_mutation_guard_and_exception_isolation(
    tmp_path: pathlib.Path,
) -> None:
    async def _run() -> None:
        events: list[str] = []
        read_pair_entered = asyncio.Event()
        pair_active = 0

        class MixedShellTool:
            async def run(self, env: Any, command: str, timeout_sec: int = 60) -> ToolResult:
                nonlocal pair_active
                events.append(f"start:{command}")
                if command in ("cat /app/1.txt", "cat /app/2.txt"):
                    pair_active += 1
                    if pair_active == 2:
                        read_pair_entered.set()
                    await asyncio.wait_for(read_pair_entered.wait(), timeout=2.0)
                    await asyncio.sleep(0.01)
                elif command == "cat /app/explode.txt":
                    events.append(f"raise:{command}")
                    raise RuntimeError("boom reading explode.txt")
                else:
                    await asyncio.sleep(0.005)
                events.append(f"end:{command}")
                return ToolResult(output=f"[exit_code=0]\n{command}")

        verifier = FakeVerifier()
        llm = FakeLLMClient(
            [
                # Step 1 (pro): mixed [read1, read2, write] -> write waits for both reads
                _make_resp(
                    tool_calls=[
                        ("s1_r1", "run_shell", {"command": "cat /app/1.txt"}),
                        ("s1_r2", "run_shell", {"command": "cat /app/2.txt"}),
                        ("s1_w1", "run_shell", {"command": "mkdir -p /app/output"}),
                    ]
                ),
                # Step 2 (swift): [read_explode, read_ok, finish_task]
                # Error in read_explode is isolated; read_ok still succeeds; finish_task blocked by turn_had_error!
                _make_resp(
                    tool_calls=[
                        ("s2_r1", "run_shell", {"command": "cat /app/explode.txt"}),
                        ("s2_r2", "run_shell", {"command": "ls /app/output"}),
                        ("s2_f1", "finish_task", {"summary": "attempt finish"}),
                    ]
                ),
                # Step 3 (swift): pre-commit hold still triggers cleanly on external HTTP POST
                _make_resp(
                    tool_calls=[
                        ("s3_r1", "run_shell", {"command": "ls /app/output"}),
                        (
                            "s3_m1",
                            "run_shell",
                            {"command": "curl -s -X POST http://erp.local/api/submit -d '{}'"},
                        ),
                    ]
                ),
                # Step 4 (pro via pre-commit hold): execute finish_task cleanly
                _make_resp(
                    tool_calls=[("s4_f1", "finish_task", {"summary": "final ok"})]
                ),
            ]
        )

        agent = VNPTAgent(
            logs_dir=tmp_path,
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=MixedShellTool(),
            skill_store=FakeSkillStore(),
            verifier=verifier,
            enable_pre_commit_hold=True,
            enable_pre_finish_audit=False,
            enable_parallel_read_tools=True,
        )
        ctx = FakeContext()
        await agent.run("Complete workflow", environment=object(), context=ctx)

        assert ctx.metadata["finished"] is True
        assert ctx.metadata["pre_commit_hold_used"] is True
        # Step 1 barrier check: both reads finished strictly before mkdir started
        mkdir_start = events.index("start:mkdir -p /app/output")
        assert events.index("end:cat /app/1.txt") < mkdir_start
        assert events.index("end:cat /app/2.txt") < mkdir_start

        # Step 2 check: read_explode isolated, ls succeeded, finish_task rejected BEFORE verifier called
        step3_msgs = llm.calls[2]["messages"]
        s2_tools = {m["tool_call_id"]: m["content"] for m in step3_msgs if m.get("role") == "tool"}
        assert "RuntimeError: boom reading explode.txt" in s2_tools["s2_r1"]
        assert "ls /app/output" in s2_tools["s2_r2"]
        assert "Earlier tool in this turn failed" in s2_tools["s2_f1"]

        # Step 3 check: pre-commit hold held the POST mutation
        step4_msgs = llm.calls[3]["messages"]
        s3_tools = {m["tool_call_id"]: m["content"] for m in step4_msgs if m.get("role") == "tool"}
        assert "[PRE-COMMIT HOLD]" in s3_tools["s3_m1"]
        assert len(verifier.calls) == 1
        assert verifier.calls == ["final ok"]

    asyncio.run(_run())


def test_vnpt_agent_feature_flag_off_disables_parallelism(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _run() -> None:
        in_flight = 0
        max_in_flight = 0

        class TrackingShellTool:
            async def run(self, env: Any, command: str, timeout_sec: int = 60) -> ToolResult:
                nonlocal in_flight, max_in_flight
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                await asyncio.sleep(0.015)
                in_flight -= 1
                return ToolResult(output=f"[exit_code=0]\n{command}")

        monkeypatch.setenv(PARALLEL_READ_ENV_VAR, "0")
        llm = FakeLLMClient(
            [
                _make_resp(
                    tool_calls=[
                        ("c1", "run_shell", {"command": "cat /app/a.txt"}),
                        ("c2", "run_shell", {"command": "cat /app/b.txt"}),
                        ("c3", "run_shell", {"command": "ls /app"}),
                    ]
                ),
                _make_resp(
                    tool_calls=[("c4", "finish_task", {"summary": "done"})]
                ),
            ]
        )

        agent = VNPTAgent(
            logs_dir=tmp_path,
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=TrackingShellTool(),
            skill_store=FakeSkillStore(),
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
        )
        assert agent.enable_parallel_read_tools is False
        ctx = FakeContext()
        await agent.run("Sequential check", environment=object(), context=ctx)

        assert max_in_flight == 1
        assert ctx.metadata["finished"] is True
        assert ctx.metadata["parallel_read_batches"] == 0
        assert ctx.metadata["parallel_read_calls"] == 0
        assert ctx.metadata["sequential_tool_calls"] == 4

    asyncio.run(_run())


def test_hostname_not_classified_as_readonly_shell():
    assert is_parallel_safe_tool_call("run_shell", {"command": "hostname new-node"}) is False
    assert is_parallel_safe_tool_call("run_shell", {"command": "hostname"}) is False


def test_inspect_image_guards_text_dedup_zoom_and_burst_cap():
    async def _run():
        executed: list[tuple[str, int, object, str]] = []
        seen: set[tuple[object, ...]] = set()

        async def _exec(item: ToolCallItem) -> ToolResult:
            p = str(item.arguments.get("path", ""))
            pg = int(item.arguments.get("page", 1))
            cb = item.arguments.get("crop_box")
            enh = str(item.arguments.get("enhance", "none"))
            executed.append((p, pg, cb, enh))
            if p.endswith("transient_err.png"):
                return ToolResult(output="temporary failure", is_error=True)
            return ToolResult(output=f"ok:{p}:p{pg}")

        # Turn 1: text/docx files (blocked), 4 unique images (executed), 1 duplicate in same turn (dedup), 1 overflow (deferred)
        turn1 = [
            ToolCallItem("t0", "inspect_image", {"path": "/app/notes.txt"}, 0),
            ToolCallItem("t0b", "inspect_image", {"path": "/app/hop_dong.docx"}, 1),
            ToolCallItem("t1", "inspect_image", {"path": "/app/a.png", "page": 1}, 2),
            ToolCallItem("t2", "inspect_image", {"path": "/app/a.png", "page": 1}, 3),  # same-turn dup
            ToolCallItem("t3", "inspect_image", {"path": "/app/b.pdf", "page": 1}, 4),
            ToolCallItem("t4", "inspect_image", {"path": "/app/c.pdf", "page": 1}, 5),
            ToolCallItem("t5", "inspect_image", {"path": "/app/transient_err.png", "page": 1}, 6),
            ToolCallItem("t6", "inspect_image", {"path": "/app/d.png", "page": 1}, 7),  # 5th new -> deferred
        ]
        out1 = await execute_tool_calls_batch(
            turn1,
            _exec,
            enabled=True,
            max_concurrency=4,
            seen_image_keys=seen,
            max_images_per_turn=4,
        )
        assert len(out1.results) == 8
        assert out1.results[0].is_error and out1.results[0].metadata.get("blocked_text_image") is True
        assert out1.results[1].is_error and out1.results[1].metadata.get("blocked_text_image") is True
        assert out1.results[2].output == "ok:/app/a.png:p1"
        assert out1.results[3].metadata.get("dedup_inspect_image") is True
        assert out1.results[7].metadata.get("deferred_image_burst") is True
        assert out1.stats.blocked_text_image_calls == 2
        assert out1.stats.dedup_image_calls == 1
        assert out1.stats.deferred_image_calls == 1
        assert len(executed) == 4

        # Turn 2: re-viewing exact same a.png OR redundant full-page enhance='auto' is deduped,
        # BUT zooming a.png with crop_box, enhance='red_stamp', brand-new auto-enhance, OR retrying transient_err.png IS allowed
        turn2 = [
            ToolCallItem("t7", "inspect_image", {"path": "/app/a.png", "page": 1}, 0),  # cross-turn dup
            ToolCallItem("t7b", "inspect_image", {"path": "/app/a.png", "page": 1, "enhance": "auto"}, 1),  # redundant auto-enhance
            ToolCallItem("t8", "inspect_image", {"path": "/app/a.png", "page": 1, "crop_box": [10, 10, 200, 200], "enhance": "red_stamp"}, 2),
            ToolCallItem("t8b", "inspect_image", {"path": "/app/new_auto.png", "page": 1, "enhance": "auto"}, 3),
            ToolCallItem("t9", "inspect_image", {"path": "/app/transient_err.png", "page": 1}, 4),
        ]
        out2 = await execute_tool_calls_batch(
            turn2,
            _exec,
            enabled=True,
            max_concurrency=4,
            seen_image_keys=seen,
            max_images_per_turn=4,
        )
        assert out2.results[0].metadata.get("dedup_inspect_image") is True
        assert out2.results[1].metadata.get("dedup_inspect_image") is True
        assert out2.results[2].output == "ok:/app/a.png:p1"
        assert out2.results[3].output == "ok:/app/new_auto.png:p1"
        assert out2.results[4].is_error is True  # retried because Turn 1 failed
        assert out2.stats.dedup_image_calls == 2
        assert len(executed) == 7

    asyncio.run(_run())


def test_option_a3_selective_barrier_invalidation_and_two_view_cap():
    """Verify Issue #41 Option A3:
    1) Same-turn & cross-turn visual mutations (shell cp/python/GUI click) invalidate active image cache
       so overwritten PNG/PDF files are re-opened without false dedup.
    2) Non-visual mutations (echo log, writing /tmp/work_notes.json, load_skill, ls) preserve cache.
    3) Hard cap of 2 exact full-page views per (path, page) prevents 100K-token loops, while
       crop_box / rotate_deg / enhance='red_stamp' ALWAYS remain permitted.
    4) Per-turn image cap (4) spans all execution groups (0 burst > 4 images/turn).
    5) Exact 1:1 result ordering & retry after failed inspect_image across groups.
    """
    async def _run() -> None:
        seen: set[tuple[Any, ...]] = set()
        executed: list[tuple[str, str]] = []
        fail_once = {"/app/flaky.png": True}

        async def _exec(item: ToolCallItem) -> ToolResult:
            if item.name == "inspect_image":
                p = str(item.arguments["path"])
                executed.append(("inspect_image", p))
                if fail_once.get(p):
                    fail_once[p] = False
                    return ToolResult(output="transient error", is_error=True)
                return ToolResult(output=f"view:{p}")
            executed.append((item.name, str(item.arguments.get("command") or item.arguments.get("action") or item.arguments.get("name"))))
            return ToolResult(output="ok")

        # 1) Same-turn [inspect -> shell cp overwrite -> inspect] MUST re-open overwritten image (view #2)
        t1 = [
            ToolCallItem("c0", "inspect_image", {"path": "/app/out.png", "page": 1}, 0),
            ToolCallItem("c1", "run_shell", {"command": "cp /tmp/new.png /app/out.png"}, 1),
            ToolCallItem("c2", "inspect_image", {"path": "/app/out.png", "page": 1}, 2),
        ]
        r1 = await execute_tool_calls_batch(t1, _exec, enabled=True, seen_image_keys=seen, max_images_per_turn=4)
        assert [r.output for r in r1.results] == ["view:/app/out.png", "ok", "view:/app/out.png"]
        assert r1.stats.dedup_image_calls == 0

        # 2) Even after another visual mutation, 3rd exact full-page view of /app/out.png hits hard cap (=2),
        #    BUT crop_box zoom and enhance='red_stamp' are STILL allowed!
        t2 = [
            ToolCallItem("c3", "run_shell", {"command": "python3 -c \"open('/app/out.png','wb').write(b'x')\""}, 0),
            ToolCallItem("c4", "inspect_image", {"path": "/app/out.png", "page": 1}, 1),
            ToolCallItem("c5", "inspect_image", {"path": "/app/out.png", "page": 1, "crop_box": [0, 0, 100, 100]}, 2),
            ToolCallItem("c6", "inspect_image", {"path": "/app/out.png", "page": 1, "enhance": "red_stamp"}, 3),
        ]
        r2 = await execute_tool_calls_batch(t2, _exec, enabled=True, seen_image_keys=seen, max_images_per_turn=4)
        assert r2.results[1].metadata.get("dedup_inspect_image") is True
        assert "giới hạn 2 lần" in r2.results[1].output
        assert r2.results[2].output == "view:/app/out.png"
        assert r2.results[3].output == "view:/app/out.png"

        # 3) Non-visual mutations (echo log, writing /tmp/work_notes.json, ls, load_skill, gui screenshot) KEEP cache!
        t3 = [
            ToolCallItem("n0", "inspect_image", {"path": "/app/doc.pdf", "page": 1}, 0),
            ToolCallItem("n1", "run_shell", {"command": "echo done >> /tmp/log.txt"}, 1),
            ToolCallItem("n2", "run_shell", {"command": "python3 -c \"import json,os; open('/tmp/work_notes.json.t','w').write('{}'); os.replace('/tmp/work_notes.json.t','/tmp/work_notes.json')\""}, 2),
            ToolCallItem("n3", "run_shell", {"command": "ls /app"}, 3),
            ToolCallItem("n4", "load_skill", {"name": "web_cookie_erp"}, 4),
            ToolCallItem("n5", "gui_action", {"action": "screenshot"}, 5),
            ToolCallItem("n6", "inspect_image", {"path": "/app/doc.pdf", "page": 1}, 6),
        ]
        r3 = await execute_tool_calls_batch(t3, _exec, enabled=True, seen_image_keys=seen, max_images_per_turn=4)
        assert r3.results[0].output == "view:/app/doc.pdf"
        assert r3.results[6].metadata.get("dedup_inspect_image") is True

        # 4) GUI mutating click in previous turn invalidates cache -> next turn can re-open /app/doc.pdf (view #2)
        t4 = [ToolCallItem("g0", "gui_action", {"action": "click", "x_norm": 500, "y_norm": 500}, 0)]
        await execute_tool_calls_batch(t4, _exec, enabled=True, seen_image_keys=seen, max_images_per_turn=4)
        t5 = [ToolCallItem("g1", "inspect_image", {"path": "/app/doc.pdf", "page": 1}, 0)]
        r5 = await execute_tool_calls_batch(t5, _exec, enabled=True, seen_image_keys=seen, max_images_per_turn=4)
        assert r5.results[0].output == "view:/app/doc.pdf"
        assert r5.stats.dedup_image_calls == 0

        # 5) Failed inspect_image in group 1 followed by barrier and retry in group 2 succeeds (not falsely deduped)
        t6 = [
            ToolCallItem("f0", "inspect_image", {"path": "/app/flaky.png", "page": 1}, 0),
            ToolCallItem("f1", "run_shell", {"command": "mkdir -p /tmp/x"}, 1),
            ToolCallItem("f2", "inspect_image", {"path": "/app/flaky.png", "page": 1}, 2),
        ]
        r6 = await execute_tool_calls_batch(t6, _exec, enabled=True, seen_image_keys=seen, max_images_per_turn=4)
        assert r6.results[0].is_error is True
        assert r6.results[2].output == "view:/app/flaky.png" and not r6.results[2].is_error

        # 6) Burst cap of 4 images/turn holds ACROSS multiple groups separated by a mutation barrier
        t7 = [
            ToolCallItem("b0", "inspect_image", {"path": "/app/p1.png"}, 0),
            ToolCallItem("b1", "inspect_image", {"path": "/app/p2.png"}, 1),
            ToolCallItem("b2", "run_shell", {"command": "cp /tmp/a.png /tmp/b.png"}, 2),
            ToolCallItem("b3", "inspect_image", {"path": "/app/p3.png"}, 3),
            ToolCallItem("b4", "inspect_image", {"path": "/app/p4.png"}, 4),
            ToolCallItem("b5", "inspect_image", {"path": "/app/p5.png"}, 5),  # 5th across groups -> deferred!
        ]
        r7 = await execute_tool_calls_batch(t7, _exec, enabled=True, seen_image_keys=seen, max_images_per_turn=4)
        assert r7.results[0].output == "view:/app/p1.png"
        assert r7.results[4].output == "view:/app/p4.png"
        assert r7.results[5].metadata.get("deferred_image_burst") is True
        assert r7.stats.deferred_image_calls == 1

    asyncio.run(_run())


@pytest.mark.parametrize(
    "cmd,expected",
    [
        ("unzip -l /app/files/doc.docx", True),
        ("unzip -p /app/files/doc.docx word/document.xml", True),
        ("unzip -Z1 /app/files/doc.docx", True),
        ("unzip /app/files/doc.docx", False),
        ("unzip -o -q /app/files/doc.docx -d /tmp/out", False),
        ("unzip -l -d /tmp/out /app/files/doc.docx", False),
        ("curl --libcurl /tmp/x.c http://shop.local", False),
        ("curl --alt-svc /tmp/alt.txt http://shop.local", False),
        ("curl --hsts /tmp/hsts.txt http://shop.local", False),
        ("curl --stderr /tmp/err.txt http://shop.local", False),
        ("curl $FLAGS http://shop.local", False),
        ("cat ${TARGET_FILE}", False),
        ('echo "$SECRET_VAR"', False),
        ("grep '^end$' /app/files/a.txt", True),
    ],
)
def test_unzip_curl_and_var_expansion_readonly_classification(cmd: str, expected: bool):
    assert is_readonly_shell_command(cmd) is expected


def test_max_concurrency_upper_clamp_and_symmetric_auto_dedup():
    assert resolve_max_concurrency(999) == 16
    assert resolve_max_concurrency(0) == 1

    async def _run() -> None:
        seen: set[tuple[Any, ...]] = set()
        executed: list[tuple[str, str]] = []

        async def _exec(item: ToolCallItem) -> ToolResult:
            executed.append((str(item.arguments["path"]), str(item.arguments.get("enhance", "none"))))
            return ToolResult(output="ok")

        t1 = [ToolCallItem("a1", "inspect_image", {"path": "/app/scan.png", "enhance": "auto"}, 0)]
        r1 = await execute_tool_calls_batch(t1, _exec, enabled=True, seen_image_keys=seen, max_images_per_turn=4)
        assert not r1.results[0].is_error and len(executed) == 1

        # Re-viewing same full-page image with enhance="none" after enhance="auto" is symmetrically deduped
        t2 = [ToolCallItem("a2", "inspect_image", {"path": "/app/scan.png"}, 0)]
        r2 = await execute_tool_calls_batch(t2, _exec, enabled=True, seen_image_keys=seen, max_images_per_turn=4)
        assert r2.results[0].metadata.get("dedup_inspect_image") is True
        assert len(executed) == 1

    asyncio.run(_run())
