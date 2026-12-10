import json

import httpx
import pytest

from kilo_tui.chat import Attempt, ChatService, Retrying, ThinkTags
from kilo_tui.gateway import Delta, Gateway, GatewayError
from kilo_tui.models import Model, Reasoning

FIRST = Model("example/first:free", "First", reasoning=Reasoning("reasoning"))
SECOND = Model("example/second:free", "Second", reasoning=Reasoning("reasoning"))
PLAIN = Model("example/plain:free", "Plain")
PROMPT = [{"role": "user", "content": "Hello"}]


def sse(*events: dict | str) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        text="".join(
            f"data: {json.dumps(item) if isinstance(item, dict) else item}\n\n" for item in events
        ),
    )


def test_think_tags_support_split_delimiters_and_preserve_answer_literals():
    parser = ThinkTags()
    text, trace = [], []
    for fragment in ("  <TH", "INK>Plan", "</thi", "nk>", "\n", "Explain ", "<think> tags."):
        answer, thoughts = parser.feed(fragment)
        text.append(answer)
        trace.append(thoughts)
    assert "".join(text) == "\nExplain <think> tags."
    assert "".join(trace) == "Plan"
    assert parser.finish() == ("", "")


async def test_rotates_on_temporary_failure_and_cools_down_the_primary():
    calls = []

    def handler(request):
        model = json.loads(request.content)["model"]
        calls.append(model)
        if model == FIRST.id:
            return sse(
                {"choices": [{"delta": {"content": "<think>discarded</think>"}}]},
                {"error": {"code": 503, "message": "Try again"}},
            )
        return sse(
            {"choices": [{"delta": {"content": "<think>keep</think>OK"}, "finish_reason": "stop"}]},
            "[DONE]",
        )

    async with Gateway(transport=httpx.MockTransport(handler)) as gateway:
        chat = ChatService(gateway)
        events = [event async for event in chat.generate(FIRST, (FIRST, PLAIN, SECOND), PROMPT)]
        assert calls == [FIRST.id, SECOND.id]
        assert [event.model for event in events if isinstance(event, Attempt)] == [FIRST, SECOND]
        assert len([event for event in events if isinstance(event, Retrying)]) == 1
        assert [event.text for event in events if isinstance(event, Delta) and event.text] == ["OK"]
        assert chat.status(FIRST).state == "Busy"
        assert chat.status(SECOND).latency_ms is not None


async def test_retries_once_after_an_immediate_retry_after():
    calls = 0

    def handler(_):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                429, headers={"Retry-After": "0"}, json={"error": "Provider busy"}
            )
        return sse({"choices": [{"delta": {"content": "OK"}, "finish_reason": "stop"}]}, "[DONE]")

    async with Gateway(transport=httpx.MockTransport(handler)) as gateway:
        chat = ChatService(gateway)
        events = [event async for event in chat.generate(FIRST, (), PROMPT)]
    assert calls == 2
    assert any(isinstance(event, Delta) and event.text == "OK" for event in events)


@pytest.mark.parametrize("shared", [True, False])
async def test_does_not_retry_shared_limits_or_an_interrupted_visible_answer(shared):
    calls = []

    def handler(request):
        calls.append(request)
        if shared:
            return httpx.Response(429, json={"message": "Anonymous rate limit exceeded per IP"})
        return sse(
            {"choices": [{"delta": {"content": "partial"}}]},
            {"error": {"code": 503, "message": "overloaded"}},
        )

    async with Gateway(transport=httpx.MockTransport(handler)) as gateway:
        chat = ChatService(gateway)
        with pytest.raises(GatewayError):
            async for _ in chat.generate(FIRST, (SECOND,), PROMPT):
                pass
        if shared:
            with pytest.raises(GatewayError, match="anonymous quota"):
                async for _ in chat.generate(SECOND, (FIRST,), PROMPT):
                    pass
    assert len(calls) == 1


async def test_unlisted_model_requires_explicit_zero_cost_to_activate():
    alias = Model("stealth/new", "New", unlisted=True)
    responses = iter(
        [
            sse({"choices": [{"delta": {"content": "OK"}, "finish_reason": "stop"}]}, "[DONE]"),
            sse(
                {
                    "choices": [
                        {"delta": {"content": "OK", "reasoning": "trace"}, "finish_reason": "stop"}
                    ],
                    "usage": {"cost": 0},
                },
                "[DONE]",
            ),
        ]
    )
    async with Gateway(transport=httpx.MockTransport(lambda _: next(responses))) as gateway:
        chat = ChatService(gateway)
        with pytest.raises(GatewayError, match="did not report a zero-cost"):
            await chat.probe(alias)
        assert (await chat.probe(alias)).reasoning.supported
