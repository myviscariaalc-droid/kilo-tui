"""Route a turn across free models and normalize their reasoning streams."""

import asyncio
import math
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from dataclasses import dataclass, replace

from .gateway import Delta, Gateway, GatewayError, Usage
from .inference import OUTPUT_CAP, ContextError, Message, RequestPlan, plan_request
from .models import Model, Reasoning

_RETRY_WAIT = 4.0
_MAX_ATTEMPTS = 5
_RETIRED = {404, 410}


class ThinkTags:
    """Recognize leading think blocks, leaving literal tags in the answer alone."""

    def __init__(self) -> None:
        self.phase = "prefix"
        self.pending = ""

    def feed(self, text: str) -> tuple[str, str]:
        pending, self.pending = self.pending + text, ""
        trace = []
        while pending:
            if self.phase == "answer":
                return pending, "".join(trace)
            if self.phase == "prefix":
                body = pending.lstrip()
                if body.lower().startswith("<think>"):
                    self.phase, pending = "thinking", body[7:]
                    continue
                if "<think>".startswith(body.lower()):
                    self.pending = pending
                    break
                self.phase = "answer"
                continue
            index = pending.lower().find("</think>")
            if index >= 0:
                trace.append(pending[:index])
                self.phase, pending = "prefix", pending[index + 8 :]
                continue
            index = pending.rfind("<")
            if index >= 0 and "</think>".startswith(pending[index:].lower()):
                pending, self.pending = pending[:index], pending[index:]
            trace.append(pending)
            break
        return "", "".join(trace)

    def finish(self) -> tuple[str, str]:
        if self.phase == "thinking":
            return "", self.pending
        return self.pending, ""


@dataclass
class Health:
    state: str = "Unmeasured"
    latency_ms: int | None = None
    retry_at: float = 0.0
    detail: str = ""

    @property
    def label(self) -> str:
        wait = max(0, math.ceil(self.retry_at - time.monotonic()))
        if wait:
            delay = f"{wait}s" if wait < 120 else f"{math.ceil(wait / 60)}m"
            return f"{self.state} · {delay}"
        return self.state


@dataclass(frozen=True)
class Attempt:
    model: Model
    plan: RequestPlan
    started: float


@dataclass(frozen=True)
class Retrying:
    model: Model
    issue: str


