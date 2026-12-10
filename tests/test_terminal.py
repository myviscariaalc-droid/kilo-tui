import asyncio
import os
import shlex
import sys

import pytest

from kilo_tui.terminal import run_local

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="These fixtures quote POSIX shell commands"
)


def python_command(source):
    return shlex.join([sys.executable, "-c", source])


async def test_captures_stdout_stderr_exit_code_and_working_directory(tmp_path):
    snapshots = []
    result = await run_local(
        python_command(
            "import os, sys; print(os.getcwd(), flush=True); "
            "print('\\x1b[31mcolored\\x1b[0m'); print('stderr', file=sys.stderr); raise SystemExit(7)"
        ),
        tmp_path,
        snapshots.append,
    )
    assert result.exit_code == 7
    assert result.status == "Exit 7"
    assert str(tmp_path.resolve()) in result.output
    assert "colored" in result.output and "stderr" in result.output
    assert "\x1b" not in result.output
    assert snapshots


async def test_keeps_the_tail_of_large_output(tmp_path):
    result = await run_local(
        python_command("print('start'); print('x'*80_000); print('end')"), tmp_path, lambda _: None
    )
    assert result.truncated
    assert "start" not in result.output
    assert result.output.endswith("end\n")
    assert len(result.output) == 32_768


async def test_cancels_a_running_command_and_preserves_its_output(tmp_path):
    started = asyncio.Event()
    task = asyncio.create_task(
        run_local(
            python_command("import time; print('started', flush=True); time.sleep(45)"),
            tmp_path,
            lambda _: started.set(),
        )
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=4)
    finally:
        task.cancel()
    result = await asyncio.wait_for(task, timeout=4)
    assert result.issue == "Command stopped"
    assert "started" in result.output
    assert result.exit_code is not None
