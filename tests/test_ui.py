import asyncio
import html
import json
from pathlib import Path

import httpx

from kilo_tui.chat import ChatService
from kilo_tui.gateway import Gateway
from kilo_tui.history import History
from kilo_tui.picker import ModelPicker
from kilo_tui.ui import ChatApp
from kilo_tui.widgets import CopyableFence

FIRST = "example/first:free"
SECOND = "stealth/example"
FENCE = chr(96) * 3
CODE = "print('OK')\n"
MARKDOWN = f"{FENCE}python\n{CODE}{FENCE}"


def response(*events):
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        text="".join(f"data: {json.dumps(item)}\n\n" for item in events) + "data: [DONE]\n\n",
    )


def catalog():
    return httpx.Response(
        200,
        json={
            "data": [
                {"id": FIRST, "supported_parameters": ["reasoning"], "context_length": 120_000},
                {
                    "id": SECOND,
                    "name": "Stealth Example",
                    "isFree": True,
                    "context_length": 32_000,
                    "supported_parameters": ["reasoning"],
                },
            ]
        },
    )


async def until(predicate, pilot):
    async with asyncio.timeout(6):
        while not predicate():
            await pilot.pause(0.05)


async def send(app, pilot, value):
    app.prompt.load_text(value)
    app.prompt.focus()
    await pilot.press("ctrl+j")


async def test_picker_stream_reasoning_copy_history_and_commands(tmp_path: Path):
    requests = []

    def handler(request):
        if request.method == "GET":
            return catalog()
        body = json.loads(request.content)
        requests.append(body)
        return response(
            {"model": body["model"], "choices": [{"delta": {"content": "<th"}}]},
            {
                "choices": [
                    {"delta": {"content": "ink>trace</think>" + MARKDOWN}, "finish_reason": "stop"}
                ]
            },
            {
                "usage": {
                    "prompt_tokens": 40,
                    "completion_tokens": 20,
                    "cost": 0,
                    "completion_tokens_details": {"reasoning_tokens": 10},
                }
            },
        )

    history = History(tmp_path)
    async with Gateway(transport=httpx.MockTransport(handler)) as gateway:
        app = ChatApp(ChatService(gateway), history, mode="single")
        async with app.run_test(size=(106, 32)) as pilot:
            await until(lambda: app.selected is not None and not app.loading_models, pilot)
            assert app.selected.id == FIRST
            await pilot.press("ctrl+m")
            await until(lambda: isinstance(app.screen, ModelPicker), pilot)
            picker = app.screen
            picker.search.value = "stealth"
            await until(lambda: len(picker.matches) == 1, pilot)
            assert picker.current().id == SECOND
            await pilot.press("f5")
            await until(lambda: app.service.status(picker.current()).state == "Ready", pilot)
            await until(lambda: "Ready" in str(picker.options.get_option_at_index(0).prompt), pilot)
            assert "32,000 context" in str(picker.options.get_option_at_index(0).prompt)
            await pilot.press("enter")
            await until(
                lambda: app.selected.id == SECOND and not isinstance(app.screen, ModelPicker), pilot
            )

            await send(app, pilot, "/effort medium")
            assert app.effort == "medium"
            await send(app, pilot, "Give me some code")
            await until(lambda: app.generation is None and len(app.turns) == 1, pilot)
            assert requests[-1]["reasoning"]["effort"] == "medium"
            assert history.load()[0].thinking == "trace"
            assert app.last_card.trace.title == "Reasoning · 10 tokens"
            await pilot.press("f3")
            assert not app.last_card.trace.collapsed

            await until(lambda: len(app.query(CopyableFence)) == 1, pilot)
            await pilot.press("f4")
            assert app.clipboard == CODE
            assert "CTX 60/32,000" in str(app.metrics_line.render())
            assert "OUT 20" in str(app.metrics_line.render())
            assert app.export_screenshot().startswith("<svg")

            await pilot.click("#choose-model")
            assert isinstance(app.screen, ModelPicker)
            await pilot.press("escape")

            await pilot.resize_terminal(60, 18)
            await pilot.press("f2")
            assert isinstance(app.screen, ModelPicker)
            assert "Free models" in html.unescape(app.export_screenshot()).replace("\u00a0", " ")
            await pilot.press("escape")

            exported = tmp_path / "chat export.md"
            await send(app, pilot, f'/export "{exported}"')
            await until(exported.exists, pilot)
            assert MARKDOWN in exported.read_text()
            await send(app, pilot, "/clear")
            await until(lambda: not app.turns, pilot)
            assert not history.load()
            assert app.empty.display


