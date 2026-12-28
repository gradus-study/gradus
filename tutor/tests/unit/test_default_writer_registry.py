"""Packaged writer selection must resolve to the deployed logical gateway model."""

from pathlib import Path
from types import SimpleNamespace

import pytest

import teaching_pipe

RUNTIME = Path(__file__).resolve().parents[2] / "plugin" / "runtime"


@pytest.mark.parametrize("discipline", [
    "", "math", "medicine", "cs", "engineering", "physics", "chemistry",
])
@pytest.mark.parametrize("tier", ["standard", "high", "fast"])
def test_packaged_writer_tiers_resolve_hydrogen_with_writer_generation(discipline, tier):
    pipe = teaching_pipe.Pipe(valves={
        "runtime_dir": str(RUNTIME),
        "model_registry_path": str(RUNTIME / "model_registry.json"),
    })
    writer_id = pipe._writer_id(SimpleNamespace(writer_tier=tier), "", discipline)
    assert writer_id == pipe._registry["default_writer"] == "gemini-4-hydrogen"
    model = pipe._resolve_model(writer_id)
    assert model["provider"] == "gomodel"
    assert model["model"] == "gemini-4-hydrogen"
    assert model["generation"] == "gen_med"
    gen_name = pipe._writer_gen(discipline)
    generation = pipe._reg.gen(gen_name)
    assert generation["effort"] == "minimal"
    assert generation["max_tokens"] == 20000
    assert not pipe._resolve_model("gemini-3.8-flash")
