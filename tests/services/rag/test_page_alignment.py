"""Page alignment tests with explicit local fixtures."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.chunk_types import ChunkIdentity
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.fulltext_index.storage import SCHEMA_VERSION
from deeptutor.services.rag.tm_blocks import (
    AdapterSource,
    AlignmentChunkKey,
    AlignmentTextNormalizer,
    MarkdownBlockAdapter,
    MarkdownPageAligner,
    PageAlignmentCache,
    PageAlignmentError,
    PageAlignmentManifest,
    PageAlignmentPair,
    PageTextBuilder,
    SearchViewBuilder,
)
from deeptutor.services.rag.tm_blocks.page_alignment import (
    MarkdownChunkRecord,
    PdfPageText,
)
from tests._support.pdf_fixtures import PDFBuilder


class TestPageAlignmentComponents:
    """Exercise identity and normalization without a real PDF."""

    @staticmethod
    def _select_alignment(
        pages: list[str],
        chunks: list[str],
    ) -> list[object | None]:
        normalizer = AlignmentTextNormalizer()
        pdf_pages = [
            PdfPageText(
                page_index=index,
                page_label=str(index),
                text=text,
            )
            for index, text in enumerate(pages)
        ]
        records = [
            MarkdownChunkRecord(
                page_index=0,
                content=content,
                chunk_key=f"key-{index}",
                tokens=tuple(normalizer.tokens(content)),
            )
            for index, content in enumerate(chunks)
        ]
        selected, _pages = MarkdownPageAligner(normalizer=normalizer).select_evidence(
            records, pdf_pages
        )
        return selected

    def test_latex_and_unicode_math_have_one_projection(self) -> None:
        normalizer = AlignmentTextNormalizer()
        assert normalizer.tokens(r"$\alpha \leq \beta \to \infty$") == [
            "alpha",
            "le",
            "beta",
            "to",
            "infinity",
        ]
        assert normalizer.tokens("α ≤ β → ∞") == [
            "alpha",
            "le",
            "beta",
            "to",
            "infinity",
        ]

    def test_chunk_key_uses_pre_alignment_section_page_slot(self, tmp_path: Path) -> None:
        markdown = "# Detail\n\nA bounded sequence converges.\n"
        path = tmp_path / "guide.md"
        path.write_text(markdown, encoding="utf-8")
        source = AdapterSource(
            path=path,
            kb_dir=tmp_path,
            document_key=path.name,
            source_digest="0" * 64,
            parsed=SimpleNamespace(markdown=markdown),
        )
        document = MarkdownBlockAdapter().convert(source)
        page = PageTextBuilder(path, document_key=path.name).build(document)[0]
        content = page.text
        key = AlignmentChunkKey.of(page.metadata, content)
        assert key.split("|")[:4] == ["guide.md", "section", "", "Detail"]
        assert key.split("|")[-1] == hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]

    def test_section_chunk_id_uses_pre_alignment_page_slot(self) -> None:
        candidate = {
            "document_key": "guide.md",
            "locator_kind": "section",
            "page_index": None,
            "section": "Detail",
            "source_digest": "a" * 64,
            "content": "A bounded sequence converges.",
        }
        aligned = {**candidate, "page_index": 9}
        assert ChunkIdentity.of(aligned) == ChunkIdentity.of(candidate)
        page_candidate = {
            **candidate,
            "locator_kind": "page",
            "page_index": 3,
            "section": None,
        }
        expected = hashlib.sha256(
            f"guide.md|page|3|None|{candidate['content']}".encode()
        ).hexdigest()[:32]
        assert ChunkIdentity.of(page_candidate)[0] == expected

    def test_alignment_cache_key_and_payload_versions(self, tmp_path: Path) -> None:
        cache = PageAlignmentCache(tmp_path)
        markdown_hash = "a" * 64
        pdf_hash = "b" * 64
        chunk_signature = MarkdownPageAligner.chunk_signature()
        assert chunk_signature == (f"{storage.CHUNK_SIZE}_{storage.CHUNK_OVERLAP}_v1")
        target = cache.store(
            markdown_hash,
            pdf_hash,
            "guide.md",
            {},
        )
        assert SearchViewBuilder.version in target.parts
        assert PageAlignmentCache.pdf_engine_version().startswith(
            "pdf-backend-pdfium-lines-v2-pypdfium2-"
        )
        assert PageAlignmentCache.pdf_engine_version() in target.parts
        assert (
            cache.load(
                markdown_hash,
                pdf_hash,
                document_key="guide.md",
            )
            == {}
        )
        base_payload = json.loads(target.read_text(encoding="utf-8"))
        for field, value in (
            ("schema_version", 0),
            ("markdown_adapter_version", "changed"),
            ("chunk_signature", "changed"),
            ("search_view_version", "changed"),
            ("pdf_engine_version", "changed"),
        ):
            payload = dict(base_payload)
            payload[field] = value
            target.write_text(json.dumps(payload), encoding="utf-8")
            assert (
                cache.load(
                    markdown_hash,
                    pdf_hash,
                    document_key="guide.md",
                )
                is None
            )

    def test_alignment_cache_non_object_payload_is_a_miss(
        self,
        tmp_path: Path,
    ) -> None:
        cache = PageAlignmentCache(tmp_path)
        target = cache.path("a" * 64, "b" * 64)
        target.parent.mkdir(parents=True)
        for body in ("null", "1", '"foo"'):
            target.write_text(body, encoding="utf-8")
            assert (
                cache.load(
                    "a" * 64,
                    "b" * 64,
                    document_key="guide.md",
                )
                is None
            )

    def test_alignment_manifest_rejects_invalid_schema_and_entries(self) -> None:
        with pytest.raises(PageAlignmentError):
            PageAlignmentManifest.from_mapping({"pairs": ["typo"]})
        with pytest.raises(PageAlignmentError):
            PageAlignmentManifest.from_mapping({"schema_version": 999, "pairs": []})

    def test_short_exact_duplicate_is_ambiguous(self) -> None:
        target = "the theorem is true for every compact subset here indeed"
        pages = [f"unrelated filler words number{index} qq{index} zz{index}" for index in range(20)]
        pages[0] = target
        pages[19] = target
        assert self._select_alignment(pages, [target]) == [None]

    def test_cross_page_chunk_uses_direct_match_midpoint(self) -> None:
        selected = self._select_alignment(
            ["alpha bravo charlie", "delta echo foxtrot golf hotel"],
            ["alpha bravo charlie delta echo foxtrot golf hotel"],
        )
        assert selected[0] is not None
        assert selected[0].page_index == 1

    def test_formula_duplicate_also_runs_ambiguity_policy(self) -> None:
        target = r"$$\alpha + \beta = \gamma$$"
        pages = [f"unrelated filler words number{index} qq{index} zz{index}" for index in range(20)]
        pages[0] = r"$\alpha + \beta = \gamma$"
        pages[19] = r"$\alpha + \beta = \gamma$"
        assert self._select_alignment(pages, [target]) == [None]

    def test_toc_and_body_duplicate_titles_use_neighbor_context(self) -> None:
        title = "chapter nine special functions"
        pages = [f"unrelated filler words number{index} qq{index} zz{index}" for index in range(21)]
        pages[0] = f"directory alpha unique {title}"
        pages[1] = "directory omega unique"
        pages[18] = "body preceding unique"
        pages[19] = f"body main text {title}"
        pages[20] = "body following unique"
        selected = self._select_alignment(
            pages,
            [
                "directory alpha unique",
                title,
                "directory omega unique",
                "body preceding unique",
                title,
                "body following unique",
            ],
        )
        assert selected[1] is not None
        assert selected[4] is not None
        assert selected[1].page_index == 0
        assert selected[4].page_index == 19

    def test_repeated_formula_uses_neighbor_context(self) -> None:
        formula = r"$$\alpha + \beta = \gamma$$"
        pages = [f"unrelated filler words number{index} qq{index} zz{index}" for index in range(19)]
        pages[2] = "context before formula"
        pages[3] = r"$\alpha + \beta = \gamma$"
        pages[4] = "context after formula"
        pages[17] = r"$\alpha + \beta = \gamma$"
        selected = self._select_alignment(
            pages,
            [
                "context before formula",
                formula,
                "context after formula",
            ],
        )
        assert selected[1] is not None
        assert selected[1].page_index == 3

    def test_contextless_duplicate_stays_ambiguous(self) -> None:
        target = "the theorem is true for every compact subset here indeed"
        pages = [f"unrelated filler words number{index} qq{index} zz{index}" for index in range(20)]
        pages[0] = target
        pages[19] = target
        assert self._select_alignment(pages, [target]) == [None]

    def test_context_window_with_two_nonadjacent_pages_stays_ambiguous(self) -> None:
        title = "chapter nine special functions"
        pages = [f"unrelated filler words number{index} qq{index} zz{index}" for index in range(19)]
        pages[3] = f"context before {title}"
        pages[17] = f"{title} context after"
        selected = self._select_alignment(
            pages,
            [
                "context before",
                title,
                "context after",
            ],
        )
        assert selected[1] is None


class TestPageAlignmentPipeline:
    """Verify schema, cache-facing fields, and retrieval passthrough."""

    @staticmethod
    def _build_fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
        markdown = (
            "# Alpha\n\nA bounded sequence has a convergent subsequence.\n\n"
            "# Beta\n\nThis sentence is absent from the PDF.\n\n"
            "# Gamma\n\nEvery continuous function on a compact set is bounded.\n"
        )
        md = tmp_path / "book.md"
        md.write_text(markdown, encoding="utf-8")
        pdf = tmp_path / "book.pdf"
        document = PDFBuilder()
        for body in (
            "A bounded sequence has a convergent subsequence.",
            "Every continuous function on a compact set is bounded.",
        ):
            page = document.add_page(width=595, height=842)
            page.text(
                (60, 40),
                "Running header",
                fontname="Helvetica",
                fontsize=9,
            )
            page.text(
                (60, 100),
                body,
                fontname="Helvetica",
                fontsize=11,
            )
            page.text(
                (290, 810),
                str(len(document) - 1),
                fontname="Helvetica",
                fontsize=9,
            )
        document.write(str(pdf))

        manifest = tmp_path / "pairs.json"
        manifest.write_text(
            json.dumps(
                {
                    "pairs": [
                        {
                            "markdown_sha256": hashlib.sha256(md.read_bytes()).hexdigest(),
                            "pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
                            "pdf_file_name": pdf.name,
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        return md, pdf, manifest

    def test_explicit_pair_adds_schema_6_locator_fields(self, tmp_path: Path) -> None:
        md, pdf, manifest = self._build_fixture(tmp_path)
        base = tmp_path / "knowledge_bases"
        raw = base / "books" / "raw"
        raw.mkdir(parents=True)
        target_md = raw / md.name
        target_md.write_bytes(md.read_bytes())
        (raw / pdf.name).write_bytes(pdf.read_bytes())
        pipeline = FulltextIndex(
            str(base),
            cache_root=tmp_path / "cache",
            alignment_manifest=manifest,
        )
        assert asyncio.run(pipeline.initialize("books", [str(target_md)]))
        database = base / "books" / "version-1" / "fulltext_index.sqlite3"
        with sqlite3.connect(database) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            rows = connection.execute(
                "SELECT page, page_index, page_label, locator_kind, "
                "page_source, alignment_score, alignment_method "
                "FROM chunks ORDER BY id"
            ).fetchall()
        assert version == SCHEMA_VERSION == 9
        assert any(row[4] == "aligned" for row in rows)
        assert any(row[4] is None for row in rows)
        for row in rows:
            assert row[3] == "section"
            if row[4] is None:
                assert row[0] is None and row[1] is None and row[2] is None
            else:
                assert row[0] == row[1] + 1
                assert row[5] is not None
                assert row[6] == "text_alignment"

        result = asyncio.run(pipeline.search("compact function", "books", top_k=3))
        aligned = [source for source in result["sources"] if source.get("page_source") == "aligned"]
        assert aligned
        assert aligned[0]["page"] == aligned[0]["page_index"] + 1
        for field in (
            "page_source",
            "alignment_score",
            "alignment_method",
        ):
            assert field in aligned[0]

        unaligned_result = asyncio.run(pipeline.search("absent", "books", top_k=3))
        unaligned_source = next(
            source for source in unaligned_result["sources"] if source["section"] == "Beta"
        )
        assert unaligned_source["page"] is None
        assert "page_source" not in unaligned_source
        assert "alignment_score" not in unaligned_source
        assert "alignment_method" not in unaligned_source

    def test_missing_explicit_pair_keeps_legacy_schema(self, tmp_path: Path) -> None:
        md, _pdf, _manifest = self._build_fixture(tmp_path)
        base = tmp_path / "knowledge_bases"
        raw = base / "books" / "raw"
        raw.mkdir(parents=True)
        target_md = raw / md.name
        target_md.write_bytes(md.read_bytes())
        pipeline = FulltextIndex(str(base), cache_root=tmp_path / "cache")
        assert asyncio.run(pipeline.initialize("books", [str(target_md)]))
        database = base / "books" / "version-1" / "fulltext_index.sqlite3"
        with sqlite3.connect(database) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            locator = connection.execute("SELECT page_source FROM chunks LIMIT 1").fetchone()[0]
        assert version == 9
        assert locator is None

    @pytest.mark.parametrize("own_pairs", [True, False])
    def test_library_pairs_align_like_injected_ones(self, tmp_path: Path, own_pairs: bool) -> None:
        """A library reads ``page_alignment_pairs.json`` beside ``raw``; without it nothing is aligned."""
        md, pdf, manifest = self._build_fixture(tmp_path)

        def locators(name: str, **options: Any) -> list[tuple[Any, ...]]:
            base = tmp_path / name
            raw = base / "books" / "raw"
            raw.mkdir(parents=True)
            (raw / md.name).write_bytes(md.read_bytes())
            (raw / pdf.name).write_bytes(pdf.read_bytes())
            if name == "own" and own_pairs:
                (base / "books" / "page_alignment_pairs.json").write_bytes(manifest.read_bytes())
            pipeline = FulltextIndex(str(base), cache_root=tmp_path / f"cache-{name}", **options)
            assert asyncio.run(pipeline.initialize("books", [str(raw / md.name)]))
            with sqlite3.connect(base / "books" / "version-1" / "fulltext_index.sqlite3") as connection:
                return connection.execute(
                    "SELECT page, page_index, page_label, page_source, alignment_score "
                    "FROM chunks ORDER BY id"
                ).fetchall()

        own = locators("own")
        if own_pairs:
            assert own == locators("injected", alignment_manifest=manifest)
            assert any(row[3] == "aligned" for row in own)
        else:
            assert own and all(row == (None,) * 5 for row in own)

    def test_explicit_source_dir_locates_pdf_outside_raw(self, tmp_path: Path) -> None:
        md, pdf, manifest = self._build_fixture(tmp_path)
        base = tmp_path / "knowledge_bases"
        raw = base / "books" / "raw"
        raw.mkdir(parents=True)
        target_md = raw / md.name
        target_md.write_bytes(md.read_bytes())
        pipeline = FulltextIndex(
            str(base),
            cache_root=tmp_path / "cache",
            alignment_manifest=manifest,
            alignment_source_dir=tmp_path,
        )
        assert asyncio.run(pipeline.initialize("books", [str(target_md)]))
        database = base / "books" / "version-1" / "fulltext_index.sqlite3"
        with sqlite3.connect(database) as connection:
            aligned = connection.execute(
                "SELECT count(*) FROM chunks WHERE page_source = 'aligned'"
            ).fetchone()[0]
        assert aligned
        assert pdf.is_file()

    def test_alignment_source_dir_from_environment(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        md, pdf, manifest = self._build_fixture(tmp_path)
        base = tmp_path / "knowledge_bases"
        raw = base / "books" / "raw"
        raw.mkdir(parents=True)
        target_md = raw / md.name
        target_md.write_bytes(md.read_bytes())
        monkeypatch.setenv("TM_ALIGNMENT_SOURCE_DIR", str(tmp_path))
        pipeline = FulltextIndex(
            str(base),
            cache_root=tmp_path / "cache",
            alignment_manifest=manifest,
        )
        assert asyncio.run(pipeline.initialize("books", [str(target_md)]))
        database = base / "books" / "version-1" / "fulltext_index.sqlite3"
        with sqlite3.connect(database) as connection:
            aligned = connection.execute(
                "SELECT count(*) FROM chunks WHERE page_source = 'aligned'"
            ).fetchone()[0]
        assert aligned
        assert pdf.is_file()

    def test_manifest_does_not_fall_back_to_markdown_parent(
        self,
        tmp_path: Path,
    ) -> None:
        md, pdf, manifest = self._build_fixture(tmp_path)
        base = tmp_path / "knowledge_bases"
        raw = base / "books" / "raw"
        raw.mkdir(parents=True)
        target_md = raw / md.name
        target_md.write_bytes(md.read_bytes())
        pipeline = FulltextIndex(
            str(base),
            cache_root=tmp_path / "cache",
            alignment_manifest=manifest,
        )
        with pytest.raises(PageAlignmentError, match="not found"):
            asyncio.run(pipeline.initialize("books", [str(target_md)]))
        assert pdf.is_file()

    def test_pdf_lookup_uses_only_raw_and_explicit_source_dirs(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        raw = tmp_path / "kb" / "raw"
        nested = raw / "books" / "x.PDF"
        nested.parent.mkdir(parents=True)
        nested.write_bytes(b"pdf fixture")
        (raw / "notes.txt").write_bytes(b"not a pdf")
        (raw / ".hidden.pdf").write_bytes(b"hidden file")
        hidden_dir = raw / ".hidden"
        hidden_dir.mkdir()
        (hidden_dir / "hidden.pdf").write_bytes(b"hidden directory")
        pdf = nested
        digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
        original_hash = PageAlignmentPair.file_sha256
        hashed: list[str] = []

        def tracked_hash(path: Path) -> str:
            hashed.append(Path(path).name)
            return original_hash(path)

        monkeypatch.setattr(
            PageAlignmentPair,
            "file_sha256",
            staticmethod(tracked_hash),
        )
        assert (
            PageAlignmentPair.locate(
                kb_raw_dir=raw,
                sha256=digest,
            )
            == nested
        )
        assert hashed == ["x.PDF"]
        assert (
            PageAlignmentPair.locate(
                kb_raw_dir=raw,
                sha256=digest,
                source_dir=tmp_path,
            )
            == nested
        )

    def test_schema_5_requires_reindex(self, tmp_path: Path) -> None:
        database = tmp_path / "fulltext_index.sqlite3"
        connection = sqlite3.connect(database)
        connection.executescript(
            """
            CREATE TABLE chunks (
                id INTEGER PRIMARY KEY,
                document_key TEXT NOT NULL,
                source_digest TEXT NOT NULL,
                file_name TEXT NOT NULL,
                page_index INTEGER,
                page INTEGER,
                page_label TEXT,
                section TEXT,
                locator_kind TEXT NOT NULL,
                content TEXT NOT NULL,
                search_view TEXT NOT NULL DEFAULT '',
                block_ids TEXT NOT NULL DEFAULT '[]'
            );
            PRAGMA user_version=5;
            """
        )
        connection.commit()
        connection.close()
        read_only = storage.connect_database(database, read_only=True)
        try:
            with pytest.raises(storage.FtsSchemaMismatch):
                storage.assert_current_schema(read_only)
        finally:
            read_only.close()
