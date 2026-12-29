# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
from html import unescape
import json
from pathlib import Path
import re
import threading

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from deeptutor.services.rag import reflow_pages
from deeptutor.services.rag.reflow_pages import (
    page_quality,
    read_tm_blocks_page,
    render_reflow_page,
    sanitize_table_html,
)
from deeptutor.services.rag.tm_blocks import page_offsets
from deeptutor.services.rag.tm_blocks.models import (
    AdapterIdentity,
    BlockProvenance,
    SourceIdentity,
    TmBlock,
    TmBlocksDocument,
    TmPage,
    TmSpan,
)
from deeptutor.services.rag.tm_blocks.v2 import DocumentFinalizer, InlineSpanSplitter


def _page(*blocks: TmBlock, index: int = 0) -> TmPage:
    return TmPage(
        page_index=index,
        page_label=str(index + 1),
        blocks=list(blocks),
        visual_status="unknown",
    )


def test_server_html_escapes_text_and_allows_only_safe_table_structure() -> None:
    block = TmBlock(
        block_id="p0-b0",
        kind="text",
        text='<script>alert(1)</script><img src=x onerror="alert(2)">',
        origin="mineru",
    )
    table = TmBlock(
        block_id="p0-b1",
        kind="table",
        table_html=(
            '<table onclick="bad"><tr><td onerror="bad">ok<script>drop</script></td></tr></table>'
        ),
        origin="mineru",
    )

    rendered = render_reflow_page(
        _page(block, table),
        kb_name="kb",
        source_path="book.pdf",
        source_hash="a" * 64,
    )
    html = "".join(item["html"] for item in rendered["blocks"])
    assert "<script" not in html
    assert 'onerror="' not in html
    assert 'onclick="' not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<table><tr><td>ok</td></tr></table>" in html


def test_formula_spans_become_marked_elements() -> None:
    block = TmBlock(
        block_id="p0-b0",
        kind="text",
        text="面积为 $x$。",
        spans=[
            TmSpan(kind="text", text="面积为 "),
            TmSpan(kind="inline_math", text="x"),
            TmSpan(kind="text", text="。"),
        ],
        origin="mineru",
    )
    equation = TmBlock(
        block_id="p0-b1",
        kind="equation",
        text="E=mc^2",
        latex="E=mc^2",
        spans=[TmSpan(kind="display_math", text="E=mc^2")],
        origin="mineru",
    )
    html = "".join(
        item["html"]
        for item in render_reflow_page(
            _page(block, equation),
            kb_name="kb",
            source_path="book.pdf",
            source_hash="a" * 64,
        )["blocks"]
    )
    assert '面积为 <span class="tm-reader-math">x</span>。' in html
    assert '<span class="tm-reader-math tm-reader-math-display">E=mc^2</span>' in html
    assert "$" not in html


def test_image_blocks_use_the_existing_cropped_page_endpoint() -> None:
    image = TmBlock(
        block_id="p0-b0",
        kind="image",
        caption=["图 1"],
        bbox=(10, 20, 110, 220),
        origin="mineru",
    )
    result = render_reflow_page(
        _page(image),
        kb_name="kb name",
        source_path="unit/book.pdf",
        source_hash="a" * 64,
        page_size=(200, 400),
    )
    html = result["blocks"][0]["html"]
    assert "<img" in html
    assert "onerror" not in html
    assert "reflow-pages" not in html
    assert "/source-page?" in html
    assert "region=0.050000%2C0.050000%2C0.550000%2C0.550000" in html


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        (_page(), "missing"),
        (_page(TmBlock(block_id="p0-b0", kind="text", text="清晰文字", origin="mineru")), "ok"),
        (
            _page(
                TmBlock(
                    block_id="p0-b0",
                    kind="text",
                    text="低置信度",
                    provenance=BlockProvenance(
                        engine="mineru",
                        method="mineru",
                        confidence="low",
                    ),
                    origin="mineru",
                )
            ),
            "low",
        ),
        (
            _page(TmBlock(block_id="p0-b0", kind="text", text="坏�字符", origin="mineru")),
            "low",
        ),
        (
            _page(
                TmBlock(
                    block_id="p0-b0",
                    kind="text",
                    text="数字置信度",
                    source_extra={"confidence": 0.74},
                    origin="mineru",
                )
            ),
            "low",
        ),
    ],
)
def test_page_quality_variants(page: TmPage, expected: str) -> None:
    assert page_quality(page) == expected


