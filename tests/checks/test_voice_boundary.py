"""Exercise the configured voice boundary with forbidden import samples."""

from pathlib import Path
import tomllib

import grimp
from importlinter import configuration
import pytest

from scripts.checks.import_boundaries import ContextForbiddenContract

pytestmark = pytest.mark.no_account

_CONFIG = tomllib.loads(
    (Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8")
)
_RULE = next(
    rule
    for rule in _CONFIG["tool"]["importlinter"]["contracts"]
    if rule["id"] == "academic-contexts-to-voice"
)


@pytest.mark.parametrize("source", _RULE["source_modules"])
@pytest.mark.parametrize("target", ["deeptutor.services.voice", "deeptutor.services.voice.config"])
def test_configured_contexts_cannot_import_voice(source, target):
    configuration.configure()
    graph = grimp.ImportGraph()
    for module in [*_RULE["source_modules"], *_RULE["forbidden_modules"], target]:
        parts = module.split(".")
        for length in range(1, len(parts) + 1):
            graph.add_module(".".join(parts[:length]))
    graph.add_import(
        importer=source, imported=target, line_number=1, line_contents=f"import {target}"
    )
    contract = ContextForbiddenContract(
        _RULE["name"],
        {"root_packages": ["deeptutor"]},
        {**_RULE, "allow_indirect_imports": "true"},
    )
    assert not contract.check(graph, verbose=False).kept
