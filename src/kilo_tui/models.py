"""Interpret the public Kilo model catalog without assuming a fixed set of promotions."""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
MODEL_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_./:-]{0,199}")
_MODEL_SIZE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*b\b", re.IGNORECASE)
_SPECIALIZED = re.compile(
    r"(?:^|[-_/:])(?:embeddings?|rerank(?:er)?|moderation|toolcall)(?=$|[-_/:])",
    re.IGNORECASE,
)
_PRICE_FIELDS = {
    "prompt",
    "completion",
    "input",
    "output",
    "request",
    "image",
    "audio",
    "video",
    "web_search",
    "internal_reasoning",
    "input_cache_read",
    "input_cache_write",
    "output_cache_read",
    "output_cache_write",
}


def obj(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def items(value: Any) -> list:
    return value if isinstance(value, list) else []


def count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def number(value: Any) -> Decimal | None:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return parsed if parsed.is_finite() else None


@dataclass(frozen=True)
class Reasoning:
    parameter: str = ""
    efforts: tuple[str, ...] = ()
    budget: tuple[int, int] | None = None
    always_on: bool = False
    toggle: bool = False

    @property
    def supported(self) -> bool:
        return bool(self.parameter or self.always_on)

    @property
    def strongest(self) -> str:
        if self.budget:
            return "budget"
        if self.efforts:
            return self.efforts[-1]
        return "high" if self.parameter else "on"


@dataclass(frozen=True)
class Model:
    id: str
    name: str
    context: int | None = None
    max_output: int | None = None
    output_parameter: str = "max_tokens"
    reasoning: Reasoning = Reasoning()
    featured: bool = False
    unlisted: bool = False
    include_reasoning: bool = False


@dataclass(frozen=True)
class Catalog:
    models: tuple[Model, ...]
    aliases: tuple[Model, ...] = ()
    listed_ids: frozenset[str] = frozenset()


def eligible_id(model_id: str, name: str = "") -> bool:
    sizes = [Decimal(size) for size in _MODEL_SIZE.findall(f"{model_id} {name}")]
    return (
        MODEL_ID.fullmatch(model_id) is not None
        and not _SPECIALIZED.search(model_id)
        and (not sizes or max(sizes) >= 8)
        and not model_id.startswith("kilo-auto/")
        and model_id != "openrouter/free"
    )


def _free(row: dict, model_id: str) -> bool:
    pricing = obj(row.get("pricing"))
    prices = {key: number(value) for key, value in pricing.items() if key in _PRICE_FIELDS}
    if row.get("isFree") is False or any(price != 0 for price in prices.values()):
        return False
    return (
        row.get("isFree") is True
        or model_id.endswith(":free")
        or (prices.get("prompt") == prices.get("completion") == 0)
        or (prices.get("input") == prices.get("output") == 0)
    )


def _reasoning(row: dict, parameters: set[str]) -> Reasoning:
    opencode = obj(row.get("opencode"))
    raw_options = opencode.get("reasoning_options")
    options = raw_options if isinstance(raw_options, list) else None
    variants = [
        reason
        for value in obj(opencode.get("variants")).values()
        if (reason := obj(obj(value).get("reasoning")))
    ]
    advertised = set()
    budget = None
    toggle = False
    for raw_option in items(options):
        option = obj(raw_option)
        match option.get("type"):
            case "effort":
                advertised.update(
                    value for value in items(option.get("values")) if isinstance(value, str)
                )
            case "toggle":
                toggle = True
            case "budget_tokens":
                high = count(option.get("max_tokens", option.get("max")))
                low = count(option.get("min_tokens", option.get("min"))) or 1
                if high and high >= low:
                    budget = (low, high)

    if options is None:
        advertised.update(
            variant["effort"] for variant in variants if isinstance(variant.get("effort"), str)
        )
        toggle = bool(advertised & {"none"})
        budgets = [count(variant.get("max_tokens")) or 0 for variant in variants]
        if budgets and max(budgets):
            budget = (1, max(budgets))

    parameter = ""
    if "reasoning" in parameters or options is not None or variants:
        parameter = "reasoning"
    elif "reasoning_effort" in parameters:
        parameter = "reasoning_effort"
    always_on = options == []
    efforts = tuple(level for level in EFFORTS[1:] if level in advertised)
    return Reasoning(parameter, efforts, budget, always_on, toggle or "none" in advertised)


def select_models(rows: list) -> Catalog:
    """Return ranked direct text models and any aliases advertised only by the free router."""
    listed = {
        row["id"]: row for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)
    }
    router = listed.get("kilo-auto/free", {})
    targets = (
        {
            target
            for target in items(obj(router.get("autoRouting")).get("models"))
            if isinstance(target, str) and eligible_id(target)
        }
        if _free(router, "kilo-auto/free")
        else set()
    )

    selected = []
    for model_id, row in listed.items():
        name = row.get("name")
        if not isinstance(name, str) or not name.strip():
            name = model_id
        if not eligible_id(model_id, name) or not _free(row, model_id):
            continue
        architecture = obj(row.get("architecture"))
        modalities = (
            items(architecture.get("input_modalities")),
            items(architecture.get("output_modalities")),
        )
        if any(values and "text" not in values for values in modalities):
            continue
        provider = obj(row.get("top_provider"))
        max_output = count(provider.get("max_completion_tokens"))
        if max_output == 0:
            continue
        parameters = {
            value for value in items(row.get("supported_parameters")) if isinstance(value, str)
        }
        selected.append(
            Model(
                id=model_id,
                name=name,
                context=count(row.get("context_length"))
                or count(provider.get("context_length"))
                or None,
                max_output=max_output,
                output_parameter="max_completion_tokens"
                if "max_completion_tokens" in parameters and "max_tokens" not in parameters
                else "max_tokens",
                reasoning=_reasoning(row, parameters),
                featured=model_id in targets,
                include_reasoning="include_reasoning" in parameters,
            )
        )

    def rank(model: Model) -> tuple:
        effort = model.reasoning.strongest
        level = EFFORTS.index(effort) if effort in EFFORTS else len(EFFORTS)
        return (
            not model.reasoning.supported,
            not model.featured,
            -level,
            -(model.context or 0),
            model.id,
        )

    aliases = tuple(Model(key, key, unlisted=True) for key in sorted(targets - listed.keys()))
    return Catalog(tuple(sorted(selected, key=rank)), aliases, frozenset(listed))
