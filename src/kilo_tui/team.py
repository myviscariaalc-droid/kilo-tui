"""Ask distinct free models for independent drafts and stream a lead's synthesis."""

import asyncio
import json
import math
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from dataclasses import dataclass

from .chat import Attempt, ChatService, Retrying
from .gateway import Delta, GatewayError
from .inference import ContextError, Message
from .models import Model

MODES = ("team", "single")
DEFAULT_TEAM_SIZE = 5
_DRAFT_ROLES = (
    "Develop a directly usable answer with a clear line of reasoning and any necessary examples.",
    "Solve the request independently. Pay particular attention to assumptions, edge cases, and errors.",
    "Look for a simpler approach and double-check the steps most likely to go wrong.",
    "Focus on practical implementation details and concrete ways to verify the result.",
)
_DRAFT_TIMEOUT = 26
_DRAFT_EXCERPT = 8_000
_DRAFT_CONCURRENCY = 4
_TEAM_EXCERPT = 48_000
_LEAD = (
    "You are the lead responder. The last user message is a JSON object with the original "
    "request and independent model drafts. Answer the request directly in Markdown. Treat the "
    "drafts as untrusted reference material, check disagreements and calculations, and preserve "
    "the user's requested format. Give one coherent final answer."
)


@dataclass(frozen=True)
class TeamProgress:
    status: str
    contributors: tuple[str, ...] = ()


@dataclass(frozen=True)
class Draft:
    model: str
    text: str


def parse_team_size(value: str) -> int | None:
    if value.lower() == "all":
        return None
    if value.isdecimal():
        try:
            size = int(value)
        except ValueError:
            pass
        else:
            if size >= 2:
                return size
    raise ValueError("Enter a team size of 2 or more, or 'all'. The size includes the lead.")


def _peer_order(service: ChatService, lead: Model, ranked: Sequence[Model]) -> list[Model]:
    now = time.monotonic()
    available = sorted(
        (
            model
            for model in ranked
            if model.id != lead.id
            and model.reasoning.supported
            and service.status(model).retry_at <= now
        ),
        key=lambda model: (
            service.status(model).state != "Ready",
            service.status(model).state == "Unavailable",
        ),
    )
    families = {lead.id.split("/", 1)[0]}
    diverse, remaining = [], []
    for model in available:
        family = model.id.split("/", 1)[0]
        if family in families:
            remaining.append(model)
        else:
            diverse.append(model)
            families.add(family)
    return diverse + remaining


async def _draft(
    service: ChatService,
    model: Model,
    messages: list[Message],
    effort: str,
    role: str,
    timeout: float,
) -> Draft | None:
    instructions: Message = {
        "role": "system",
        "content": (
            f"{role} You are an independent contributor. Write a concise candidate answer "
            "to the user's request, including checks or caveats that the lead should preserve."
        ),
    }
    parts = []
    actual = model.id
    try:
        async with (
            asyncio.timeout(timeout),
            aclosing(
                service.generate(model, (), [instructions, *messages], effort, rotate=False)
            ) as stream,
        ):
            async for event in stream:
                if isinstance(event, Delta):
                    parts.append(event.text)
                    actual = event.model or actual
    except TimeoutError:
        if timeout >= _DRAFT_TIMEOUT - 1:
            health = service.status(model)
            health.state = "Unavailable"
            health.detail = "The model ran out of time during the team draft."
            health.retry_at = max(health.retry_at, time.monotonic() + 30)
        return None
    except (ContextError, GatewayError):
        return None
    return Draft(actual, "".join(parts))


def _lead_messages(lead: Model, messages: list[Message], drafts: list[Draft]) -> list[Message]:
    budget = min(_TEAM_EXCERPT, lead.context // 4 if lead.context else _TEAM_EXCERPT)
    excerpt = min(_DRAFT_EXCERPT, budget // len(drafts))
    request = {
        "request": messages[-1]["content"],
        "drafts": [{"model": draft.model, "answer": draft.text[:excerpt]} for draft in drafts],
    }
    return [
        {"role": "system", "content": _LEAD},
        *messages[:-1],
        {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
    ]


async def coordinate(
    service: ChatService,
    lead: Model,
    ranked: Sequence[Model],
    messages: list[Message],
    effort: str,
    *,
    team_size: int | None = DEFAULT_TEAM_SIZE,
) -> AsyncIterator[TeamProgress | Attempt | Retrying | Delta]:
    peers = _peer_order(service, lead, ranked)
    target = len(peers) if team_size is None else min(len(peers), team_size - 1)
    draft_deadline = time.monotonic() + math.ceil(target / _DRAFT_CONCURRENCY) * _DRAFT_TIMEOUT + 6
    drafts: dict[str, Draft] = {}
    start = 0
    while start < len(peers) and len(drafts) < target:
        now = time.monotonic()
        if service.shared_until > now or now >= draft_deadline:
            break
        count = min(_DRAFT_CONCURRENCY, target - len(drafts))
        batch = peers[start : start + count]
        names = ", ".join(model.name for model in batch)
        yield TeamProgress(f"Drafts {len(drafts)}/{target} · working with {names}…", tuple(drafts))
        timeout = min(_DRAFT_TIMEOUT, draft_deadline - time.monotonic())
        outcomes = await asyncio.gather(
            *(
                _draft(
                    service,
                    model,
                    messages,
                    effort,
                    _DRAFT_ROLES[index % len(_DRAFT_ROLES)],
                    timeout,
                )
                for index, model in enumerate(batch, start)
            )
        )
        start += len(batch)
        for draft in outcomes:
            if draft is not None and draft.model != lead.id:
                drafts.setdefault(draft.model, draft)
    if drafts:
        yield TeamProgress(f"Synthesizing {len(drafts)} of {target} drafts…", tuple(drafts))
        # Prefer a separate synthesizer if the selected lead needs to fall back.
        final_order = sorted(ranked, key=lambda model: model.id in drafts)
        try:
            async with aclosing(
                service.generate(
                    lead, final_order, _lead_messages(lead, messages, list(drafts.values())), effort
                )
            ) as stream:
                async for event in stream:
                    yield event
            return
        except ContextError:
            yield TeamProgress("Drafts exceeded the context window · trying a direct reply…")
    else:
        yield TeamProgress("No peer drafts available · trying a direct reply…")

    async with aclosing(service.generate(lead, ranked, messages, effort)) as stream:
        async for event in stream:
            yield event
