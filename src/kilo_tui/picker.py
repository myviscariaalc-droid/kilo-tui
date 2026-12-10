"""A searchable model picker with explicit, quota-friendly latency probes."""

from collections.abc import Awaitable, Callable, Sequence

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from .chat import ChatService
from .gateway import GatewayError
from .models import Model


class ModelPicker(ModalScreen[Model | None]):
    BINDINGS = [
        Binding("escape", "dismiss(None)", show=False),
        Binding("f5", "probe", "Probe selected"),
        Binding("f6", "reload", "Refresh catalog"),
        Binding("down", "focus_results", show=False),
    ]

    def __init__(
        self,
        service: ChatService,
        entries: Callable[[], Sequence[Model]],
        reload: Callable[[], Awaitable[None]],
        verified: Callable[[Model], bool],
        register: Callable[[Model], None],
        selected: Model | None,
    ) -> None:
        super().__init__()
        self.service = service
        self.entries = entries
        self.reload = reload
        self.verified = verified
        self.register = register
        self.selected = selected
        self.search = Input(placeholder="Search model name or ID", id="search")
        self.options = OptionList(id="choices")
        self.status = Static(
            "Enter selects · F5 probes · F6 refreshes", id="picker-status", markup=False
        )
        self.matches: list[Model] = []
        self._rows: dict[str, Text] = {}
        self.busy = False

    def compose(self) -> ComposeResult:
        with Vertical(id="picker-panel"):
            yield Static("Free models", id="picker-title")
            yield self.search
            yield self.options
            yield self.status
            with Horizontal(id="picker-buttons"):
                yield Button("Close", id="close-picker")
                yield Button("Probe", id="probe-model")
                yield Button("Use model", variant="primary", id="use-model")

    def on_mount(self) -> None:
        self.populate(self.selected.id if self.selected else None)
        self.set_interval(0.3, self.update_status_rows)
        self.search.focus()

    def _prompt(self, model: Model) -> Text:
        health = self.service.status(model)
        ctx = f"{model.context:,} context" if model.context else "Context unknown"
        latency = f"{health.latency_ms:,} ms" if health.latency_ms is not None else "— ms"
        text = Text(model.name, style="bold")
        if model.reasoning.supported:
            text.append("  ◆ ", style="green")
            text.append(f"reasoning {model.reasoning.strongest}", style="green")
        elif model.unlisted and not self.verified(model):
            text.append("  · unlisted", style="yellow")
        if model.featured:
            text.append("  · Kilo pick", style="cyan")
        if model.name != model.id:
            text.append(f"\n{model.id}", style="dim")
        text.append(f"\n{ctx} · {health.label} · {latency}", style="dim")
        return text

    def current(self) -> Model | None:
        index = self.options.highlighted
        if index is None or not 0 <= index < len(self.matches):
            return None
        return self.matches[index]

    def populate(self, preferred: str | None = None) -> None:
        search = self.search.value.lower().strip().split()
        selected = self.current()
        key = preferred or (selected.id if selected else None)
        self.matches = [
            model
            for model in self.entries()
            if all(part in f"{model.name} {model.id}".lower() for part in search)
        ]
        self._rows = {model.id: self._prompt(model) for model in self.matches}
        self.options.set_options(
            Option(self._rows[model.id], id=model.id) for model in self.matches
        )
        if self.matches:
            self.options.highlighted = next(
                (index for index, model in enumerate(self.matches) if model.id == key), 0
            )
        else:
            self.status.update("No matching models.")

    def update_status_rows(self) -> None:
        for index, model in enumerate(self.matches):
            prompt = self._prompt(model)
            if prompt != self._rows[model.id]:
                self._rows[model.id] = prompt
                self.options.replace_option_prompt_at_index(index, prompt)

    def action_focus_results(self) -> None:
        if self.search.has_focus and self.matches:
            self.options.focus()

    @on(Input.Changed, "#search")
    def search_changed(self) -> None:
        self.populate()
        if self.matches and not self.busy:
            self.status.update("Enter selects · F5 probes · F6 refreshes")

    @on(OptionList.OptionHighlighted)
    def highlight(self) -> None:
        model = self.current()
        if model and not self.busy:
            status = self.service.status(model)
            self.status.update(status.detail or "Enter selects · F5 probes · F6 refreshes")

    @on(Input.Submitted, "#search")
    @on(OptionList.OptionSelected)
    @on(Button.Pressed, "#use-model")
    def choose(self) -> None:
        model = self.current()
        if model and not self.busy:
            if model.unlisted and not self.verified(model):
                self.busy = True
                self.run_worker(self.measure(model, choose=True))
            else:
                self.dismiss(model)

    @on(Button.Pressed, "#close-picker")
    def close_picker(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#probe-model")
    def action_probe(self) -> None:
        model = self.current()
        if model and not self.busy:
            self.busy = True
            self.run_worker(self.measure(model))

    def action_reload(self) -> None:
        if not self.busy:
            self.busy = True
            self.run_worker(self.refresh_catalog())

    async def measure(self, model: Model, *, choose: bool = False) -> None:
        self.status.update(f"Probing {model.name}…")
        try:
            result = await self.service.probe(model)
        except GatewayError as error:
            self.status.update(error.label)
        else:
            self.register(result)
            if choose:
                self.dismiss(result)
                return
            self.populate(model.id)
            self.status.update(f"{model.name} · {self.service.status(model).label}")
        finally:
            self.busy = False

    async def refresh_catalog(self) -> None:
        self.status.update("Refreshing Kilo’s catalog…")
        try:
            await self.reload()
        except GatewayError as error:
            self.status.update(error.label)
        else:
            self.populate()
            if self.matches:
                self.status.update("Catalog refreshed.")
        finally:
            self.busy = False
