import pytest

from kilo_tui.inference import ContextError, plan_request
from kilo_tui.models import Model, Reasoning, select_models

PROMPT = [{"role": "user", "content": "Hello"}]


def test_chooses_max_advertised_effort_and_caps_output():
    model = Model(
        "sample/free",
        "Sample",
        context=262_144,
        max_output=32_768,
        reasoning=Reasoning("reasoning", ("low", "high", "xhigh")),
    )
    plan = plan_request(model, PROMPT)
    assert plan.effort == "xhigh"
    assert plan.payload["reasoning"] == {"enabled": True, "effort": "xhigh"}
    assert "reasoning_effort" not in plan.payload
    assert plan.payload["max_tokens"] == 32_768
    assert plan.payload["stream_options"] == {"include_usage": True}
    assert plan_request(model, PROMPT, "medium").payload["reasoning"]["effort"] == "low"


def test_flat_effort_dialect_and_fallback_to_high():
    model = Model(
        "sample/free",
        "Sample",
        output_parameter="max_completion_tokens",
        reasoning=Reasoning("reasoning_effort"),
    )
    payload = plan_request(model, PROMPT).payload
    assert payload["reasoning_effort"] == "high"
    assert payload["max_completion_tokens"] == 65_536
    assert "reasoning" not in payload
    assert plan_request(model, PROMPT, "off").payload["reasoning_effort"] == "none"


def test_budget_only_dialect_reserves_output_and_respects_min_max():
    (model,) = select_models(
        [
            {
                "id": "sample/free",
                "isFree": True,
                "opencode": {
                    "reasoning_options": [{"type": "budget_tokens", "max": 65536, "min": 128}]
                },
            },
        ]
    ).models
    plan = plan_request(model, PROMPT, output_cap=8192)
    assert plan.payload["reasoning"] == {"enabled": True, "max_tokens": 6554}
    assert plan.effort == "6,554 token budget"
    assert plan_request(model, PROMPT, output_cap=96).payload["reasoning"] == {"enabled": True}


def test_respects_toggle_always_on_and_non_reasoning_capabilities():
    toggle = Model("sample/toggle", "Sample", reasoning=Reasoning("reasoning", toggle=True))
    locked = Model("sample/locked", "Sample", reasoning=Reasoning("reasoning", always_on=True))
    plain = Model("sample/plain", "Sample")
    assert plan_request(toggle, PROMPT).payload["reasoning"]["effort"] == "high"
    assert plan_request(toggle, PROMPT, "off").payload["reasoning"] == {"enabled": False}
    assert plan_request(locked, PROMPT, "off").payload["reasoning"]["enabled"] is True
    assert "reasoning" not in plan_request(plain, PROMPT).payload


def test_drops_complete_earliest_turns_and_preserves_the_latest_prompt():
    model = Model("sample/free", "Sample", context=600)
    history = [
        {"role": "user", "content": "A" * 2000},
        {"role": "assistant", "content": "B" * 1000},
        {"role": "user", "content": "Second prompt"},
        {"role": "assistant", "content": "Second answer"},
    ]
    plan = plan_request(model, history + PROMPT)
    assert plan.dropped_turns == 1
    assert plan.payload["messages"] == history[2:] + PROMPT
    assert plan.payload["max_tokens"] + plan.input_tokens < 600
    with pytest.raises(ContextError):
        plan_request(model, [{"role": "user", "content": "Long" * 1000}])


def test_preserves_team_instructions_when_clipping_old_turns():
    model = Model("sample/free", "Sample", context=600)
    messages = [
        {"role": "system", "content": "Synthesize the drafts."},
        {"role": "user", "content": "A" * 2000},
        {"role": "assistant", "content": "B" * 1000},
        *PROMPT,
    ]
    plan = plan_request(model, messages)
    assert plan.dropped_turns == 1
    assert plan.payload["messages"] == [messages[0], *PROMPT]
