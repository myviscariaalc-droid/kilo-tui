"""Textual application for free, anonymous Kilo conversations."""

import asyncio
import os
import shlex
import shutil
import sqlite3
import time
from contextlib import aclosing
from dataclasses import dataclass, field
from pathlib import Path

from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.theme import Theme
from textual.widgets import Button, Footer, Markdown, Static
from textual.widgets.markdown import MarkdownStream
from textual.worker import Worker, WorkerState

from .chat import Attempt, ChatService, Retrying
from .gateway import Delta, GatewayError, Usage
from .history import History, Turn, conversation
from .inference import ContextError, reasoning_fields
from .models import EFFORTS, Catalog, Model, eligible_id
from .picker import ModelPicker
from .team import DEFAULT_TEAM_SIZE, MODES, TeamProgress, coordinate, parse_team_size
from .terminal import CommandResult, run_local
from .widgets import AssistantCard, CommandCard, CopyableFence, PromptEditor

_CONTROLS = {i: None for i in (*range(9), *range(11, 32), *range(127, 160))}
_IDLE = "CTX —    ·    OUT —    ·    — tok/s"
_COMMANDS = (
    "/run [command] · /output · /team [size|all] · /model · /effort · /mode · /clear · /export"
)
_SHELL_LEXERS = {"sh", "bash", "zsh", "shell", "shell-script"}


@dataclass
class LiveReply:
    attempt: Attempt
    answer: list[str] = field(default_factory=list)
    thinking: list[str] = field(default_factory=list)
    hidden_thinking: bool = False
    output_bytes: int = 0
    first_token: float | None = None
    ended: float | None = None
    usage: Usage | None = None
    model: str = ""
    finish: str = ""

    def add(self, event: Delta) -> tuple[str, str]:
        text = event.text.translate(_CONTROLS)
        trace = event.thinking.translate(_CONTROLS)
        if text:
            self.answer.append(text)
        if trace:
            self.thinking.append(trace)
        if text or trace or event.hidden_thinking:
            if self.first_token is None:
                self.first_token = time.monotonic()
            self.output_bytes += len(text.encode("utf-8")) + len(trace.encode("utf-8"))
        self.hidden_thinking |= event.hidden_thinking
        self.usage = event.usage or self.usage
        self.model = event.model or self.model
        self.finish = event.finish or self.finish
        return text, trace


