# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.fulltext_index.storage import (
    NeedsReindexError,
    search_database,
)
from deeptutor.services.rag.tm_blocks.search_view import HtmlTextExtractor
from tests._support.timing import HANG_GUARD_S


def _loader(path: Path, _kb_dir: Path) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(
            text=r"Formula $\mathcal{L}(V)$ preserves structure.",
            metadata={
                "file_name": path.name,
                "document_key": path.name,
                "source_digest": "a" * 64,
                "section": "Vector spaces",
                "locator_kind": "section",
            },
        )
    ]


def _build(tmp_path: Path) -> tuple[FulltextIndex, Path, Path]:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    source = raw / "notes.md"
    source.write_text("source", encoding="utf-8")
    pipeline = FulltextIndex(str(base), document_loader=_loader)
    assert asyncio.run(pipeline.initialize("books", [str(source)]))
    return pipeline, source, base / "books" / "version-1"


def test_schema_five_searches_derived_view_and_returns_original_content(
    tmp_path: Path,
) -> None:
    pipeline, _source, storage_dir = _build(tmp_path)
    db_path = storage_dir / "fulltext_index.sqlite3"

    result = asyncio.run(pipeline.search("L V", "books"))

    assert result["sources"]
    row = search_database(db_path, "L V", top_k=5)[0]
    assert row["content"] == (
        r"Formula $\mathcal{L}(V)$ preserves structure."
    )
    with sqlite3.connect(db_path) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(chunks)")
        }
        search_view = connection.execute(
            "SELECT search_view FROM chunks"
        ).fetchone()[0]
    assert version == 9
    assert "search_view" in columns
    assert search_view == "Formula L V preserves structure."
    meta = json.loads((storage_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["derivations"] == {
        "search_view": {"name": "search_view", "version": "1"}
    }


def test_schema_four_search_and_add_require_reindex_without_mutation(
    tmp_path: Path,
) -> None:
    pipeline, source, storage_dir = _build(tmp_path)
    db_path = storage_dir / "fulltext_index.sqlite3"
    with sqlite3.connect(db_path) as connection:
        connection.execute("PRAGMA user_version=4")
    before = db_path.read_bytes()

    result = asyncio.run(pipeline.search("Formula", "books"))
    assert result["needs_reindex"] is True
    assert result["error_type"] == "needs_reindex"
    assert result["sources"] == []
    with pytest.raises(NeedsReindexError):
        asyncio.run(pipeline.add_documents("books", [str(source)]))
    assert db_path.read_bytes() == before


# ---- The incomplete-tag pattern must not backtrack catastrophically.
# Every expectation below equals the output of the pre-fix (backtracking) pattern on the
# same input, checked on short versions of the long inputs.

_ROOT = str(Path(__file__).resolve().parents[3])  # this checkout, not an installed copy
# The limit counts the processor time of ``extract`` alone: the start of the interpreter and
# the time other processes hold the core say nothing about the pattern.
_EXTRACT_SCRIPT = (
    "import resource, sys, time;"
    f"sys.path.insert(0, {_ROOT!r});"
    "from deeptutor.services.rag.tm_blocks.search_view import HtmlTextExtractor;"
    "text = sys.stdin.read();"
    "end = int(time.process_time()) + 1 + int(sys.argv[1]);"
    "resource.setrlimit(resource.RLIMIT_CPU, (end, end));"
    "sys.stdout.write(repr(HtmlTextExtractor().extract(text)))"
)


def _extract_in_subprocess(text: str, cpu_seconds: int = 5) -> str:
    """Run ``extract`` in a child so a catastrophic pattern fails the test instead of hanging it."""
    done = subprocess.run(
        [sys.executable, "-I", "-c", _EXTRACT_SCRIPT, str(cpu_seconds)],
        input=text,
        capture_output=True,
        text=True,
        timeout=20 * HANG_GUARD_S,
    )
    if done.returncode in (-signal.SIGKILL, -signal.SIGXCPU):  # pragma: no cover - a regression
        pytest.fail(f"extract() used over {cpu_seconds}s of processor time (backtracking)")
    assert done.returncode == 0, done.stderr
    return eval(done.stdout)  # noqa: S307 - our own repr() of a str


_RUN = "colspan x " * 600  # 6000 characters of attribute-like text


@pytest.mark.parametrize(
    ("tail", "expected"),
    [
        ("<", f"before <td {_RUN}< after"),
        ('"', "before "),
        ("'", "before "),
        ('" x < y', f'before <td {_RUN}" x < y after'),
        ("' x < y", f"before <td {_RUN}' x < y after"),
        (">", f"before <td {_RUN}> after"),
        ("", "before "),
    ],
)
def test_incomplete_tag_long_attribute_run_is_fast_and_exact(tail, expected):
    text = f"before <td {_RUN}{tail} after"
    assert _extract_in_subprocess(text) == expected


def test_incomplete_tag_many_repeated_heads_is_linear():
    text = "a <td x " * 5000 + "b"
    assert _extract_in_subprocess(text, cpu_seconds=10) == "a <td x " * 4999 + "a "


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a <td", "a "),  # unterminated tag at the end is dropped
        ("a <td class=x", "a "),
        ('a <td class="x', "a "),  # unterminated double quote at the end
        ("a <td class='x", "a "),
        ('a <td class="x" title=\'y\'', "a "),  # complete quoted values then the end
        ("a <td class=x < b", "a <td class=x < b"),  # a later "<" blocks the match
        ("a <td title='x < y", "a <td title='x < y"),  # "<" inside an open quote
        ("a <td>b", "a  b"),  # a complete tag is handled by the complete pattern
        ("a <tdx", "a <tdx"),  # not a tag-name boundary
        ("a <b", "a <b"),  # "b" is only a complete-tag name
        ("a <TD x", "a "),  # upper-case head
        ("a </td x", "a "),  # closing-tag head
        ("a <td x\ny\nz", "a "),  # newline inside the run
        ("a <colgroup x", "a "),  # head alternatives: colgroup before col
        ("a <thead x", "a "),  # thead before th
        ("a <td x\n<td y\n", "a <td x\n"),  # only the last head can reach the end
        ("a <td x < b <td y", "a <td x < b "),
        ("a <td x \"y\" 'z' w", "a "),  # complete quotes of both kinds
    ],
)
def test_incomplete_tag_semantics(text, expected):
    assert HtmlTextExtractor().extract(text) == expected