def test_table_sanitizer_drops_attributes_and_script_contents() -> None:
    assert (
        sanitize_table_html(
            '<table><tr><th colspan="2" scope="col" style="x">A</th></tr>'
            '<tr><td rowspan="no">B</td></tr><script>secret</script></table>'
        )
        == '<table><tr><th colspan="2" scope="col">A</th></tr><tr><td>B</td></tr></table>'
    )


def test_page_reader_decodes_only_the_requested_page(tmp_path: Path, monkeypatch) -> None:
    source_hash = "b" * 64
    artifact = tmp_path / "blocks.json"
    payload = {
        "schema": "tm_blocks",
        "version": 2,
        "adapter": {"name": "mineru", "version": "2"},
        "source": {
            "source_hash": source_hash,
            "parser_signature": "sig",
            "engine": "mineru",
            "file_name": "book.pdf",
        },
        "locator_kind": "page",
        "pages": [
            _page(
                TmBlock(block_id="p0-b0", kind="text", text="第一", origin="mineru")
            ).model_dump(),
            _page(
                TmBlock(block_id="p1-b0", kind="text", text="第二", origin="mineru"), index=1
            ).model_dump(),
        ],
        "unlocated": [],
        "derivations": {"search_view": {"name": "search_view", "version": "1"}},
    }
    artifact.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(
        "deeptutor.services.rag.tm_blocks.models.TmBlocksDocument.from_json",
        lambda _value: (_ for _ in ()).throw(AssertionError("whole document was loaded")),
    )

    found = read_tm_blocks_page(artifact, 1)
    assert found is not None
    page, source = found
    assert page.page_index == 1
    assert page.blocks[0].text == "第二"
    assert source["source_hash"] == source_hash


def test_reflow_route_hides_internal_paths_and_preserves_access_guard(
    tmp_path: Path, monkeypatch
) -> None:
    from deeptutor.api.routers import knowledge

    app = FastAPI()
    app.include_router(knowledge.router, prefix="/api")
    from deeptutor.knowledge.document_registry import ensure_document_ids

    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "book.pdf").write_bytes(b"synthetic")
    book_id = ensure_document_ids(tmp_path / "metadata.json", ["book.pdf"])["book.pdf"]

    def deny(_name: str):
        raise HTTPException(status_code=403, detail="Access denied")

    monkeypatch.setattr(knowledge, "_resolve_kb_raw_dir", deny)
    with pytest.raises(HTTPException) as denied:
        asyncio.run(knowledge.kb_reflow_pages("kb", document_id=book_id, first=1, count=1))
    assert denied.value.status_code == 403

    monkeypatch.setattr(knowledge, "_resolve_kb_raw_dir", lambda _name: raw)
    with pytest.raises(HTTPException) as invalid_id:
        asyncio.run(knowledge.kb_reflow_pages("kb", document_id="missing-id", first=1, count=1))
    assert invalid_id.value.status_code == 404

    from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder

    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_paths",
        classmethod(
            lambda _cls, _resource, immutable=False: (_ for _ in ()).throw(
                OSError("cannot read /srv/secret/book.pdf")
            )
        ),
    )
    with pytest.raises(HTTPException) as failed:
        asyncio.run(knowledge.kb_reflow_pages("kb", document_id=book_id, first=1, count=1))
    assert failed.value.status_code == 422
    assert "/srv/secret" not in str(failed.value.detail)


