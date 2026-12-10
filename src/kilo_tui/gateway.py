"""Anonymous HTTP transport and OpenAI-compatible server-sent event decoding."""

import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from importlib.metadata import version

import httpx

from .models import Catalog, count, items, number, obj, select_models

GATEWAY_URL = "https://api.kilo.ai/api/gateway"
MAX_FRAME = 8_388_608


class GatewayError(Exception):
    def __init__(
        self,
        message: str,
        status: int | None = None,
        *,
        retry_after: float | None = None,
        shared_limit: bool = False,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        self.shared_limit = shared_limit
        self.retryable = (
            status in {408, 425, 429, 500, 502, 503, 504} if retryable is None else retryable
        )

    @property
    def label(self) -> str:
        return f"HTTP {self.status} · {self}" if self.status is not None else str(self)


@dataclass(frozen=True)
class Usage:
    input: int | None
    output: int | None
    reasoning: int | None
    cost: Decimal | None

    @classmethod
    def parse(cls, value: dict) -> "Usage":
        return cls(
            count(value.get("prompt_tokens")),
            count(value.get("completion_tokens")),
            count(obj(value.get("completion_tokens_details")).get("reasoning_tokens")),
            number(value.get("cost")),
        )


@dataclass(frozen=True)
class Delta:
    text: str = ""
    thinking: str = ""
    hidden_thinking: bool = False
    usage: Usage | None = None
    finish: str = ""
    model: str = ""


def retry_delay(value: str | None) -> float | None:
    if not value:
        return None
    seconds = number(value)
    if seconds is not None:
        return float(max(0, min(seconds, 31_536_000)))
    try:
        when = parsedate_to_datetime(value)
        when = when if when.tzinfo is not None else when.replace(tzinfo=UTC)
        return max(0.0, (when - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def _error(
    value: object,
    status: int | None = None,
    delay: float | None = None,
) -> GatewayError:
    entry = obj(value)
    if isinstance(entry.get("error"), dict):
        entry = entry["error"]
    if status is None:
        code = str(entry.get("code", entry.get("status", "")))
        status = int(code) if re.fullmatch(r"[45]\d\d", code) else None
        if code in {"rate_limit_error", "rate_limit_exceeded", "rate_limited"}:
            status = 429
        if code in {"overloaded_error", "service_unavailable"}:
            status = 503

    raw = entry.get("message") or entry.get("error")
    if not isinstance(raw, str):
        raw = "The gateway returned an error."
    raw = " ".join("".join(ch if ch.isprintable() else " " for ch in raw).split())[:240]
    shared_limit = status == 429 and bool(
        re.search(r"anonymous|per[ -]ip|ip address|gateway-wide", raw, flags=re.IGNORECASE)
    )
    return GatewayError(raw, status, retry_after=delay, shared_limit=shared_limit)


async def _http_error(response: httpx.Response) -> GatewayError:
    # Bound error reads so a proxy error page cannot stall recovery.
    fragments = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=2048):
        fragments.extend(chunk)
        if len(fragments) >= 8192:
            break
    try:
        data = json.loads(fragments)
    except (ValueError, UnicodeError):
        data = {"message": response.reason_phrase or "The gateway rejected the request."}
    return _error(data, response.status_code, retry_delay(response.headers.get("Retry-After")))


async def _events(lines: AsyncIterator[str]) -> AsyncIterator[tuple[str, str]]:
    frame: list[str] = []
    event = ""
    size = 0
    async for line in lines:
        if not line:
            if frame:
                yield event, "\n".join(frame)
            frame, event, size = [], "", 0
            continue
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "event":
            event = value
        if field == "data":
            size += len(value) + 1
            if size > MAX_FRAME:
                raise GatewayError("The gateway sent an oversized stream event.")
            frame.append(value)
    if frame:
        yield event, "\n".join(frame)


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _delta(frame: dict) -> Delta:
    choice = next(
        (choice for choice in items(frame.get("choices")) if obj(choice).get("index", 0) == 0),
        {},
    )
    choice = obj(choice)
    delta = obj(choice.get("delta"))
    details = [obj(detail) for detail in items(delta.get("reasoning_details"))]
    thinking = _text(delta.get("reasoning")) or _text(delta.get("reasoning_content"))
    if not thinking:
        thinking = "".join(
            _text(detail.get("text") or detail.get("summary"))
            for detail in details
            if detail.get("type") in ("reasoning.text", "reasoning.summary")
        )
    usage = obj(frame.get("usage"))
    return Delta(
        text=_text(delta.get("content")),
        thinking=thinking,
        hidden_thinking=any(detail.get("type") == "reasoning.encrypted" for detail in details),
        usage=Usage.parse(usage) if usage else None,
        finish=_text(choice.get("finish_reason")),
        model=_text(frame.get("model")),
    )


class Gateway:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.client = httpx.AsyncClient(
            base_url=f"{GATEWAY_URL}/",
            transport=transport,
            headers={
                "Authorization": "Bearer anonymous",
                "User-Agent": f"kilo-tui/{version('kilo-tui')}",
            },
            timeout=httpx.Timeout(45, connect=10),
        )

    async def __aenter__(self) -> "Gateway":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.client.aclose()

    async def models(self) -> Catalog:
        try:
            async with self.client.stream(
                "GET", "models", headers={"Accept": "application/json"}
            ) as response:
                if not response.is_success:
                    raise await _http_error(response)
                await response.aread()
                data = obj(response.json()).get("data")
        except httpx.RequestError as error:
            raise self._network_error(error) from error
        except ValueError as error:
            raise GatewayError("The gateway returned an invalid model catalog.") from error
        if not isinstance(data, list):
            raise GatewayError("The gateway returned a model catalog without a data list.")
        return select_models(data)

    async def stream(self, payload: dict) -> AsyncIterator[Delta]:
        try:
            async with self.client.stream(
                "POST", "chat/completions", json=payload, headers={"Accept": "text/event-stream"}
            ) as response:
                if not response.is_success:
                    raise await _http_error(response)
                if "text/event-stream" not in response.headers.get("Content-Type", "").lower():
                    raise GatewayError("The gateway returned a response without an event stream.")
                finished = False
                async for event, value in _events(response.aiter_lines()):
                    if value.strip() == "[DONE]":
                        return
                    try:
                        frame = obj(json.loads(value))
                    except ValueError as error:
                        raise GatewayError(
                            "The gateway returned a malformed stream event.", retryable=True
                        ) from error
                    if event == "error" or frame.get("error"):
                        raise _error(frame, delay=retry_delay(response.headers.get("Retry-After")))
                    delta = _delta(frame)
                    if delta.usage and delta.usage.cost not in (None, 0):
                        raise GatewayError(
                            "The gateway reported a nonzero cost for an anonymous request."
                        )
                    finished |= bool(delta.finish)
                    yield delta
                if not finished:
                    raise GatewayError(
                        "The stream ended before a completion signal.", retryable=True
                    )
        except httpx.RequestError as error:
            raise self._network_error(error) from error

    @staticmethod
    def _network_error(error: httpx.RequestError) -> GatewayError:
        message = (
            "The gateway timed out."
            if isinstance(error, httpx.TimeoutException)
            else "The gateway connection was interrupted."
        )
        return GatewayError(message, retryable=True)
