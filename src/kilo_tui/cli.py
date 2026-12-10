"""Console entry point."""

import argparse
import asyncio
import sqlite3
import sys
from importlib.metadata import version
from pathlib import Path

from .chat import ChatService
from .gateway import Gateway
from .history import History
from .team import MODES
from .ui import ChatApp


async def run(history: History, model_id: str | None, mode: str) -> None:
    async with Gateway() as gateway:
        await ChatApp(ChatService(gateway), history, model_id, mode=mode).run_async()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Chat with free Kilo Gateway models in your terminal."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('kilo-tui')}")
    parser.add_argument(
        "--model", metavar="ID", help="Select the lead or single model by gateway ID"
    )
    parser.add_argument("--mode", choices=MODES, default="team", help="Chat mode (default: team)")
    parser.add_argument(
        "--data-dir", type=Path, help="Directory for SQLite history and default exports"
    )
    args = parser.parse_args()
    try:
        history = History(args.data_dir)
    except (OSError, sqlite3.Error) as error:
        print(f"kilo-tui: Could not open conversation history: {error}", file=sys.stderr)
        return 1
    try:
        asyncio.run(run(history, args.model, args.mode))
    except KeyboardInterrupt:
        return 130
    return 0