def test_reflow_route_reads_several_pages_and_leaves_out_an_unreadable_one(
    tmp_path: Path, monkeypatch
) -> None:
    from deeptutor.api.routers import knowledge
    from deeptutor.knowledge.document_registry import ensure_document_ids
    from deeptutor.services.rag import reflow_pages
    from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder

    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "book.pdf").write_bytes(b"synthetic")
    book_id = ensure_document_ids(tmp_path / "metadata.json", ["book.pdf"])["book.pdf"]
    checks = []
    monkeypatch.setattr(
        knowledge, "_resolve_kb_raw_dir", lambda name: (checks.append(name), raw)[1]
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_paths",
        classmethod(lambda _cls, _resource, immutable=False: (tmp_path, tmp_path, tmp_path)),
    )

    def read(*, page, **_kwargs):
        if page == 5:
            raise OSError("cannot read /srv/secret/book.pdf")
        if page == 6:
            raise FileNotFoundError
        return {"page": page, "quality": "ok", "blocks": [{"id": "b", "html": f"<p>{page}</p>"}]}

    monkeypatch.setattr(reflow_pages, "read_reflow_page", read)
    app = FastAPI()
    app.include_router(knowledge.router, prefix="/api")
    with TestClient(app) as client:
        url = "/api/knowledge-bases/kb/reflow-pages"
        reply = client.get(url, params={"document_id": book_id, "first": 4, "count": 3})
        assert [(p["page"], p["quality"]) for p in reply.json()["pages"]] == [
            (4, "ok"),
            (6, "missing"),
        ]
        assert checks == ["kb"]
        only_bad = client.get(url, params={"document_id": book_id, "first": 5})
        assert only_bad.status_code == 422
        assert "/srv/secret" not in only_bad.text
        too_many = client.get(url, params={"document_id": book_id, "first": 1, "count": 9})
        assert too_many.status_code == 422


def _artifact(path: Path, text: str, digest: str, signature: str = "sig") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema": "tm_blocks",
                "version": 2,
                "source": {
                    "source_hash": digest,
                    "parser_signature": signature,
                    "engine": "mineru",
                },
                "pages": [
                    _page(
                        TmBlock(block_id="p0-b0", kind="text", text=text, origin="mineru")
                    ).model_dump()
                ],
            }
        ),
        encoding="utf-8",
    )


def test_lru_is_scoped_to_library_and_invalidates_changed_artifacts(
    tmp_path, monkeypatch, library_search
):
    from hashlib import sha256

    from deeptutor.services.rag.reflow_pages import ReflowPageReader
    from deeptutor.services.rag.tm_blocks.ocr_adapters import OcrAdapterRegistry
    from deeptutor.utils import pdf_backend
    from tests._support.library_seed import seed_library

    raw = tmp_path / "book.pdf"
    raw.write_bytes(b"synthetic-source")
    digest = sha256(raw.read_bytes()).hexdigest()
    artifact = tmp_path / "blocks.json"
    _artifact(artifact, "first", digest)
    monkeypatch.setattr(OcrAdapterRegistry, "find_cached", lambda *args: artifact)
    monkeypatch.setattr(pdf_backend, "page_info", lambda *args: (1, (200, 400)))
    reader = ReflowPageReader(max_entries=1)
    libraries = {}
    for library in ("one", "two"):
        directory = tmp_path / library
        ids = seed_library(
            directory, library_search.fresh_label(), {"book.pdf": "synthetic-source"}
        )
        libraries[library] = ids["book.pdf"]

    def read(library):
        directory = tmp_path / library
        storage = directory / "parse_artifacts"
        storage.mkdir(exist_ok=True)
        (storage / "parse_signatures.json").write_text(
            json.dumps(
                {
                    "documents": {
                        libraries[library]: {
                            "source_digest": digest,
                            "engine": "mineru",
                            "parser_signature": "sig",
                        }
                    }
                }
            )
        )
        return reader.read(
            kb_name="same-name",
            source_path="book.pdf",
            page=1,
            storage_dir=storage,
            cache_root=tmp_path,
            source_file_path=directory / "raw" / "book.pdf",
        )

    first = read("one")
    first["blocks"][0]["html"] = "mutation"
    assert "first" in read("one")["blocks"][0]["html"]
    # Both libraries deliberately use the same name, source hash and page.
    assert "first" in read("two")["blocks"][0]["html"]
    assert len(reader._pages) == 1
    assert next(iter(reader._pages))[0] == str((tmp_path / "two" / "parse_artifacts").resolve())
    _artifact(artifact, "updated content", digest)
    assert "updated content" in read("two")["blocks"][0]["html"]
    _artifact(artifact, "wrong parse", digest, signature="other")
    assert read("two")["quality"] == "missing"
    (tmp_path / "one" / "raw" / "book.pdf").write_bytes(b"replaced-source")
    assert read("one")["quality"] == "missing"


