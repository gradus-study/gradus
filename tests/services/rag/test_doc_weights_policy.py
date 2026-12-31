"""Document weights and parse policy: tag weights, contest purpose (synthetic data)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.services.rag.doc_weights import doc_multipliers
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import (
    FulltextIndex,
    FulltextIndexCacheMiss,
)
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from tests._support.library_seed import seed_library

pytestmark = pytest.mark.usefixtures("library_search")


def _config(base: Path, entry: dict) -> None:
    base.mkdir(parents=True, exist_ok=True)
    (base / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": {"kb": entry}}), encoding="utf-8"
    )


def _meta(kb_dir: Path, meta: dict) -> None:
    kb_dir.mkdir(parents=True, exist_ok=True)
    (kb_dir / "doc_meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def test_multiplier_is_product_of_tag_weights(tmp_path):
    _config(
        tmp_path, {"tag_weights": {"笔记": 0.5, "手册": 0.8, "bad": "x", "neg": -1, "flag": True}}
    )
    _meta(
        tmp_path / "kb",
        {
            "doc-a": {"tags": ["笔记", "手册"]},
            "doc-b": {"tags": ["unknown", "bad", "neg", "flag"]},
            "doc-c": {"tags": "not-a-list"},
            "doc-d": {"tags": []},
        },
    )
    assert doc_multipliers(tmp_path / "kb") == pytest.approx({"doc-a": 0.4})


def test_no_meta_or_no_weights_gives_empty(tmp_path):
    _config(tmp_path, {"tag_weights": {"笔记": 0.5}})
    assert doc_multipliers(tmp_path / "kb") == {}
    _meta(tmp_path / "kb", {"doc-a": {"tags": ["笔记"]}})
    _config(tmp_path, {})
    assert doc_multipliers(tmp_path / "kb") == {}
    (tmp_path / "kb_config.json").unlink()
    assert doc_multipliers(tmp_path / "kb") == {}


def test_docx_refused_under_cache_only(tmp_path):
    pipe, docx, parser = _docx_pipeline(tmp_path, "cache_only")
    with pytest.raises(FulltextIndexCacheMiss) as info:
        asyncio.run(pipe.initialize("kb", [str(docx)]))
    assert "lesson.docx" in str(info.value) and "cache_only" in str(info.value)
    assert parser.calls == []


@pytest.mark.parametrize("policy", [None, "live"])
def test_docx_still_parsed_live_by_default(tmp_path, policy):
    pipe, docx, parser = _docx_pipeline(tmp_path, policy)
    assert asyncio.run(pipe.initialize("kb", [str(docx)])) is True
    assert parser.calls == [docx]


def test_cache_only_reports_every_missing_document_with_its_reason(tmp_path):
    from tests._support.pdf_fixtures import PDFBuilder

    base = tmp_path / "kb_base"
    raw = base / "kb" / "raw"
    raw.mkdir(parents=True)
    _config(base, {"parse_policy": "cache_only"})
    seed_library(
        base / "kb",
        f"weights-{hashlib.sha256(str(tmp_path).encode()).hexdigest()[:12]}",
        {"doc0.pdf": "seed content", "doc1.pdf": "seed content", "lesson.docx": "seed content"},
    )
    paths = []
    for index in range(2):
        with PDFBuilder() as doc:
            doc.add_page().text((60, 100), f"SYNTH miss {index}", fontname="helv")
            path = raw / f"doc{index}.pdf"
            path.write_bytes(doc.to_bytes())
            paths.append(path)
    docx = raw / "lesson.docx"
    docx.write_bytes(b"x")
    pipe = LibrarySearchPipeline(
        kb_base_dir=str(base),
        fts_pipeline=FulltextIndex(kb_base_dir=str(base), parse_service=_Parser()),
    )
    with pytest.raises(FulltextIndexCacheMiss) as info:
        asyncio.run(pipe.initialize("kb", [str(p) for p in (*paths, docx)]))
    message = str(info.value)
    from deeptutor.services.parsing import cache

    for path in paths:
        assert path.name in message and cache.source_hash_from_path(path) in message
    assert "lesson.docx" in message and "3 document(s)" in message
    assert "No ovisocr parse cache" in message and "No mineru parse cache" in message


@pytest.mark.parametrize("policy", ["cache-only", "Live", 3])
def test_unknown_parse_policy_is_an_error_not_live(tmp_path, policy):
    pipe, docx, parser = _docx_pipeline(tmp_path, policy)
    with pytest.raises(ValueError, match="parse_policy"):
        asyncio.run(pipe.initialize("kb", [str(docx)]))
    assert parser.calls == []


def test_config_lookup_by_base_dir_and_name_for_linked_kbs(tmp_path):
    base = tmp_path / "kb_base"
    elsewhere = tmp_path / "external" / "other_dir_name"
    _config(base, {"tag_weights": {"笔记": 0.5}})
    _meta(elsewhere, {"doc-a": {"tags": ["笔记"]}})
    assert doc_multipliers(elsewhere) == {}
    assert doc_multipliers(elsewhere, kb_base_dir=base, kb_name="kb") == {"doc-a": 0.5}


class _Parser:
    def __init__(self) -> None:
        self.calls: list[Path] = []

    def active_engine(self) -> str:
        return ""

    def parse(self, path: Path) -> SimpleNamespace:
        self.calls.append(path)
        return SimpleNamespace(markdown="# H\n\nSYNTH docx body.", blocks=[])


def _docx_pipeline(tmp_path: Path, policy: str | None):
    base = tmp_path / "kb_base"
    raw = base / "kb" / "raw"
    raw.mkdir(parents=True)
    docx = raw / "lesson.docx"
    docx.write_bytes(b"not a real docx; parser is injected")
    _config(base, {} if policy is None else {"parse_policy": policy})
    parser = _Parser()
    label = f"weights-{hashlib.sha256(str(tmp_path).encode()).hexdigest()[:12]}"
    seed_library(base / "kb", label, {docx.name: "seed content"})
    pipe = LibrarySearchPipeline(
        kb_base_dir=str(base),
        fts_pipeline=FulltextIndex(kb_base_dir=str(base), parse_service=parser),
    )
    return pipe, docx, parser
