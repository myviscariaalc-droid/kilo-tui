"""Capture output from a command explicitly submitted in the TUI."""

import asyncio
import os
import re
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

_OUTPUT_BYTES = 32_768
_ESCAPE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-_])"
    r"|[\x00-\x08\x0b-\x1f\x7f-\x9f]"
)


@dataclass(frozen=True)
class CommandResult:
    command: str
    directory: Path
    output: str = ""
    exit_code: int | None = None
    truncated: bool = False
    issue: str = ""

    @property
    def status(self) -> str:
        status = self.issue or f"Exit {self.exit_code}"
        return (
            f"{status} · showing the last {_OUTPUT_BYTES // 1024} KiB" if self.truncated else status
        )


def _plain(raw: bytearray) -> str:
    return _ESCAPE.sub("", raw.decode("utf-8", errors="replace").replace("\r\n", "\n"))


def _signal(process: asyncio.subprocess.Process, *, force: bool = False) -> None:
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
        elif process.returncode is None:
            process.kill() if force else process.terminate()
    except ProcessLookupError:
        pass


async def run_local(
    command: str, directory: Path, on_output: Callable[[str], None]
) -> CommandResult:
    options = {"start_new_session": True} if os.name == "posix" else {}
    shell = os.getenv("SHELL") if os.name == "posix" else None
    try:
        process = await asyncio.create_subprocess_shell(
            command,
            executable=shell or None,
            cwd=directory,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            **options,
        )
    except (OSError, ValueError) as error:
        return CommandResult(command, directory, issue=f"Could not run command · {error}")

    buffer = bytearray()
    truncated = False
    last_update = 0.0

    async def consume() -> int:
        nonlocal last_update, truncated
        assert process.stdout is not None
        while chunk := await process.stdout.read(4096):
            buffer.extend(chunk)
            if len(buffer) > _OUTPUT_BYTES:
                del buffer[:-_OUTPUT_BYTES]
                truncated = True
            now = time.monotonic()
            if now - last_update >= 0.10:
                on_output(_plain(buffer))
                last_update = now
        return await process.wait()

    issue = ""
    try:
        await consume()
    except asyncio.CancelledError:
        issue = "Command stopped"
        _signal(process)
        try:
            await asyncio.wait_for(consume(), 1.0)
        except TimeoutError:
            _signal(process, force=True)
            try:
                await asyncio.wait_for(consume(), 2.0)
            except TimeoutError:
                pass
    return CommandResult(command, directory, _plain(buffer), process.returncode, truncated, issue)