class ChatService:
    def __init__(self, gateway: Gateway) -> None:
        self.gateway = gateway
        self.health: dict[str, Health] = {}
        self.shared_until = 0.0

    def status(self, model: Model) -> Health:
        return self.health.setdefault(
            model.id, Health("Unverified" if model.unlisted else "Unmeasured")
        )

    def _check_shared_limit(self) -> None:
        wait = math.ceil(self.shared_until - time.monotonic())
        if wait > 0:
            raise GatewayError(
                f"Kilo's anonymous quota is cooling down. Try again in {wait}s.",
                429,
                retry_after=wait,
                shared_limit=True,
            )

    async def _exchange(self, attempt: Attempt, deadline: float) -> AsyncIterator[Delta]:
        model = attempt.model
        health = self.status(model)
        health.state = "Checking"
        health.detail = ""
        health.latency_ms = None
        tags = ThinkTags()
        visible = False
        try:
            async with (
                asyncio.timeout(deadline),
                aclosing(self.gateway.stream(attempt.plan.payload)) as stream,
            ):
                async for delta in stream:
                    text, trace = tags.feed(delta.text)
                    delta = replace(delta, text=text, thinking=delta.thinking or trace)
                    if health.latency_ms is None and (
                        text.strip() or delta.thinking or delta.hidden_thinking
                    ):
                        health.latency_ms = round((time.monotonic() - attempt.started) * 1000)
                    visible |= bool(text.strip())
                    yield delta
            text, trace = tags.finish()
            if text or trace:
                visible |= bool(text.strip())
                yield Delta(text=text, thinking=trace)
            if not visible:
                raise GatewayError("The model returned no answer text.", retryable=True)
        except asyncio.CancelledError:
            health.state = "Cancelled"
            raise
        except (GatewayError, TimeoutError) as error:
            if isinstance(error, TimeoutError):
                problem = GatewayError("The model did not finish in time.", retryable=True)
            else:
                problem = error
            health.detail = problem.label
            health.state = "Busy" if problem.status in {429, 503} else "Unavailable"
            if problem.retryable or problem.status in _RETIRED:
                if problem.retry_after is not None:
                    delay = problem.retry_after
                elif problem.shared_limit or problem.status in _RETIRED:
                    delay = 60
                else:
                    delay = 2 if problem.status in {429, 503} else 15
                health.retry_at = time.monotonic() + delay
                if problem.shared_limit:
                    self.shared_until = max(self.shared_until, health.retry_at)
            if error is problem:
                raise
            raise problem from error
        else:
            health.state = "Ready"
            health.retry_at = 0.0

    async def generate(
        self,
        model: Model,
        ranked: Sequence[Model],
        messages: list[Message],
        effort: str = "max",
        *,
        output_cap: int = OUTPUT_CAP,
        rotate: bool = True,
    ) -> AsyncIterator[Attempt | Retrying | Delta]:
        self._check_shared_limit()
        candidates = [model]
        if rotate:
            candidates += sorted(
                (entry for entry in ranked if entry.id != model.id and entry.reasoning.supported),
                key=lambda entry: self.status(entry).state == "Unavailable",
            )

        pending = candidates.copy()
        retried: set[str] = set()
        last_issue: GatewayError | ContextError | None = None
        attempts = 0
        waited = False
        while pending and attempts < _MAX_ATTEMPTS:
            self._check_shared_limit()
            now = time.monotonic()
            available = next(
                (entry for entry in pending if self.status(entry).retry_at <= now), None
            )
            if available is None:
                ready_in = min(self.status(entry).retry_at for entry in pending) - now
                if waited or ready_in > _RETRY_WAIT:
                    if last_issue:
                        raise last_issue
                    raise GatewayError(
                        f"Models are cooling down. Try again in {math.ceil(ready_in)}s."
                    )
                waited = True
                await asyncio.sleep(max(0, ready_in))
                continue
            pending.remove(available)
            try:
                plan = plan_request(available, messages, effort, output_cap=output_cap)
            except ContextError as error:
                last_issue = error
                continue
            attempt = Attempt(available, plan, time.monotonic())
            attempts += 1
            yield attempt
            visible = False
            try:
                async with aclosing(self._exchange(attempt, 180)) as stream:
                    async for delta in stream:
                        visible |= bool(delta.text.strip())
                        yield delta
                return
            except GatewayError as error:
                if (
                    visible
                    or error.shared_limit
                    or not (error.retryable or error.status in _RETIRED)
                ):
                    raise
                last_issue = error
                if error.status in {429, 503} and available.id not in retried:
                    retried.add(available.id)
                    pending.append(available)
                if pending and attempts < _MAX_ATTEMPTS:
                    yield Retrying(available, error.label)
        if last_issue is not None:
            raise last_issue
        raise GatewayError("No free model is available.")

    async def probe(self, model: Model) -> Model:
        """Measure a single route. An unlisted alias must also report explicit zero cost."""
        self._check_shared_limit()
        health = self.status(model)
        delay = math.ceil(health.retry_at - time.monotonic())
        if delay > 0:
            raise GatewayError(f"{model.name} is cooling down. Try again in {delay}s.")
        plan = plan_request(
            model,
            [{"role": "user", "content": "Respond with exactly the two letters OK."}],
            output_cap=1024,
        )
        attempt = Attempt(model, plan, time.monotonic())
        usage: Usage | None = None
        reasoning_seen = False
        async with aclosing(self._exchange(attempt, 22)) as stream:
            async for delta in stream:
                usage = delta.usage or usage
                reasoning_seen |= bool(delta.thinking or delta.hidden_thinking)
        if model.unlisted:
            if usage is None or usage.cost != 0:
                health.state = "Unverified"
                raise GatewayError("This unlisted route did not report a zero-cost completion.")
            if reasoning_seen or usage.reasoning:
                return replace(model, reasoning=Reasoning(parameter="reasoning"))
        return model
