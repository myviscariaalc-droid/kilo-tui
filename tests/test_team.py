import asyncio
import json
from contextlib import aclosing

import httpx
import pytest

from kilo_tui.chat import ChatService
from kilo_tui.gateway import Delta, Gateway
from kilo_tui.models import Model, Reasoning
from kilo_tui.team import TeamProgress, coordinate

LEAD = Model("lead/example", "Lead", reasoning=Reasoning("reasoning", ("high", "max")))
PEER_ONE = Model("one/example", "One", reasoning=Reasoning("reasoning", ("high", "xhigh")))
PEER_TWO = Model("two/example", "Two", reasoning=Reasoning("reasoning", ("high", "max")))
PROMPT = [{"role": "user", "content": "What should we ship?"}]


def response(model: str, content: str) -> httpx.Response:
    entry = {"model": model, "choices": [{"delta": {"content": content}, "finish_reason": "stop"}]}
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        text=f"data: {json.dumps(entry)}\n\ndata: [DONE]\n\n",
    )


async def test_team_runs_two_independent_peers_concurrently_and_feeds_the_lead():
    requests = {}
    arrivals = asyncio.Event()

    async def handler(request):
        body = json.loads(request.content)
        model = body["model"]
        requests[model] = body
        if model != LEAD.id:
            if PEER_ONE.id in requests and PEER_TWO.id in requests:
                arrivals.set()
            await asyncio.wait_for(arrivals.wait(), timeout=1)
            assert body["messages"][-1] == PROMPT[-1]
            assert "independent contributor" in body["messages"][0]["content"]
            return response(model, "<think>peer trace</think>Draft from " + model)
        combined = json.loads(body["messages"][-1]["content"])
        assert combined["request"] == PROMPT[-1]["content"]
        assert combined["drafts"] == [
            {"model": model.id, "answer": "Draft from " + model.id}
            for model in (PEER_ONE, PEER_TWO)
        ]
        return response(model, "<think>lead trace</think>Our answer")

    async with Gateway(transport=httpx.MockTransport(handler)) as gateway:
        service = ChatService(gateway)
        async with aclosing(
            coordinate(service, LEAD, (LEAD, PEER_ONE, PEER_TWO), PROMPT, "max")
        ) as stream:
            events = [item async for item in stream]

    assert set(requests) == {LEAD.id, PEER_ONE.id, PEER_TWO.id}
    assert requests[PEER_ONE.id]["reasoning"]["effort"] == "xhigh"
    assert requests[PEER_TWO.id]["reasoning"]["effort"] == "max"
    assert requests[LEAD.id]["reasoning"]["effort"] == "max"
    assert requests[PEER_ONE.id]["messages"][0] != requests[PEER_TWO.id]["messages"][0]
    assert any(
        isinstance(event, TeamProgress) and event.contributors == (PEER_ONE.id, PEER_TWO.id)
        for event in events
    )
    assert "".join(event.text for event in events if isinstance(event, Delta)) == "Our answer"
    assert "".join(event.thinking for event in events if isinstance(event, Delta)) == "lead trace"


@pytest.mark.parametrize("healthy", [True, False])
async def test_team_synthesizes_one_draft_or_uses_the_lead_directly(healthy):
    requests = {}

    def handler(request):
        body = json.loads(request.content)
        model = body["model"]
        requests[model] = body
        if model == PEER_ONE.id and healthy:
            return response(model, "Only useful draft")
        if model != LEAD.id:
            return httpx.Response(503, headers={"Retry-After": "59"}, json={"message": "Busy"})
        return response(model, "Final answer")

    async with Gateway(transport=httpx.MockTransport(handler)) as gateway:
        service = ChatService(gateway)
        events = [
            event async for event in coordinate(service, LEAD, (PEER_ONE, PEER_TWO), PROMPT, "max")
        ]
        status = service.status(PEER_TWO)
        assert status.state == "Busy"

    raw = requests[LEAD.id]["messages"][-1]["content"]
    if healthy:
        assert json.loads(raw)["drafts"] == [{"model": PEER_ONE.id, "answer": "Only useful draft"}]
    else:
        assert raw == PROMPT[-1]["content"]
    assert "Final answer" in [event.text for event in events if isinstance(event, Delta)]


@pytest.mark.parametrize(("team_size", "expected"), [(4, 3), (None, 6)])
async def test_wide_team_can_use_all_peers_with_bounded_concurrency(team_size, expected):
    peers = [Model(f"vendor{i}/example", f"Peer {i}", reasoning=LEAD.reasoning) for i in range(6)]
    active = 0
    peak = 0
    contributors = []

    async def handler(request):
        nonlocal active, peak
        body = json.loads(request.content)
        model = body["model"]
        if model == LEAD.id:
            contributors.extend(json.loads(body["messages"][-1]["content"])["drafts"])
            return response(model, "Synthesis")
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return response(model, "Draft")

    async with Gateway(transport=httpx.MockTransport(handler)) as gateway:
        service = ChatService(gateway)
        events = [
            item
            async for item in coordinate(
                service,
                LEAD,
                (LEAD, *peers),
                PROMPT,
                "max",
                team_size=team_size,
            )
        ]

    assert len(contributors) == expected
    assert peak == min(4, expected)
    assert any(isinstance(item, Delta) and item.text == "Synthesis" for item in events)
