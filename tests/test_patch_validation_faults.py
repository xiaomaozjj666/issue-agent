"""patch_validation 故障路径回归：输出截断、进程树终止与超时兜底。"""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.patch_validation import _read_limited, _run_command, _terminate_process


class _FakeStream:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    async def read(self, _size: int) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""


@pytest.mark.asyncio
async def test_read_limited_truncates_and_flags() -> None:
    text, truncated = await _read_limited(cast(asyncio.StreamReader, _FakeStream([b"abcdef", b"ghij"])), 4)
    assert text == "abcd"
    assert truncated is True


@pytest.mark.asyncio
async def test_read_limited_none_stream() -> None:
    text, truncated = await _read_limited(None, 4)
    assert text == ""
    assert truncated is False


@pytest.mark.asyncio
async def test_read_limited_exact_limit_is_not_truncated() -> None:
    text, truncated = await _read_limited(cast(asyncio.StreamReader, _FakeStream([b"abcd"])), 4)
    assert text == "abcd"
    assert truncated is False


@pytest.mark.asyncio
async def test_terminate_process_noop_when_already_exited() -> None:
    process = SimpleNamespace(returncode=0)
    await _terminate_process(cast(asyncio.subprocess.Process, process))  # 不访问 pid / wait，直接返回


@pytest.mark.asyncio
async def test_terminate_process_windows_taskkill_and_kill_fallback() -> None:
    """Windows 进程树 taskkill 后 wait 仍超时：兜底 process.kill() 并再次等待。"""

    async def _wait() -> int:
        return 0

    process = SimpleNamespace(returncode=None, pid=12345, wait=_wait, kill=MagicMock())

    def _wait_for_side_effect(awaitable, *, timeout):
        # 关闭未消费的协程，避免 "coroutine was never awaited" 告警
        if asyncio.iscoroutine(awaitable):
            awaitable.close()
        raise TimeoutError

    with (
        patch("app.patch_validation.os.name", "nt"),
        patch("app.patch_validation.subprocess.run") as run_mock,
        patch("app.patch_validation.asyncio.wait_for", AsyncMock(side_effect=_wait_for_side_effect)),
    ):
        await _terminate_process(cast(asyncio.subprocess.Process, process))
    run_mock.assert_called_once_with(
        ["taskkill", "/PID", "12345", "/T", "/F"],
        capture_output=True,
        timeout=5,
        check=False,
    )
    process.kill.assert_called_once_with()


@pytest.mark.asyncio
async def test_run_command_timeout_terminates_process_tree() -> None:
    """命令超时：标记 timeout、exit_code=None，并进入进程树终止路径。"""
    process = SimpleNamespace(
        returncode=None,
        pid=999,
        stdout=_FakeStream([]),
        stderr=_FakeStream([]),
    )

    async def _wait() -> int:
        await asyncio.sleep(5)
        return 0

    process.wait = _wait
    with (
        patch("app.patch_validation.asyncio.create_subprocess_shell", AsyncMock(return_value=process)),
        patch("app.patch_validation._terminate_process", AsyncMock()) as terminate,
    ):
        result = await _run_command(
            "sleep 100",
            cwd=Path("."),
            phase="before_patch",
            timeout_seconds=0.01,
            max_output_bytes=16,
        )
    assert result.status == "timeout"
    assert result.exit_code is None
    terminate.assert_awaited_once_with(process)
