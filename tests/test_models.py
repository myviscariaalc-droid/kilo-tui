from kilo_tui.models import select_models


def test_free_filter_allows_promotions_and_stealth_but_excludes_small_or_paid_routes():
    catalog = select_models(
        [
            {
                "id": "kilo-auto/free",
                "isFree": True,
                "autoRouting": {
                    "models": ["major/large:free", "major/extra:free", "paid/contradiction"]
                },
            },
            {"id": "openrouter/free", "isFree": True},
            {
                "id": "major/large:free",
                "supported_parameters": ["reasoning"],
                "context_length": 250_000,
            },
            {
                "id": "labs/quality",
                "pricing": {"prompt": "0.0", "completion": 0},
                "context_length": 20_000,
            },
            {
                "id": "stealth/new-model",
                "isFree": True,
                "supported_parameters": ["reasoning_effort"],
            },
            {"id": "liquid/lfm-3-1.7b:free"},
            {"id": "hidden/with-size:free", "name": "Small 2B"},
            {"id": "major/30b-a3b:free"},
            {"id": "sample/toolcall:free"},
            {"id": "sample/music:free", "architecture": {"output_modalities": ["audio"]}},
            {"id": "sample/vision:free", "architecture": {"input_modalities": ["image"]}},
            {"id": "sample/empty:free", "top_provider": {"max_completion_tokens": 0}},
            {
                "id": "paid/contradiction",
                "isFree": False,
                "pricing": {"prompt": 0, "completion": 0},
            },
            {"id": "paid/flag", "isFree": True, "pricing": {"request": "0.25"}},
            {"id": "paid/price:free", "pricing": {"prompt": "0", "completion": "0.001"}},
            {"id": "paid/other", "pricing": {"prompt": 0}},
            {"id": "paid/malformed:free", "pricing": {"prompt": "NaN"}},
            None,
        ]
    )
    ids = [model.id for model in catalog.models]
    assert ids == ["major/large:free", "stealth/new-model", "labs/quality", "major/30b-a3b:free"]
    assert [model.id for model in catalog.aliases] == ["major/extra:free"]
    assert "paid/contradiction" in catalog.listed_ids


def test_metadata_sets_context_completion_parameter_and_effort_options():
    (model,) = select_models(
        [
            {
                "id": "example/new:free",
                "top_provider": {"max_completion_tokens": 32768, "context_length": 100000},
                "supported_parameters": ["max_completion_tokens", "reasoning_effort"],
                "opencode": {
                    "reasoning_options": [{"type": "effort", "values": ["none", "xhigh", "low"]}]
                },
            },
        ]
    ).models
    assert model.context == 100_000
    assert model.max_output == 32768
    assert model.output_parameter == "max_completion_tokens"
    assert model.reasoning.efforts == ("low", "xhigh")
    assert model.reasoning.toggle