class ChatApp(App[None]):
    TITLE = "Kilo TUI"
    CSS_PATH = "styles.tcss"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("ctrl+j,ctrl+enter", "send_prompt", "Send", key_display="Ctrl+J"),
        Binding("f2", "model_picker", "Models"),
        Binding("ctrl+m", "model_picker", show=False),
        Binding("f3", "toggle_reasoning", "Reasoning"),
        Binding("f4", "copy_code", "Copy code"),
        Binding("f5", "refresh_models", show=False),
        Binding("escape", "cancel_reply", "Stop", key_display="Esc"),
        Binding("ctrl+q", "quit", "Quit"),
    ]

    def __init__(
        self,
        service: ChatService,
        history: History,
        model_id: str | None = None,
        *,
        mode: str = "team",
        team_size: int | None = DEFAULT_TEAM_SIZE,
    ) -> None:
        super().__init__()
        self.register_theme(
            Theme(
                "kilo",
                primary="#58d8b5",
                secondary="#9aacf9",
                accent="#75dfc3",
                foreground="#e1e9f1",
                background="#10151f",
                surface="#182231",
                panel="#25364a",
                boost="#31445b",
                success="#76dda9",
                warning="#efc786",
                error="#f08b9a",
            )
        )
        self.theme = "kilo"
        self.service = service
        self.history = history
        self.model_id = model_id
        self.catalog = Catalog(())
        self.verified: dict[str, Model] = {}
        self.selected: Model | None = None
        self.effort = "max"
        self.mode = mode
        self.team_size = team_size
        self.turns: list[Turn] = []
        self.last_card: AssistantCard | None = None
        self.reply: LiveReply | None = None
        self.generation: Worker[None] | None = None
        self.command_worker: Worker[None] | None = None
        self.command_directory = Path.cwd()
        self.last_command: CommandResult | None = None
        self.loading_models = False
        self.pick_in_progress = False
        self.trace_dirty = False

        self.selection_label = Static("Discovering free models…", id="selected", markup=False)
        self.empty = Static(
            f"Enter adds a line. Ctrl+J sends. F2 opens the model picker.\n{_COMMANDS}",
            id="empty",
            markup=False,
        )
        self.transcript = VerticalScroll(self.empty, id="transcript")
        self.prompt = PromptEditor(
            id="prompt", placeholder="Message Kilo…", soft_wrap=True, highlight_cursor_line=False
        )
        self.status_line = Static("Connecting to Kilo…", id="status", markup=False)
        self.metrics_line = Static(_IDLE, id="metrics", markup=False)

    def compose(self) -> ComposeResult:
        with Horizontal(id="bar"):
            yield Static("Kilo TUI", id="brand")
            yield Static("Kilo Gateway  /  Anonymous", id="access", markup=False)
        with Horizontal(id="route"):
            yield self.selection_label
            yield Button("Models", id="choose-model", compact=True, flat=True)
        yield self.transcript
        yield self.status_line
        with Horizontal(id="input-row"):
            yield self.prompt
            yield Button("Send", id="send", variant="primary", tooltip="Send with Ctrl+J")
        yield self.metrics_line
        yield Footer(compact=True, show_command_palette=False)

    async def on_mount(self) -> None:
        self._layout(self.size.width, self.size.height)
        self.prompt.focus()
        try:
            self.turns = await asyncio.to_thread(self.history.load)
        except (OSError, sqlite3.Error) as error:
            self.status_line.update(f"History unavailable · {error}")
        if self.turns:
            self.empty.display = False
            cards = []
            for turn in self.turns:
                self.last_card = AssistantCard(turn)
                cards.extend((self._user_card(turn.prompt), self.last_card))
            await self.transcript.mount(*cards)
            self.transcript.anchor()
        self.set_interval(0.12, self.update_live)
        self.action_refresh_models()

    def on_resize(self, event: events.Resize) -> None:
        self._layout(event.size.width, event.size.height)

    def _layout(self, width: int, height: int) -> None:
        self.set_class(width < 76, "compact")
        self.set_class(height < 20, "short")

    def _status(self, message: str, *, alert: bool = False) -> None:
        self.status_line.update(message.translate(_CONTROLS).replace("\n", " "))
        self.status_line.set_class(alert, "alert")
        self.status_line.tooltip = message if alert else None

    def _show_selected(self) -> None:
        if self.selected is None:
            self.selection_label.update("No free model selected")
        else:
            _, label = reasoning_fields(
                self.selected.reasoning,
                self.effort,
                min(self.selected.max_output or 65_536, 65_536),
            )
            route = (
                f"Team {self._team_size_label} · Lead" if self.mode == "team" else "Single model"
            )
            self.selection_label.update(
                f"{route}   ·   {self.selected.name}   ·   Reasoning {label}"
            )
            self.selection_label.tooltip = self.selected.id

    @property
    def _team_size_label(self) -> str:
        return "all" if self.team_size is None else f"up to {self.team_size}"

    def available_models(self) -> tuple[Model, ...]:
        return (
            *self.catalog.models,
            *(model for key, model in self.verified.items() if key not in self.catalog.listed_ids),
            *(model for model in self.catalog.aliases if model.id not in self.verified),
        )

    def is_verified(self, model: Model) -> bool:
        return not model.unlisted or model.id in self.verified

    def register(self, model: Model) -> None:
        if model.unlisted:
            self.verified[model.id] = model

    async def reload_catalog(self) -> None:
        self.catalog = await self.service.gateway.models()
        if (
            self.selected is None
            or self.selected.id in self.catalog.listed_ids
            or not self.selected.unlisted
        ):
            current = self.selected.id if self.selected else None
            self.selected = next(
                (model for model in self.catalog.models if model.id == current),
                next(iter(self.catalog.models), None),
            )
        self._show_selected()

    def action_refresh_models(self) -> None:
        if self.loading_models or self.generation is not None or self.pick_in_progress:
            return
        self.loading_models = True
        self.run_worker(self._load_models())

    async def _load_models(self) -> None:
        self._status("Updating Kilo’s free-model catalog…")
        try:
            try:
                await self.reload_catalog()
            except GatewayError as error:
                self._show_selected()
                self._status(f"{error.label} · F5 retries catalog discovery", alert=True)
            else:
                count = len(self.catalog.models)
                self._status(
                    f"{count} free models available" if count else "No eligible free models found."
                )
            if self.model_id:
                model_id, self.model_id = self.model_id, None
                await self._select_by_id(model_id)
        finally:
            self.loading_models = False

    def _set_model(self, model: Model) -> None:
        self.selected = model
        self.reply = None
        self.metrics_line.update(_IDLE)
        self._show_selected()
        self._status(f"Selected {model.id}")

    async def _select_by_id(self, model_id: str) -> None:
        model = next((model for model in self.available_models() if model.id == model_id), None)
        if model and self.is_verified(model):
            self._set_model(model)
            return
        if not eligible_id(model_id) or model_id in self.catalog.listed_ids:
            self._status(f"{model_id} is outside the free text model policy.", alert=True)
            return
        model = model or Model(model_id, model_id, unlisted=True)
        self._status(f"Checking anonymous access for {model.id}…")
        try:
            model = await self.service.probe(model)
        except GatewayError as error:
            self._status(f"{model_id} · {error.label}", alert=True)
        else:
            self.register(model)
            self._set_model(model)

    async def _verify_selection(self, model_id: str) -> None:
        try:
            await self._select_by_id(model_id)
        finally:
            self.pick_in_progress = False

    @on(Button.Pressed, "#choose-model")
    def action_model_picker(self) -> None:
        if self.generation or self.command_worker or self.loading_models or self.pick_in_progress:
            self._status("The picker will be available when the current request finishes.")
            return
        self.push_screen(
            ModelPicker(
                self.service,
                self.available_models,
                self.reload_catalog,
                self.is_verified,
                self.register,
                self.selected,
            ),
            self._picker_closed,
        )

    def _picker_closed(self, model: Model | None) -> None:
        if model is not None:
            self._set_model(model)
        self.prompt.focus()

    @on(Button.Pressed, "#send")
    async def action_send_prompt(self) -> None:
        value = self.prompt.text
        if not value.strip():
            self.prompt.focus()
            return
        if self.generation is not None:
            self._status("A reply is streaming. Esc stops it.")
            return
        if self.command_worker is not None:
            self._status("A terminal command is running. Esc stops it.")
            return
        if value.lstrip().startswith("/"):
            self.prompt.clear()
            self.prompt.focus()
            await self._command(value.lstrip())
            return
        if self.selected is None or self.pick_in_progress or self.loading_models:
            self._status("Wait for model discovery, or use F2 to select a free model.")
            return
        self.prompt.clear()
        self.prompt.focus()
        card = AssistantCard()
        self.reply = None
        self.last_card = card
        self.trace_dirty = False
        self.empty.display = False
        await self.transcript.mount(self._user_card(value), card)
        self.transcript.anchor()
        self.generation = self.run_worker(self._respond(self.selected, value, card))

    async def _command(self, raw: str) -> None:
        # The shell owns parsing of its arguments, quoting, and pipelines.
        name, *command_text = raw.split(maxsplit=1)
        if name == "/run":
            if command_text:
                await self._start_command(command_text[0])
            else:
                self._prepare_shell_snippet()
            return
        try:
            command, *args = shlex.split(raw)
        except ValueError as error:
            self._status(str(error), alert=True)
            return
        match command, args:
            case "/output", []:
                self._attach_command_output()
            case "/mode", []:
                self._status(f"Mode {self.mode} · /mode team or /mode single")
            case "/mode", [mode] if mode in MODES:
                self.mode = mode
                self._show_selected()
                self._status(f"Switched to {mode} mode.")
            case "/team", []:
                self._status(f"Team size {self._team_size_label} · includes the lead")
            case "/team", [value]:
                try:
                    self.team_size = parse_team_size(value)
                except ValueError as error:
                    self._status(str(error), alert=True)
                else:
                    self.mode = "team"
                    self._show_selected()
                    self._status(f"Team size {self._team_size_label} · includes the lead")
            case "/model", []:
                self.action_model_picker()
            case "/model", [model_id] if not (self.loading_models or self.pick_in_progress):
                self.pick_in_progress = True
                self.run_worker(self._verify_selection(model_id))
            case "/effort", []:
                self._status(f"Effort {self.effort} · off, minimal, low, medium, high, xhigh, max")
            case "/effort", [level] if level in ("off", *EFFORTS[1:]):
                self.effort = level
                self._show_selected()
                self._status(f"Effort preference set to {level}.")
            case "/clear", []:
                try:
                    await asyncio.to_thread(self.history.clear)
                except (OSError, sqlite3.Error) as error:
                    self._status(f"Could not clear history · {error}", alert=True)
                    return
                for widget in list(self.transcript.children):
                    if widget is not self.empty:
                        await widget.remove()
                self.empty.display = True
                self.turns.clear()
                self.last_command = None
                self.last_card = self.reply = None
                self.metrics_line.update(_IDLE)
                self._status("Conversation cleared.")
            case "/export", [] | [_]:
                try:
                    path = await asyncio.to_thread(
                        self.history.export, self.turns, Path(args[0]) if args else None
                    )
                except (OSError, ValueError) as error:
                    self._status(f"Could not export · {error}", alert=True)
                else:
                    self._status(f"Exported to {path}")
                    self.notify(f"Saved {path}", title="Conversation exported")
            case _:
                self._status(_COMMANDS, alert=True)

    def _prepare_shell_snippet(self) -> None:
        blocks = reversed(list(self.transcript.query(CopyableFence)))
        for block in blocks:
            if block.lexer.lower() in _SHELL_LEXERS:
                self.prompt.load_text("/run " + block.clipboard_code.removesuffix("\n"))
                self._status("Review the command and press Ctrl+J to run it.")
                return
        self._status("Enter /run followed by the shell command.")

    async def _start_command(self, command: str) -> None:
        card = CommandCard(command.translate(_CONTROLS), str(self.command_directory))
        self.empty.display = False
        await self.transcript.mount(card)
        self.transcript.anchor()
        self._status("Terminal command running · Esc stops it.")
        self.command_worker = self.run_worker(self._finish_command(command, card))

    async def _finish_command(self, command: str, card: CommandCard) -> None:
        try:
            result = await run_local(command, self.command_directory, card.output.update)
            self.last_command = result
            card.output.update(result.output or "(no output)")
            card.status.update(result.status)
            self._status(
                f"Terminal · {result.status}", alert=bool(result.issue or result.exit_code)
            )
        finally:
            self.command_worker = None

    def _attach_command_output(self) -> None:
        result = self.last_command
        if result is None:
            self._status("Run a terminal command first.")
            return
        report = (
            f"Terminal command in {result.directory}\n"
            f"$ {result.command}\n{result.status}\n\n{result.output}"
        )
        self.prompt.load_text(report.translate(_CONTROLS))
        self._status("Output loaded in the composer. Edit it before sending if needed.")

    @staticmethod
    def _user_card(prompt: str) -> Vertical:
        return Vertical(
            Static("You", classes="speaker", markup=False),
            Static(prompt.translate(_CONTROLS), classes="user-body", markup=False),
            classes="message user",
        )

    async def _respond(self, model: Model, prompt: str, card: AssistantCard) -> None:
        markdown: MarkdownStream | None = None
        ranked = tuple(entry for entry in self.available_models() if self.is_verified(entry))
        messages = conversation(self.turns, prompt)
        contributors: tuple[str, ...] = ()
        card.label.update(model.id)
        events = (
            coordinate(self.service, model, ranked, messages, self.effort, team_size=self.team_size)
            if self.mode == "team"
            else self.service.generate(model, ranked, messages, self.effort)
        )
        retry = ""
        issue = ""
        try:
            async with aclosing(events) as stream:
                async for event in stream:
                    if isinstance(event, TeamProgress):
                        contributors = event.contributors
                        card.set_team(contributors, event.status)
                        self._status(event.status)
                    elif isinstance(event, Attempt):
                        self.reply = LiveReply(event)
                        card.label.update(event.model.id)
                        card.set_trace("", False, None)
                        if markdown:
                            await markdown.stop()
                            await card.markdown.update("")
                            markdown = None
                        reason = f" · after {retry}" if retry else ""
                        self._status(f"Waiting for {event.model.name}{reason}…")
                        self.update_live()
                    elif isinstance(event, Retrying):
                        retry = event.issue
                        self._status(f"Retrying · {event.model.name} · {retry}")
                    elif self.reply:
                        first = self.reply.first_token
                        text, trace = self.reply.add(event)
                        if first is None and self.reply.first_token is not None:
                            self._status(f"Streaming from {self.reply.attempt.model.name}…")
                        if trace or event.hidden_thinking or event.usage:
                            self.trace_dirty = True
                        if text:
                            markdown = markdown or Markdown.get_stream(card.markdown)
                            await markdown.write(text)
        except asyncio.CancelledError:
            issue = "Reply stopped."
        except (GatewayError, ContextError) as error:
            issue = error.label if isinstance(error, GatewayError) else str(error)
        finally:
            if self.reply:
                self.reply.ended = time.monotonic()
            if markdown:
                await markdown.stop()
            self.update_live(final=True)

        try:
            if issue:
                card.set_note(issue)
                self._status(issue, alert=True)
                if not self.prompt.text:
                    self.prompt.load_text(prompt)
            elif self.reply:
                reply = self.reply
                turn = Turn(
                    prompt,
                    "".join(reply.answer),
                    reply.model or reply.attempt.model.id,
                    "".join(reply.thinking),
                    reply.hidden_thinking,
                    reply.finish,
                    reply.usage.reasoning if reply.usage else None,
                    contributors,
                )
                card.label.update(turn.model.translate(_CONTROLS))
                self.turns.append(turn)
                if reply.finish == "length":
                    card.set_note("The model reached its output limit.")
                elif reply.finish == "content_filter":
                    card.set_note("The provider stopped at its content filter.")
                try:
                    await asyncio.to_thread(self.history.add, turn)
                except (OSError, sqlite3.Error) as error:
                    self._status(
                        f"Reply retained in this session · history write failed · {error}",
                        alert=True,
                    )
                else:
                    clipped = reply.attempt.plan.dropped_turns
                    extra = f" · {clipped} earlier turn(s) trimmed from context" if clipped else ""
                    self._status(f"Completed on {turn.model}{extra}")
        finally:
            self.generation = None

    def update_live(self, *, final: bool = False) -> None:
        reply = self.reply
        if reply is None or (reply.ended is not None and not final):
            return
        usage = reply.usage or Usage(None, None, None, None)
        if self.last_card and self.trace_dirty:
            self.last_card.set_trace(
                "".join(reply.thinking), reply.hidden_thinking, usage.reasoning
            )
            self.trace_dirty = False
        input_count = usage.input if usage.input is not None else reply.attempt.plan.input_tokens
        output_count = usage.output if usage.output is not None else (reply.output_bytes + 3) // 4
        ctx = reply.attempt.model.context
        window = f"/{ctx:,}" if ctx else ""
        exact_input = "" if usage.input is not None and usage.output is not None else "~"
        exact_output = "" if usage.output is not None else "~"
        rate = "—"
        if reply.first_token is not None:
            duration = max(0.15, (reply.ended or time.monotonic()) - reply.first_token)
            rate = f"{exact_output}{output_count / duration:.1f}"
        self.metrics_line.update(
            f"CTX {exact_input}{input_count + output_count:,}{window}    ·    "
            f"OUT {exact_output}{output_count:,}    ·    {rate} tok/s"
        )

    def action_cancel_reply(self) -> None:
        worker = self.command_worker or self.generation
        if (
            worker is not None
            and worker.state == WorkerState.RUNNING
            and not worker.is_cancelled
            and (self.command_worker is not None or self.reply is None or self.reply.ended is None)
        ):
            worker.cancel()

    def action_toggle_reasoning(self) -> None:
        trace = next(
            (
                card.trace
                for card in reversed(list(self.transcript.query(AssistantCard)))
                if card.trace.display
            ),
            None,
        )
        if trace is not None:
            trace.collapsed = not trace.collapsed
        else:
            self._status("No reasoning has been returned for this conversation.")

    async def action_copy_code(self) -> None:
        block = self.focused if isinstance(self.focused, CopyableFence) else None
        if block is None:
            block = next(reversed(list(self.transcript.query(CopyableFence))), None)
        if block is None:
            self._status("No code block to copy.")
            return
        code = block.clipboard_code
        pbcopy = (
            shutil.which("pbcopy")
            if not self.is_headless and not os.getenv("SSH_CONNECTION")
            else None
        )
        if pbcopy:
            try:
                process = await asyncio.create_subprocess_exec(
                    pbcopy,
                    stdin=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await process.communicate(code.encode("utf-8"))
                if process.returncode == 0:
                    self._status("Code copied to clipboard.")
                    return
            except OSError:
                pass
        self.copy_to_clipboard(code)
        self._status("Code sent to the terminal clipboard.")
