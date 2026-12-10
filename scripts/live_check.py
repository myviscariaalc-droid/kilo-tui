"""Exercise the live anonymous catalog, at least three routes, and the actual TUI."""

import argparse
import asyncio
import re
from contextlib import aclosing
from pathlib import Path
from tempfile import TemporaryDirectory

from kilo_tui.chat import Attempt, ChatService
from kilo_tui.gateway import Delta, Gateway, GatewayError, Usage
from kilo_tui.history import History
from kilo_tui.models import Model
from kilo_tui.picker import ModelPicker
from kilo_tui.ui import ChatApp
from kilo_tui.widgets import CopyableFence


class LiveTurnError(RuntimeError):
    """A route failed to produce a complete collaborative answer during the live check."""


async def try_model(service: ChatService, model: Model) -> str:
    usage: Usage | None = None
    answer: list[str] = []
    actual = model.id
    effort = ""
    prompt = [{"role": "user", "content": "Respond with exactly the two letters OK."}]
    async with (
        asyncio.timeout(28),
        aclosing(service.generate(model, (), prompt, output_cap=512, rotate=False)) as stream,
    ):
        async for event in stream:
            if isinstance(event, Attempt):
                effort = event.plan.effort
            if isinstance(event, Delta):
                answer.append(event.text)
                usage = event.usage or usage
                actual = event.model or actual
    if re.sub(r"[\s.*" + chr(96) + r"]", "", "".join(answer)).upper() != "OK":
        raise RuntimeError("the model did not return the expected reply")
    if usage is None or usage.cost != 0:
        raise RuntimeError("the gateway did not report a zero-cost completion")
    print(
        f"PASS {model.id} · effort {effort} · "
        f"{service.status(model).latency_ms} ms to first output · cost {usage.cost}",
        flush=True,
    )
    return actual


async def wait_for(pilot, predicate, message: str) -> None:
    try:
        async with asyncio.timeout(5):
            while not predicate():
                await pilot.pause(0.05)
    except TimeoutError as error:
        raise RuntimeError(message) from error


async def render_live(service: ChatService, model: Model) -> None:
    with TemporaryDirectory(prefix="kilo-tui-live-") as directory:
        history = History(Path(directory))
        app = ChatApp(service, history, model.id)
        async with asyncio.timeout(95), app.run_test(size=(110, 32)) as pilot:
            await wait_for(
                pilot,
                lambda: app.selected is not None and not app.loading_models,
                "the TUI did not finish catalog discovery",
            )
            assert app.selected.id == model.id, "the TUI did not select the requested model"
            await pilot.press("f2")
            await wait_for(
                pilot,
                lambda: isinstance(app.screen, ModelPicker),
                "F2 did not open the model picker",
            )
            await pilot.press("escape")
            await wait_for(
                pilot,
                lambda: not isinstance(app.screen, ModelPicker) and app.prompt.has_focus,
                "Escape did not return focus to the composer",
            )
            app.prompt.load_text("Return only a Markdown Python code block containing print('OK').")
            await pilot.press("ctrl+j")
            await wait_for(
                pilot,
                lambda: (
                    app.last_card is not None
                    and (
                        app.generation is not None or bool(app.turns) or app.last_card.note.display
                    )
                ),
                "Ctrl+J did not start a turn",
            )
            while app.generation is not None:
                await pilot.pause(0.05)
            if not app.turns or not history.load():
                raise LiveTurnError(f"no saved live turn ({app.status_line.render()})")
            turn = app.turns[-1]
            peers = set(turn.contributors) - {turn.model}
            if not peers:
                raise LiveTurnError("no independent peer draft reached the lead")
            await wait_for(
                pilot, lambda: bool(app.query(CopyableFence)), "no rendered Markdown code block"
            )
            await pilot.press("f4")
            assert "print(" in app.clipboard, "F4 did not copy the code"
            assert "CTX" in str(app.metrics_line.render()), "context meter missing"
            assert app.export_screenshot().startswith("<svg"), (
                "unable to render the Textual screenshot"
            )
            print(f"PASS live team · {turn.model} synthesized {', '.join(sorted(peers))}")
            print("PASS Textual rendering, model picker, clipboard, and SQLite")


async def run(ids: list[str], minimum: int) -> int:
    async with Gateway() as gateway:
        service = ChatService(gateway)
        async with asyncio.timeout(20):
            catalog = await gateway.models()
        available = {model.id: model for model in catalog.models}
        if ids:
            unknown = [model_id for model_id in ids if model_id not in available]
            if unknown:
                raise RuntimeError(f"Unavailable requested IDs: {', '.join(unknown)}")
            candidates = [available[model_id] for model_id in dict.fromkeys(ids)]
        else:
            candidates = sorted(
                (model for model in catalog.models if model.reasoning.supported),
                key=lambda model: not model.id.startswith("stealth/"),
            )
        print(f"PASS GET /models · {len(available)} eligible free text routes", flush=True)
        passed: list[Model] = []
        resolved_ids: set[str] = set()
        for start in range(0, len(candidates), 3):
            batch = candidates[start : start + 3]
            outcomes = await asyncio.gather(
                *(try_model(service, model) for model in batch), return_exceptions=True
            )
            shared_limit = False
            for model, outcome in zip(batch, outcomes, strict=True):
                if isinstance(outcome, GatewayError):
                    print(f"FAIL {model.id} · {outcome.label}", flush=True)
                    shared_limit |= outcome.shared_limit
                elif isinstance(outcome, (TimeoutError, RuntimeError)):
                    print(f"FAIL {model.id} · {str(outcome) or 'timeout'}", flush=True)
                elif isinstance(outcome, BaseException):
                    raise outcome
                elif outcome not in resolved_ids:
                    passed.append(model)
                    resolved_ids.add(outcome)
            if len(passed) >= minimum or shared_limit:
                break
        if len(passed) < minimum:
            raise RuntimeError(f"Verified {len(passed)} distinct routes. Required {minimum}.")

    ordered = sorted(passed, key=lambda model: model.reasoning.strongest != "max")
    for model in ordered:
        try:
            async with Gateway() as gateway:
                render_service = ChatService(gateway)
                render_service.health.update({item.id: service.status(item) for item in passed})
                await render_live(render_service, model)
        except (LiveTurnError, TimeoutError) as error:
            print(f"FAIL TUI on {model.id} · {error or 'live turn timed out'}", flush=True)
        else:
            print(f"PASS live integration · {len(passed)} distinct anonymous models")
            return 0
    raise RuntimeError("No verified route finished the live TUI turn in time.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model", action="append", default=[], help="Limit to a catalog model by ID"
    )
    parser.add_argument(
        "--minimum", type=int, default=3, help="Number of distinct routes to verify"
    )
    args = parser.parse_args()
    if args.minimum < 1:
        parser.error("--minimum must be positive")
    try:
        raise SystemExit(asyncio.run(run(args.model, args.minimum)))
    except (AssertionError, GatewayError, RuntimeError, TimeoutError) as error:
        parser.exit(1, f"Live integration failed: {str(error) or type(error).__name__}\n")
