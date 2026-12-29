# Modified by the Gradus project, 2026.
"""Model-intrinsic request overrides on the generic custom endpoint."""

import pytest

from deeptutor.services.llm.provider_core.openai_compat_provider import OpenAICompatProvider
from deeptutor.services.provider_registry import find_by_name, model_overrides_for


@pytest.mark.parametrize("model", ["gpt-5", "gpt-5-mini", "o3-mini", "o4-mini"])
def test_reasoning_model_family_omits_explicit_temperature(model: str) -> None:
    provider = OpenAICompatProvider(
        api_key="test-key",
        api_base="http://127.0.0.1:1/v1",
        default_model=model,
        spec=find_by_name("custom"),
        provider_name="custom",
    )

    request = provider._build_kwargs(
        messages=[{"role": "user", "content": "hello"}],
        tools=None,
        model=model,
        max_tokens=128,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    )
    assert "temperature" not in request
    assert model_overrides_for(model, find_by_name("custom")) == {"temperature": None}


def test_other_custom_models_keep_the_requested_temperature() -> None:
    assert model_overrides_for("some-model", find_by_name("custom")) == {}
    assert model_overrides_for("", find_by_name("custom")) == {}