def test_reader_never_decodes_other_pages(tmp_path, monkeypatch):
    artifact = tmp_path / "blocks.json"
    _book(
        artifact,
        [
            TmBlock(block_id="", kind="text", text="never-decode-this", origin="mineru"),
            TmBlock(block_id="", kind="text", text="target", origin="mineru"),
        ],
    )
    decoded: list[str] = []
    raw_decode = json.JSONDecoder.raw_decode

    def recording(self, value, *args, **kwargs):
        decoded.append(value)
        return raw_decode(self, value, *args, **kwargs)

    monkeypatch.setattr(json.JSONDecoder, "raw_decode", recording)
    assert read_tm_blocks_page(artifact, 1)[0].blocks[0].text == "target"
    assert decoded
    assert not any("never-decode-this" in value for value in decoded)


def _book(path: Path, blocks: list[TmBlock], digest: str = "a" * 64) -> None:
    """Store a one-block-per-page book through the real cache writer's model."""
    document = TmBlocksDocument(
        adapter=AdapterIdentity(name="mineru", version="2"),
        source=SourceIdentity(
            source_hash=digest, parser_signature="sig", engine="mineru", file_name="book.pdf"
        ),
        locator_kind="page",
        page_count=len(blocks),
        pages=[_page(block, index=index) for index, block in enumerate(blocks)],
    )
    document.assign_block_ids()
    DocumentFinalizer().finalize(document)
    path.write_text(document.to_json(), encoding="utf-8")


class _CountingOpen:
    """Stand in for ``open`` and count the bytes handed to the reader."""

    def __init__(self) -> None:
        self.bytes_read = 0

    def __call__(self, *args, **kwargs):
        handle = open(*args, **kwargs)
        counter = self

        class Counted:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                handle.close()

            def read(self, size=-1):
                data = handle.read(size)
                counter.bytes_read += len(data)
                return data

            seek = staticmethod(handle.seek)
            fileno = staticmethod(handle.fileno)

        return Counted()


@pytest.fixture
def counted(monkeypatch):
    counter = _CountingOpen()
    monkeypatch.setattr(page_offsets, "open", counter, raising=False)
    monkeypatch.setattr(reflow_pages, "_PAGE_FILE", page_offsets.TmBlocksPageFile())
    return counter


def test_a_large_file_is_scanned_once(tmp_path, counted):
    artifact = tmp_path / "blocks.json"
    _book(
        artifact,
        [
            TmBlock(
                block_id="", kind="text", text=f"第{page}页" + "合成正文" * 5000, origin="mineru"
            )
            for page in range(120)
        ],
    )
    size = artifact.stat().st_size
    assert size > 3 * page_offsets.SCAN_CHUNK_BYTES

    assert read_tm_blocks_page(artifact, 119)[0].blocks[0].text.startswith("第119页")
    assert counted.bytes_read >= size

    # Every later page costs its own bytes only, wherever it is in the file.
    for page in (118, 0, 60, 119):
        counted.bytes_read = 0
        assert read_tm_blocks_page(artifact, page)[0].blocks[0].text.startswith(f"第{page}页")
        assert counted.bytes_read < size / 50

    # A rewritten file is a different book and is scanned again.
    _book(artifact, [TmBlock(block_id="", kind="text", text="新版", origin="mineru")])
    assert read_tm_blocks_page(artifact, 0)[0].blocks[0].text == "新版"
    assert read_tm_blocks_page(artifact, 119) is None


@pytest.mark.parametrize("chunk", [64, 257, 1000])
def test_page_starts_split_between_chunks_are_found_once(tmp_path, monkeypatch, chunk):
    monkeypatch.setattr(page_offsets, "SCAN_CHUNK_BYTES", chunk)
    artifact = tmp_path / "blocks.json"
    _book(
        artifact,
        [
            TmBlock(
                block_id="",
                kind="text",
                # Page-like text is escaped inside a JSON string.
                text='{"page_index":7,"page_label":"8"' + "x" * page,
                origin="mineru",
            )
            for page in range(40)
        ],
    )
    with artifact.open("rb") as handle:
        offsets = page_offsets.PageOffsetScanner().scan(handle, artifact.stat().st_size)
    assert list(offsets.page_indexes) == list(range(40))
    pages = page_offsets.TmBlocksPageFile()
    assert all(pages.read(artifact, page)[0]["page_index"] == page for page in range(40))


