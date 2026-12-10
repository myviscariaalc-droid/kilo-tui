import json
from decimal import Decimal

import httpx
import pytest

from kilo_tui.gateway import Gateway, GatewayError, retry_delay
from kilo_tui.inference import plan_request
from kilo_tui.models import Model

MODEL = Model("example/keyless:free", "Example")
PROMPT = [{"role": "user", "content": "Say OK"}]


def sse(*events: dict | str) -> httpx.Response:
    data = "".join(
        f"data: {json.dumps(event) if isinstance(event, dict) else event}\n\n" for event in events
    )
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=data)


async def test_keyless_catalog_and_stream_use_only_anonymous_credentials(monkeypatch):
    monkeypatch.setenv("KILO_API_KEY", "ignored")
    monkeypatch.setenv("OPENAI_API_KEY", "ignored")
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.host == "api.kilo.ai"
        assert request.headers["Authorization"] == "Bearer anonymous"
        if request.method == "GET":
            assert request.url.path == "/api/gateway/models"
            return httpx.Response(200, json={"data": [{"id": MODEL.id}]})
        assert request.url.path == "/api/gateway/chat/completions"
        assert request.headers["Accept"] == "text/event-stream"
        assert json.loads(request.content)["model"] == MODEL.id
        return sse(
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "reasoning": "trace",
                            "reasoning_details": [
                                {"type": "reasoning.text", "text": "trace"},
                                {"type": "reasoning.encrypted", "data": "private-bytes"},
                            ],
                        },
                    }
                ]
            },
            {"model": MODEL.id, "choices": [{"delta": {"content": "OK"}, "finish_reason": "stop"}]},
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 11,
                    "completion_tokens": 7,
                    "cost": 0,
                    "completion_tokens_details": {"reasoning_tokens": 3},
                },
            },
            "[DONE]",
        )

    async with Gateway(transport=httpx.MockTransport(handler)) as gateway:
        assert (await gateway.models()).models[0].id == MODEL.id
        events = [event async for event in gateway.stream(plan_request(MODEL, PROMPT).payload)]
    assert len(requests) == 2
    assert events[0].thinking == "trace"
    assert events[0].hidden_thinking
    assert "private-bytes" not in repr(events)
    assert events[1].text == "OK"
    assert events[1].finish == "stop"
    assert events[2].usage is not None
    assert events[2].usage.cost == Decimal("0")
    assert events[2].usage.reasoning == 3


async def test_reads_multiline_sse_and_text_summary():
    response = httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        text=": keepalive\r\n\r\nevent: message\r\n"
        'data: {"choices":[\r\n'
        'data: {"delta":{"reasoning_details":[{"type":"reasoning.summary","summary":"A summary"}]}}]}\r\n\r\n'
        "data: [DONE]\r\n\r\n",
    )
    async with Gateway(transport=httpx.MockTransport(lambda _: response)) as gateway:
        (event,) = [event async for event in gateway.stream({})]
    assert event.thinking == "A summary"


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (sse({"choices": [{"delta": {"content": "partial"}}]}), "before a completion signal"),
        (sse("broken"), "malformed stream event"),
        (sse({"usage": {"cost": 0.1}}, "[DONE]"), "nonzero cost"),
        (httpx.Response(200, text="OK"), "without an event stream"),
    ],
)
async def test_handles_protocol_and_cost_failures(response, message):
    async with Gateway(transport=httpx.MockTransport(lambda _: response)) as gateway:
        with pytest.raises(GatewayError, match=message):
            async for _ in gateway.stream({}):
                pass


async def test_distinguishes_shared_http_rate_limits_from_provider_overload():
    failures = iter(
        [
            httpx.Response(
                429,
                headers={"Retry-After": "9"},
                json={
                    "error": {
                        "message": "Anonymous rate limit exceeded per IP address",
                    }
                },
            ),
            sse({"error": {"code": "overloaded_error", "message": "Provider overloaded"}}),
        ]
    )
    async with Gateway(transport=httpx.MockTransport(lambda _: next(failures))) as gateway:
        with pytest.raises(GatewayError) as result:
            async for _ in gateway.stream({}):
                pass
        assert result.value.status == 429
        assert result.value.retry_after == 9
        assert result.value.shared_limit
        with pytest.raises(GatewayError) as result:
            async for _ in gateway.stream({}):
                pass
        assert result.value.status == 503
        assert result.value.retryable
        assert not result.value.shared_limit


def test_retry_after_accepts_http_date_and_rejects_invalid_values():
    assert retry_delay("Wed, 01 Jan 1997 00:00:00 GMT") == 0
    assert retry_delay("incorrect") is None
    assert retry_delay("12") == 12
