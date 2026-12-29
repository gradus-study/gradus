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
            "a.md": {"tags": ["笔记", "手册"]},
            "b.md": {"tags": ["unknown", "bad", "neg", "flag"]},
            "c.md": {"tags": "not-a-list"},
            "d.md": {"tags": []},
        },
    )
    assert doc_multipliers(tmp_path / "kb") == pytest.approx({"a.md": 0.4})


def test_no_meta_or_no_weights_gives_empty(tmp_path):
    _config(tmp_path, {"tag_weights": {"笔记": 0.5}})
    assert doc_multipliers(tmp_path / "kb") == {}
    _meta(tmp_path / "kb", {"a.md": {"tags": ["笔记"]}})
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


def test_weights_apply_before_the_top_k_cut(tmp_path):
    base = tmp_path / "kb_base"
    raw = base / "kb" / "raw"
    raw.mkdir(parents=True)
    body = "SYNTH ranking probe about convergence of gradient descent.\n"
    (raw / "plain.md").write_text(body, encoding="utf-8")
    (raw / "noted.md").write_text(body, encoding="utf-8")
    pipe = FulltextIndex(kb_base_dir=str(base), cache_root=tmp_path / "cache")
    assert asyncio.run(pipe.initialize("kb", [str(raw / "noted.md"), str(raw / "plain.md")]))
    kb_dir = base / "kb"
    db = storage.database_path(pipe._fulltext_index_version(kb_dir))
    plain = storage.search_database(db, "gradient descent convergence", top_k=1)
    assert plain
    weights = {plain[0]["document_key"]: 0.1}
    cut = storage.search_database(db, "gradient descent convergence", top_k=1, doc_weights=weights)
    assert cut[0]["document_key"] != plain[0]["document_key"]
    both = storage.search_database(db, "gradient descent convergence", top_k=2, doc_weights=weights)
    assert [r["document_key"] for r in both][-1] == plain[0]["document_key"]


def test_config_lookup_by_base_dir_and_name_for_linked_kbs(tmp_path):
    base = tmp_path / "kb_base"
    elsewhere = tmp_path / "external" / "other_dir_name"
    _config(base, {"tag_weights": {"笔记": 0.5}})
    _meta(elsewhere, {"a.md": {"tags": ["笔记"]}})
    assert doc_multipliers(elsewhere) == {}
    assert doc_multipliers(elsewhere, kb_base_dir=base, kb_name="kb") == {"a.md": 0.5}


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


def test_weighted_rows_carry_raw_score_and_weight(tmp_path):
    base = tmp_path / "kb_base"
    raw = base / "kb" / "raw"
    raw.mkdir(parents=True)
    (raw / "a.md").write_text("SYNTH raw score probe about oscillators.\n", encoding="utf-8")
    (raw / "b.md").write_text("SYNTH raw score probe about oscillators.\n", encoding="utf-8")
    _config(base, {"tag_weights": {"笔记": 0.5}})
    pipe = FulltextIndex(kb_base_dir=str(base), cache_root=tmp_path / "cache")
    assert asyncio.run(pipe.initialize("kb", [str(raw / "a.md"), str(raw / "b.md")]))
    plain = asyncio.run(pipe.search("oscillators", "kb", top_k=2))
    assert all("doc_weight" not in s and "bm25_raw" not in s for s in plain["sources"])
    _meta(base / "kb", {"a.md": {"tags": ["笔记"]}})
    result = asyncio.run(pipe.search("oscillators", "kb", top_k=2))
    by_name = {s["file_name"]: s for s in result["sources"]}
    assert by_name["a.md"]["doc_weight"] == 0.5 and by_name["b.md"]["doc_weight"] == 1.0
    assert by_name["b.md"]["bm25_raw"] == by_name["b.md"]["score"]
    assert by_name["a.md"]["bm25_raw"] == pytest.approx(by_name["b.md"]["score"])
