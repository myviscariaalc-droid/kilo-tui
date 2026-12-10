"""Persist complete turns locally and export a shareable Markdown transcript."""

import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from platformdirs import user_state_path

from .inference import Message


@dataclass(frozen=True)
class Turn:
    prompt: str
    answer: str
    model: str
    thinking: str = ""
    hidden_thinking: bool = False
    finish: str = ""
    reasoning_tokens: int | None = None
    contributors: tuple[str, ...] = ()


class History:
    def __init__(self, directory: Path | None = None) -> None:
        self.directory = (directory or user_state_path("kilo-tui", appauthor=False)).expanduser()
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.directory / "history.sqlite3"
        fd = os.open(self.path, os.O_CREAT | os.O_RDONLY, 0o600)
        os.close(fd)
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS turns (
                    id INTEGER PRIMARY KEY,
                    prompt TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    model TEXT NOT NULL,
                    thinking TEXT NOT NULL,
                    hidden_thinking INTEGER NOT NULL,
                    finish TEXT NOT NULL,
                    reasoning_tokens INTEGER,
                    contributors TEXT NOT NULL DEFAULT '[]'
                )
                """
            )
            columns = {row[1] for row in connection.execute("PRAGMA table_info(turns)")}
            if "contributors" not in columns:
                connection.execute(
                    "ALTER TABLE turns ADD COLUMN contributors TEXT NOT NULL DEFAULT '[]'"
                )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)

    def load(self) -> list[Turn]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT prompt, answer, model, thinking, hidden_thinking, finish,
                    reasoning_tokens, contributors
                FROM turns ORDER BY id
                """
            )
            return [
                Turn(
                    prompt,
                    answer,
                    model,
                    thinking,
                    bool(hidden),
                    finish,
                    tokens,
                    tuple(json.loads(peers)),
                )
                for prompt, answer, model, thinking, hidden, finish, tokens, peers in rows
            ]

    def add(self, turn: Turn) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """
                INSERT INTO turns (prompt, answer, model, thinking, hidden_thinking, finish,
                    reasoning_tokens, contributors)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    turn.prompt,
                    turn.answer,
                    turn.model,
                    turn.thinking,
                    turn.hidden_thinking,
                    turn.finish,
                    turn.reasoning_tokens,
                    json.dumps(turn.contributors),
                ),
            )

    def clear(self) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM turns")

    def export(self, turns: list[Turn], path: Path | None = None) -> Path:
        if path is None:
            folder = self.directory / "exports"
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
            path = folder / f"kilo-{stamp}.md"
        path = path.expanduser().absolute()
        parts = ["# Kilo TUI conversation"]
        for turn in turns:
            peers = (
                f"_Contributors_ {', '.join(turn.contributors)}\n\n" if turn.contributors else ""
            )
            parts += [f"## You\n\n{turn.prompt}", f"## {turn.model}\n\n{peers}{turn.answer}"]
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                file.write("\n\n".join(parts) + "\n")
        except OSError:
            path.unlink(missing_ok=True)
            raise
        return path


def conversation(turns: list[Turn], prompt: str) -> list[Message]:
    messages: list[Message] = []
    for turn in turns:
        messages += [
            {"role": "user", "content": turn.prompt},
            {"role": "assistant", "content": turn.answer},
        ]
    return [*messages, {"role": "user", "content": prompt}]
