"""Shared MockEnvironment fixture so all 5 members can unit-test without Docker or API quota."""

from __future__ import annotations

import pathlib
import shutil
from typing import Callable

import pytest

from track2_harness.protocols import ExecResult


class MockEnvironment:
    """In-memory `EnvAdapter` recording commands and serving deterministic fake outputs."""

    def __init__(self, tmp_path: pathlib.Path | None = None) -> None:
        self.tmp_path = tmp_path
        self.commands: list[tuple[str, int | None]] = []
        self.handlers: list[tuple[str, Callable[[str], ExecResult]]] = []
        self.files: dict[str, pathlib.Path] = {}
        self.default_result = ExecResult(stdout="", stderr="", exit_code=0)

    def when(self, substring: str, result: ExecResult | Callable[[str], ExecResult]) -> None:
        if callable(result):
            self.handlers.append((substring, result))
        else:
            self.handlers.append((substring, lambda _cmd, r=result: r))

    async def exec(self, command: str, timeout_sec: int | None = None) -> ExecResult:
        self.commands.append((command, timeout_sec))
        for needle, fn in self.handlers:
            if needle in command:
                return fn(command)
        return self.default_result

    async def upload_file(self, source_path: str, target_path: str) -> None:
        self.files[target_path] = pathlib.Path(source_path)

    async def download_file(self, source_path: str, target_path: str) -> None:
        if source_path not in self.files:
            raise FileNotFoundError(f"Mock remote file not found: {source_path}")
        shutil.copy2(self.files[source_path], target_path)


@pytest.fixture
def mock_env(tmp_path: pathlib.Path) -> MockEnvironment:
    return MockEnvironment(tmp_path=tmp_path)
