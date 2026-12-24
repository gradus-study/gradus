"""Exercise the rule that tools reach the web only through the web service."""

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
    if rule["id"] == "tools-to-web-service"
)


def _kept(target: str) -> bool:
    configuration.configure()
    graph = grimp.ImportGraph()
    source = "deeptutor.tools.sample"
    for module in [source, target, *_RULE["forbidden_modules"], *_RULE["public_modules"]]:
        parts = module.split(".")
        for length in range(1, len(parts) + 1):
            graph.add_module(".".join(parts[:length]))
    graph.add_import(
        importer=source, imported=target, line_number=1, line_contents=f"import {target}"
    )
    contract = ContextForbiddenContract(
        _RULE["name"],
        {"root_packages": ["deeptutor"]},
        {**_RULE, "ignore_imports": [], "allow_indirect_imports": "true"},
    )
    return contract.check(graph, verbose=False).kept


@pytest.mark.parametrize(
    "target",
    [
        "deeptutor.services.search",
        "deeptutor.services.search.page_reader",
        "deeptutor.services.search.providers",
        "deeptutor.services.search.providers.brave",
        "deeptutor.services.search.sources.arxiv",
        "deeptutor.services.research.primitives",
    ],
)
def test_tools_cannot_import_a_provider_or_source_client(target):
    assert not _kept(target)


@pytest.mark.parametrize("target", _RULE["public_modules"])
def test_tools_may_import_the_service(target):
    assert _kept(target)