def test_concurrent_first_reads_share_one_scan(tmp_path, monkeypatch):
    artifact = tmp_path / "blocks.json"
    _book(
        artifact,
        [TmBlock(block_id="", kind="text", text=str(page), origin="mineru") for page in range(8)],
    )
    scans = 0
    everyone_waits = threading.Event()
    scan = page_offsets.PageOffsetScanner.scan

    def slow_scan(self, handle, size):
        nonlocal scans
        scans += 1
        assert everyone_waits.wait(10)
        return scan(self, handle, size)

    monkeypatch.setattr(page_offsets.PageOffsetScanner, "scan", slow_scan)
    waiting = threading.Semaphore(0)
    result = Future.result

    def counted_result(self, timeout=None):
        if threading.current_thread().name.startswith("reader"):
            waiting.release()
        return result(self, timeout)

    monkeypatch.setattr(Future, "result", counted_result)
    pages = page_offsets.TmBlocksPageFile()
    with ThreadPoolExecutor(8, thread_name_prefix="reader") as pool:
        reads = [pool.submit(pages.read, artifact, page) for page in range(8)]
        for _ in range(7):
            assert waiting.acquire(timeout=10)
        everyone_waits.set()
        assert [read.result()[0]["page_index"] for read in reads] == list(range(8))
    assert scans == 1


def test_offset_cache_is_bounded_and_forgets_failed_scans(tmp_path, monkeypatch):
    cache = page_offsets.PageOffsetCache(max_entries=2)
    pages = page_offsets.TmBlocksPageFile(cache)
    for name in ("a", "b", "c"):
        _book(tmp_path / name, [TmBlock(block_id="", kind="text", text=name, origin="mineru")])
        assert pages.read(tmp_path / name, 0) is not None
    assert len(cache) == 2

    target = tmp_path / "d"
    _book(target, [TmBlock(block_id="", kind="text", text="d", origin="mineru")])
    scan = page_offsets.PageOffsetScanner.scan
    monkeypatch.setattr(
        page_offsets.PageOffsetScanner,
        "scan",
        lambda *_args: (_ for _ in ()).throw(OSError("disk hiccup")),
    )
    with pytest.raises(OSError):
        pages.read(target, 0)
    monkeypatch.setattr(page_offsets.PageOffsetScanner, "scan", scan)
    assert pages.read(target, 0) is not None


@pytest.mark.parametrize(
    "content", ["", "not json", '{"pages": []}', '{"x":[{"page_index":0,"page_label":"1"}]}']
)
def test_unusable_documents_have_no_pages(tmp_path, content):
    artifact = tmp_path / "blocks.json"
    artifact.write_text(content, encoding="utf-8")
    assert read_tm_blocks_page(artifact, 0) is None


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("1×10<sup>8</sup>", "1×10<sup>8</sup>"),
        ('H<sub class="x">2</sub>O', "H<sub>2</sub>O"),
        ("12<br>34", "12<br>34"),
        ('12<br onclick="bad"/>34', "12<br>34"),
        ("12</br>34", "12<br>34"),
        ("<p>12</p><p>34</p>", "12<br>34"),
        ("<div>12</div>", "12"),
        ("<strong>a</strong><b>b</b><i>c</i><em>d</em>",) * 2,
        ("<ul><li>1</li></ul><ol><li>2</li></ol>",) * 2,
        ("<sup>1", "<sup>1</sup>"),
        ('<a href="javascript:x">12</a>', "12"),
    ],
)
def test_table_cells_keep_the_markup_that_carries_values(cell, expected):
    assert (
        sanitize_table_html(f"<table><tr><td>{cell}</td></tr></table>")
        == f"<table><tr><td>{expected}</td></tr></table>"
    )


def _finalized_html(kind: str, text: str) -> str:
    block = TmBlock(block_id="p0-b0", kind=kind, text=text, origin="mineru")
    block.spans = InlineSpanSplitter().split(text, kind=kind)
    return _render(block)["blocks"][0]["html"]