async def test_escape_cancels_and_restores_an_unsent_prompt(tmp_path: Path):
    called = asyncio.Event()

    async def handler(request):
        if request.method == "GET":
            return catalog()
        called.set()
        await asyncio.Future()

    history = History(tmp_path)
    async with Gateway(transport=httpx.MockTransport(handler)) as gateway:
        app = ChatApp(ChatService(gateway), history, mode="single")
        async with app.run_test(size=(80, 24)) as pilot:
            await until(lambda: app.selected is not None and not app.loading_models, pilot)
            await send(app, pilot, "Abort my turn")
            await until(called.is_set, pilot)
            await pilot.press("escape")
            await until(lambda: app.generation is None, pilot)
            assert "Reply stopped" in str(app.last_card.note.render())
            assert app.prompt.text == "Abort my turn"
            assert history.load() == []


async def test_team_is_the_default_and_records_real_contributors(tmp_path: Path):
    third = "another/checker:free"

    def handler(request):
        if request.method == "GET":
            previous = catalog().json()
            previous["data"].append({"id": third, "supported_parameters": ["reasoning"]})
            return httpx.Response(200, json=previous)
        body = json.loads(request.content)
        model = body["model"]
        if model == FIRST:
            combined = json.loads(body["messages"][-1]["content"])
            assert len(combined["drafts"]) == 2
            text = "Synthesized"
        else:
            text = "Candidate"
        return response(
            {"model": model, "choices": [{"delta": {"content": text}, "finish_reason": "stop"}]}
        )

    history = History(tmp_path)
    async with Gateway(transport=httpx.MockTransport(handler)) as gateway:
        app = ChatApp(ChatService(gateway), history)
        async with app.run_test(size=(90, 25)) as pilot:
            await until(lambda: app.selected is not None and not app.loading_models, pilot)
            assert app.mode == "team"
            await send(app, pilot, "Use the team")
            await until(lambda: app.generation is None and bool(app.turns), pilot)
            assert history.load()[0].contributors == (SECOND, third)
            assert history.load()[0].answer == "Synthesized"
            assert "Contributors" in str(app.last_card.team.render())
            await send(app, pilot, "/mode single")
            assert app.mode == "single"
            assert "Single model" in str(app.selection_label.render())


async def test_run_reviews_shell_snippets_then_keeps_output_local(tmp_path: Path):
    calls = []
    snippet = "printf '%s\\n' 'output from local shell'"

    def handler(request):
        if request.method == "GET":
            return catalog()
        calls.append(request)
        return response(
            {
                "choices": [
                    {
                        "delta": {"content": f"{FENCE}sh\n{snippet}\n{FENCE}"},
                        "finish_reason": "stop",
                    }
                ]
            }
        )

    async with Gateway(transport=httpx.MockTransport(handler)) as gateway:
        app = ChatApp(ChatService(gateway), History(tmp_path), mode="single")
        async with app.run_test(size=(90, 25)) as pilot:
            await until(lambda: app.selected is not None and not app.loading_models, pilot)
            await send(app, pilot, "Suggest a command")
            await until(lambda: len(app.turns) == 1 and app.generation is None, pilot)
            await send(app, pilot, "/run")
            assert app.command_worker is None and app.last_command is None
            assert app.prompt.text == f"/run {snippet}"
            await pilot.press("ctrl+j")
            await until(lambda: app.last_command is not None and app.command_worker is None, pilot)
            assert app.last_command.exit_code == 0
            assert app.last_command.output == "output from local shell\n"
            await send(app, pilot, "/output")
            assert "output from local shell" in app.prompt.text
            assert len(calls) == 1
            await send(app, pilot, "/team all")
            assert app.mode == "team" and app.team_size is None
