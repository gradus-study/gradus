"""Copyright and offline boundaries for the question bank.

- No question-bank database or JSONL export is tracked by git (book-derived data is never committed).
- Every fixture stem and source name in this gate set is synthetic and says so (SYNTH).
- The qbank package imports no network or model client, and a full write-then-select round trip works with sockets
  blocked (the autouse ``offline`` fixture in conftest.py).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import ast
import subprocess
from fnmatch import fnmatch
from pathlib import Path

from tests.acceptance.question_bank.harness import (
    SRC_A,
    add_source,
    bank_items,
    bank_source_names,
    item,
    seeded_store,
    select,
    solution,
)

REPO = Path(__file__).resolve().parents[3]
QBANK_PACKAGE = REPO / "deeptutor" / "learning" / "qbank"
FORBIDDEN_IMPORT_PREFIXES = (
    "httpx",
    "requests",
    "urllib",
    "http.client",
    "socket",
    "aiohttp",
    "openai",
    "anthropic",
    "litellm",
    "deeptutor.services.llm",
    "deeptutor.llm",
)


def test_no_question_bank_data_is_tracked_by_git() -> None:
    listed = subprocess.run(
        ["git", "-C", str(REPO), "ls-files"], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    offenders = [path for path in listed if fnmatch(Path(path).name, "qb*.sqlite3") or fnmatch(Path(path).name, "*.qb.jsonl")]
    assert offenders == []


def test_fixture_stems_and_source_names_are_marked_synthetic() -> None:
    for row in bank_items():
        assert "SYNTH" in row["stem"], row["number_label"]
    for name in bank_source_names():
        assert "SYNTH" in name, name

    here = Path(__file__).resolve().parent
    for path in here.rglob("*"):
        if path.is_file() and path.suffix != ".py" and "__pycache__" not in path.parts:
            assert "SYNTH" in path.stem, path.name


def test_qbank_package_imports_no_network_or_model_client() -> None:
    modules = sorted(QBANK_PACKAGE.rglob("*.py"))
    assert modules, f"no question-bank modules found under {QBANK_PACKAGE}"

    offenders: list[str] = []
    for module in modules:
        for node in ast.walk(ast.parse(module.read_text(encoding="utf-8"), filename=str(module))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if any(name == prefix or name.startswith(prefix + ".") for prefix in FORBIDDEN_IMPORT_PREFIXES):
                    offenders.append(f"{module.name}: {name}")
    assert offenders == []


def test_write_then_select_round_trip_runs_with_sockets_blocked(tmp_path) -> None:
    store = seeded_store(tmp_path)
    add_source(store, SRC_A + "-extra", kind="textbook", kb_name=None, document_key="doc-x", enabled=True)
    store.upsert_batch(SRC_A + "-extra", [item("7.7", document_key="doc-x", qtype="short")], [solution("7.7")])

    result = select(store, document_keys=("doc-x",))
    assert [view.number_label for view in result.items] == ["7.7"]
    assert result.reason == "ok"
