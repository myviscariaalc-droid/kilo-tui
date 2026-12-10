"""Console entry point."""

import argparse
import asyncio
import sqlite3
import sys
from importlib.metadata import version
from pathlib import Path

from .chat import ChatService
from .gateway import Gateway, GatewayError
from .history import History
from .team import DEFAULT_TEAM_SIZE, MODES, parse_team_size
from .ui import ChatApp


async def run(history: History, model_id: str | None, mode: str, team_size: int | None) -> None:
    async with Gateway() as gateway:
        await ChatApp(
            ChatService(gateway), history, model_id, mode=mode, team_size=team_size
        ).run_async()


async def list_models() -> int:
    try:
        async with Gateway() as gateway:
            catalog = await gateway.models()
    except GatewayError as error:
        print(f"kilo-tui: {error.label}", file=sys.stderr)
        return 1

    print(f"{len(catalog.models)} eligible free text models in Kilo's live catalog")
    for model in catalog.models:
        details = []
        if model.reasoning.supported:
            details.append(f"reasoning {model.reasoning.strongest}")
        if model.context:
            details.append(f"{model.context:,} context")
        if model.featured:
            details.append("Kilo Auto Free pick")
        print(f"  {model.id}   {' · '.join(details)}".rstrip())
    return 0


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
        "--team-size",
        metavar="N|all",
        default=str(DEFAULT_TEAM_SIZE),
        help=f"Maximum models per team, including the lead (default: {DEFAULT_TEAM_SIZE})",
    )
    parser.add_argument(
        "--list-models", action="store_true", help="List eligible free models and exit"
    )
    parser.add_argument(
        "--data-dir", type=Path, help="Directory for SQLite history and default exports"
    )
    args = parser.parse_args()
    try:
        size = parse_team_size(args.team_size)
    except ValueError as error:
        parser.error(str(error))
    if args.list_models:
        return asyncio.run(list_models())
    try:
        history = History(args.data_dir)
    except (OSError, sqlite3.Error) as error:
        print(f"kilo-tui: Could not open conversation history: {error}", file=sys.stderr)
        return 1
    try:
        asyncio.run(run(history, args.model, args.mode, size))
    except KeyboardInterrupt:
        return 130
    return 0