def _render(*blocks: TmBlock, page_size=(200, 400)) -> dict:
    return render_reflow_page(
        _page(*blocks),
        kb_name="kb",
        source_path="book.pdf",
        source_hash="a" * 64,
        page_size=page_size,
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("costs $5 each", "<p>costs $5 each</p>"),
        ("from $5 and $10 up", "<p>from $5 and $10 up</p>"),
        (r"costs \$5 or \$6", "<p>costs $5 or $6</p>"),
        ("so $a<b$ holds", '<p>so <span class="tm-reader-math">a&lt;b</span> holds</p>'),
        ("about $ 5 $ m", '<p>about <span class="tm-reader-math">5</span> m</p>'),
        (
            "so $$x$$ holds",
            '<p>so <span class="tm-reader-math tm-reader-math-display">x</span> holds</p>',
        ),
    ],
)
def test_only_formulas_are_marked_as_math(text, expected):
    assert _finalized_html("text", text) == expected


@pytest.mark.parametrize(
    ("text", "formulas"),
    [
        ("profit of $25 million, and does not exceed$ n_{1} $, where", ["n_{1}"]),
        ("pay $5 for $x$ units", ["x"]),
        ("costs $5-$10", []),
        ("价格$5到$10之间", []),
        ("($5/$10)", []),
        ("$5 and $10 and $15, then $y$ and $$z$$", ["y", "z"]),
        (r"$2 \text{ cm}$", [r"2 \text{ cm}"]),
        (r"$3 \sin x$", [r"3 \sin x"]),
        (r"$5 \mod 7$", [r"5 \mod 7"]),
        (r"$3 \text{ if } x_{total} > 0$ and $y$", [r"3 \text{ if } x_{total} > 0", "y"]),
        ("$2abc + x_rms$", ["2abc + x_rms"]),
        ("$10 kHz$", ["10 kHz"]),
        ("$2^{n-1}$-$3$", ["2^{n-1}", "3"]),
    ],
)
def test_a_price_does_not_shift_the_formulas_after_it(text, formulas):
    html = _finalized_html("text", text)
    marked = re.findall(r'<span class="tm-reader-math[^"]*">(.*?)</span>', html)
    assert [unescape(value) for value in marked] == formulas
    if not formulas:
        assert html == f"<p>{text}</p>"


def test_formulas_pair_like_the_parser_when_there_are_no_prices():
    text = r"a $x$ b \$ c $y\$z$ d $$w$$ e $\alpha$$\beta$ f $ open"
    spans = InlineSpanSplitter().split(text, kind="text")
    expected = [span.text for span in spans if span.kind == "inline_math"]
    html = _finalized_html("text", text)
    assert re.findall(r'<span class="tm-reader-math">(.*?)</span>', html) == expected


def test_list_items_mark_their_formulas():
    assert _finalized_html("list", "a $x$\nb $5") == (
        '<ul><li>a <span class="tm-reader-math">x</span></li><li>b $5</li></ul>'
    )


def test_dollar_recognition_is_limited_to_tables_and_captions():
    blocks = [
        TmBlock(block_id="p0-b0", kind="text", text="plain $x$", origin="mineru"),
        TmBlock(
            block_id="p0-b1",
            kind="table",
            table_html='<table class="tm-reader-math"><tr><td>$y$</td></tr></table>',
            caption=["表 $z$"],
            origin="mineru",
        ),
    ]
    text, table = (block["html"] for block in _render(*blocks)["blocks"])
    assert text == "<p>plain $x$</p>"
    assert '<figcaption class="tm-reader-dollar-math">表 $z$</figcaption>' in table
    assert '<div class="tm-reader-dollar-math"><table><tr><td>$y$</td>' in table
    assert 'class="tm-reader-math"' not in table


def test_code_fences_in_text_keep_their_indentation():
    text = "Run:\n```python\nif a < b:\n    cost = '$x$'\n\n    go()\n```\nThen $y$."
    assert _finalized_html("text", text) == (
        "<p>Run:</p>"
        "<pre><code>if a &lt; b:\n    cost = &#x27;$x$&#x27;\n\n    go()</code></pre>"
        '<p>Then <span class="tm-reader-math">y</span>.</p>'
    )
    assert _finalized_html("text", "```\n  open") == "<pre><code>  open</code></pre>"
    assert _finalized_html("code", "```c\n  x;\n```") == "<pre><code>  x;</code></pre>"


