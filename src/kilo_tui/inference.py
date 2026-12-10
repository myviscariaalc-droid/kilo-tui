"""Compose compatible reasoning requests and keep complete exchanges within context."""

from dataclasses import dataclass
from typing import TypedDict

from .models import EFFORTS, Model, Reasoning

OUTPUT_CAP = 65_536


class Message(TypedDict):
    role: str
    content: str


class ContextError(ValueError):
    pass


def estimated_tokens(text: str) -> int:
    return (len(text.encode("utf-8")) + 3) // 4


def prompt_tokens(messages: list[Message]) -> int:
    return 3 + sum(4 + estimated_tokens(message["content"]) for message in messages)


def reasoning_fields(settings: Reasoning, effort: str, output: int) -> tuple[dict, str]:
    if not settings.supported:
        return {}, "unavailable"

    if effort == "off":
        if settings.always_on or (settings.efforts and not settings.toggle):
            effort = "max"
        elif settings.parameter == "reasoning_effort":
            return {"reasoning_effort": "none"}, "off"
        else:
            return {"reasoning": {"enabled": False}}, "off"

    if settings.budget:
        minimum, maximum = settings.budget
        usable = output - max(32, output // 5)
        share = {"minimal": 8, "low": 4, "medium": 2, "high": 1, "xhigh": 1, "max": 1}[effort]
        if usable >= minimum:
            budget = min(maximum, max(minimum, usable // share))
            return {
                "reasoning": {"enabled": True, "max_tokens": budget}
            }, f"{budget:,} token budget"
        return {"reasoning": {"enabled": True}}, "on"

    if settings.efforts:
        level = next(
            (
                goal
                for goal in reversed(settings.efforts)
                if EFFORTS.index(goal) <= EFFORTS.index(effort)
            ),
            settings.efforts[0],
        )
    elif settings.always_on or settings.toggle:
        level = "high"
    else:
        level = min(effort, "high", key=EFFORTS.index)

    if settings.parameter == "reasoning_effort":
        return {"reasoning_effort": level}, level
    label = "on" if settings.always_on or settings.toggle and not settings.efforts else level
    return {"reasoning": {"enabled": True, "effort": level}}, label


@dataclass(frozen=True)
class RequestPlan:
    payload: dict
    input_tokens: int
    dropped_turns: int
    effort: str


def plan_request(
    model: Model,
    messages: list[Message],
    effort: str = "max",
    *,
    output_cap: int = OUTPUT_CAP,
) -> RequestPlan:
    """Plan a fresh window for each provider, retaining the latest prompt."""
    retained = list(messages)
    used = prompt_tokens(retained)
    output = min(output_cap, model.max_output or OUTPUT_CAP)
    dropped = 0

    if model.context:
        # Leave slack for tokenizer differences when the gateway reports a window.
        input_limit = model.context - min(1024, model.context // 20)
        output = min(output, max(1, model.context // 2))
        prefix = int(bool(retained and retained[0]["role"] == "system"))
        start = prefix
        while used + output > input_limit and start + 2 < len(retained):
            used -= sum(4 + estimated_tokens(msg["content"]) for msg in retained[start : start + 2])
            start += 2
            dropped += 1
        retained = retained[:prefix] + retained[start:]
        output = min(output, input_limit - used)
        if output < 1:
            raise ContextError(f"The latest prompt is too large for {model.name}.")

    extra, applied = reasoning_fields(model.reasoning, effort, output)
    if model.include_reasoning and applied not in {"off", "unavailable"}:
        extra["include_reasoning"] = True
    return RequestPlan(
        {
            "model": model.id,
            "messages": retained,
            "stream": True,
            "stream_options": {"include_usage": True},
            model.output_parameter: output,
            **extra,
        },
        used,
        dropped,
        applied,
    )
