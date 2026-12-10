"""Transcript widgets with batched Markdown rendering and accessible code blocks."""

from markdown_it.token import Token
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import Collapsible, Markdown, Static, TextArea
from textual.widgets.markdown import MarkdownFence

from .history import Turn


class CopyableFence(MarkdownFence, can_focus=True):
    def __init__(self, markdown: Markdown, token: Token, code: str) -> None:
        super().__init__(markdown, token, code)
        self.clipboard_code = token.content
        self.tooltip = "F4 copies this code block"


class ChatMarkdown(Markdown):
    BLOCKS = {**Markdown.BLOCKS, "fence": CopyableFence, "code_block": CopyableFence}


class PromptEditor(TextArea):
    BINDINGS = [
        Binding("ctrl+j", "submit", "Send", key_display="Ctrl+J", priority=True),
        Binding("ctrl+enter", "submit", show=False, priority=True),
    ]

    async def action_submit(self) -> None:
        await self.app.run_action("app.send_prompt")


class CommandCard(Vertical):
    def __init__(self, command: str, directory: str) -> None:
        super().__init__(classes="message terminal")
        self.heading = Static(f"Terminal · {directory}", classes="speaker", markup=False)
        self.command = Static(command, classes="terminal-command", markup=False)
        self.output = Static("", classes="terminal-output", markup=False)
        self.status = Static("Running…", classes="turn-note", markup=False)

    def compose(self) -> ComposeResult:
        yield self.heading
        yield self.command
        yield self.output
        yield self.status


class AssistantCard(Vertical):
    def __init__(self, turn: Turn | None = None) -> None:
        super().__init__(classes="message assistant")
        self.label = Static(turn.model if turn else "Kilo", classes="speaker", markup=False)
        self.team = Static("", classes="team-line", markup=False)
        self.trace_text = Static("", classes="trace-text", markup=False)
        self.trace = Collapsible(self.trace_text, title="Reasoning", classes="reasoning")
        self.markdown = ChatMarkdown(turn.answer if turn else None, open_links=False)
        self.note = Static("", classes="turn-note", markup=False)
        self.note.display = False
        self.trace.display = False
        self.team.display = False
        if turn:
            self.set_team(turn.contributors)
            self.set_trace(turn.thinking, turn.hidden_thinking, turn.reasoning_tokens)
            if turn.finish == "length":
                self.set_note("The model reached its output limit.")
            elif turn.finish == "content_filter":
                self.set_note("The provider stopped at its content filter.")

    def compose(self) -> ComposeResult:
        yield self.label
        yield self.team
        yield self.trace
        yield self.markdown
        yield self.note

    def set_team(self, contributors: tuple[str, ...], status: str = "") -> None:
        message = (
            f"Contributors ({len(contributors)}) · " + ", ".join(contributors)
            if contributors
            else status
        )
        self.team.update(message)
        self.team.display = bool(message)
        self.team.tooltip = message if message else None

    def set_trace(self, body: str, hidden: bool, tokens: int | None) -> None:
        self.trace.display = bool(body.strip() or hidden or tokens)
        title = "Reasoning"
        if tokens is not None:
            title += f" · {tokens:,} tokens"
        if self.trace.title != title:
            self.trace.title = title
        if body.strip():
            trace = body
        elif hidden:
            trace = "The provider returned an encrypted trace."
        else:
            trace = "The provider reported reasoning usage."
        self.trace_text.update(trace)

    def set_note(self, text: str = "") -> None:
        self.note.update(text)
        self.note.display = bool(text)