def test_a_table_holding_pictures_is_shown_as_its_crop_or_marks_the_page_low():
    table = TmBlock(
        block_id="p0-b0",
        kind="table",
        table_html='<table><tr><td>A</td><td><img src="x.png"></td></tr></table>',
        caption=["表 1"],
        bbox=(10, 20, 110, 220),
        origin="mineru",
    )
    cropped = _render(table)
    assert cropped["quality"] == "ok"
    assert "<table" not in cropped["blocks"][0]["html"]
    assert "region=0.050000%2C0.050000%2C0.550000%2C0.550000" in cropped["blocks"][0]["html"]
    assert "表 1" in cropped["blocks"][0]["html"]

    assert _render(table, page_size=None)["quality"] == "low"
    assert _render(table.model_copy(update={"bbox": None}))["quality"] == "low"


def test_failed_reads_raise_instead_of_reporting_a_missing_page(tmp_path, monkeypatch):
    artifact = tmp_path / "blocks.json"
    _book(artifact, [TmBlock(block_id="", kind="text", text="a", origin="mineru")])

    def broken(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(page_offsets, "open", broken, raising=False)
    with pytest.raises(OSError):
        read_tm_blocks_page(artifact, 0)


def _picture(order: int, box, *caption: str, kind: str = "chart") -> TmBlock:
    return TmBlock(
        block_id=f"p0-b{order}", kind=kind, bbox=box, caption=list(caption), origin="ovisocr"
    )


def _prose(order: int, box, text: str = "正文") -> TmBlock:
    return TmBlock(block_id=f"p0-b{order}", kind="text", bbox=box, text=text, origin="ovisocr")


def _placed(*blocks: TmBlock) -> list[dict[str, str]]:
    return render_reflow_page(
        _page(*blocks),
        kb_name="kb",
        source_path="book.pdf",
        source_hash="a" * 64,
        page_size=(500, 700),
    )["blocks"]


def test_panels_of_one_figure_keep_their_printed_arrangement() -> None:
    rendered = _placed(
        _prose(0, (100, 50, 460, 90)),
        _picture(1, (120, 100, 250, 220)),
        _picture(2, (280, 101, 410, 220)),
        _picture(3, (121, 226, 250, 346)),
        _picture(4, (280, 226, 410, 346), "图 7.10 甲"),
        _prose(5, (100, 380, 460, 420)),
    )
    assert [item["id"] for item in rendered] == ["p0-b0", "p0-b1", "p0-b5"]
    html = rendered[1]["html"]
    assert re.findall(r'grid-area:([\d/]+)"', html) == [
        "1/1/2/2",
        "1/3/2/4",
        "2/1/3/2",
        "2/3/3/4",
    ]
    assert "grid-template-columns:minmax(0,129.5fr) minmax(0,30.0fr) minmax(0,130.0fr)" in html
    # One caption, below the whole group, and an anchor for every block.
    assert html.count("<figcaption") == 1
    assert html.endswith(
        "</div>" + '<figcaption class="tm-reader-dollar-math">图 7.10 甲</figcaption></figure>'
    )
    assert re.findall(r'data-reader-block-id="([^"]+)"', html) == ["p0-b2", "p0-b3", "p0-b4"]
    # 290 of the 360 points the text fills, and room reserved before loading.
    assert "--tm-reader-figure-share:80.6%;--tm-reader-figure-width:387px" in html
    assert 'width="173" height="160" loading="lazy"' in html


def test_a_single_picture_keeps_its_share_of_the_text_column() -> None:
    html = _placed(_prose(0, (100, 50, 460, 90)), _picture(1, (200, 100, 308, 190), "图 1"))[1][
        "html"
    ]
    assert "--tm-reader-figure-share:30.0%;--tm-reader-figure-width:144px" in html
    assert "grid" not in html


def test_a_page_without_text_does_not_stretch_a_narrow_picture() -> None:
    html = _placed(_picture(0, (200, 100, 290, 190)))[0]["html"]
    assert "--tm-reader-figure-share:30.0%" in html


@pytest.mark.parametrize(
    ("pictures", "areas", "captions"),
    [
        pytest.param(
            [((100, 50, 200, 150),), ((210, 50, 310, 150),), ((320, 50, 420, 150), "图 1")],
            [["1/1/2/2", "1/3/2/4", "1/5/2/6"]],
            [["图 1"]],
            id="three-in-a-row",
        ),
        pytest.param(
            [((100, 50, 420, 150),), ((100, 155, 420, 255), "图 1")],
            [["1/1/2/2", "2/1/3/2"]],
            [["图 1"]],
            id="stacked",
        ),
        pytest.param(
            [
                ((100, 50, 200, 250),),
                ((210, 50, 420, 145),),
                ((210, 155, 420, 250), "图 1"),
            ],
            [["1/1/3/2", "1/3/2/4", "2/3/3/4"]],
            [["图 1"]],
            id="tall-picture-beside-two",
        ),
        pytest.param(
            [((100, 50, 420, 150),), ((180, 158, 340, 255), "图 1")],
            [["1/1/2/4", "2/2/3/3"]],
            [["图 1"]],
            id="narrow-picture-centred-below",
        ),
        pytest.param(
            [((100, 50, 240, 150), "(a) 甲"), ((260, 50, 420, 150), "(b)", "图 1")],
            [["1/1/2/2", "1/3/2/4"]],
            [["(a) 甲", "(b)", "图 1"]],
            id="panel-labels-stay-with-their-panels",
        ),
        pytest.param(
            [((100, 50, 240, 150), "图 1"), ((260, 50, 420, 150), "图 2")],
            [["1/1/2/2", "1/3/2/4"]],
            [["图 1", "图 2"]],
            id="two-figures-sharing-a-row",
        ),
        pytest.param(
            [
                ((100, 50, 200, 150),),
                ((220, 50, 320, 150), "图 1"),
                ((100, 180, 200, 280),),
                ((220, 180, 320, 280), "图 2"),
            ],
            [["1/1/2/2", "1/3/2/4"]] * 2,
            [["图 1"], ["图 2"]],
            id="a-caption-between-two-figures",
        ),
        pytest.param(
            [
                ((440, 50, 470, 80),),
                ((100, 90, 240, 190),),
                ((260, 90, 400, 190), "图 1"),
            ],
            [[], ["1/1/2/2", "1/3/2/4"]],
            [[], ["图 1"]],
            id="a-margin-icon-is-not-a-panel",
        ),
        pytest.param(
            [((100, 50, 420, 300), "图 1"), ((100, 330, 420, 580), "图 2")],
            [[], []],
            [["图 1"], ["图 2"]],
            id="separate-figures-stacked",
        ),
        pytest.param(
            [((100, 50, 300, 250),), ((150, 100, 350, 300), "图 1")],
            [[], []],
            [[], ["图 1"]],
            id="overlapping-boxes-are-not-a-grid",
        ),
    ],
)
def test_figure_arrangements(pictures, areas, captions) -> None:
    rendered = _placed(
        *(_picture(order, box, *caption) for order, (box, *caption) in enumerate(pictures))
    )
    assert [re.findall(r'grid-area:([\d/]+)"', item["html"]) for item in rendered] == areas
    assert [
        re.findall(r"<figcaption[^>]*>([^<]*)</figcaption>", item["html"]) for item in rendered
    ] == captions


def test_text_between_pictures_separates_them() -> None:
    rendered = _placed(
        _picture(0, (100, 50, 200, 150)),
        _prose(1, (100, 160, 460, 200)),
        _picture(2, (100, 210, 200, 310)),
    )
    assert [item["id"] for item in rendered] == ["p0-b0", "p0-b1", "p0-b2"]


def test_page_numbers_between_pictures_do_not_separate_them() -> None:
    number = TmBlock(
        block_id="p0-b1", kind="furniture", bbox=(240, 20, 260, 30), text="7", origin="ovisocr"
    )
    rendered = _placed(
        _picture(0, (100, 50, 200, 150)), number, _picture(2, (220, 50, 320, 150), "图 1")
    )
    assert [item["id"] for item in rendered] == ["p0-b0"]
