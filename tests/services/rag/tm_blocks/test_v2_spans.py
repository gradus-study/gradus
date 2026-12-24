# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.services.rag.tm_blocks import (
    AdapterSource,
    InlineSpanSplitter,
    MinerUBlockAdapter,
    MinerUMiddleIndex,
    PageTextBuilder,
    SpanBoxMatcher,
    TmBlock,
    TmSpan,
)
from tests._support.pdf_fixtures import PDFBuilder


def test_inline_span_splitter_preserves_source_and_delimiter_rules() -> None:
    splitter = InlineSpanSplitter()
    text = r"价格 \$5 与 $x$，再加 $y+1$"
    spans = splitter.split(text, kind="text")

    assert [span.kind for span in spans] == [
        "text",
        "inline_math",
        "text",
        "inline_math",
    ]
    assert r"\$5" in spans[0].text
    assert spans[1].text == "x"
    assert spans[3].text == "y+1"
    assert splitter.join(spans) == text

    unclosed = splitter.split("价格 $5 元", kind="text")
    assert [span.kind for span in unclosed] == ["text"]
    assert splitter.join(unclosed) == "价格 $5 元"
    assert splitter.split("", kind="text") == []


def test_equation_span_uses_stripped_latex_without_changing_source() -> None:
    spans = InlineSpanSplitter().split("$$  x^2 + 1  $$", kind="equation")

    assert spans == [TmSpan(kind="display_math", text="x^2 + 1")]


def _middle_artifact(tmp_path: Path) -> Path:
    artifact = tmp_path / "artifact"
    artifact.mkdir()
    payload = {
        "_backend": "pipeline",
        "_version_name": "2.1",
        "pdf_info": [
            {
                "page_idx": 0,
                "page_size": [200, 100],
                "para_blocks": [
                    {
                        "bbox": [20, 10, 180, 50],
                        "lines": [
                            {
                                "spans": [
                                    {
                                        "type": "text",
                                        "content": "Hello",
                                        "bbox": [20, 10, 60, 20],
                                    },
                                    {
                                        "type": "inline_equation",
                                        "content": "x + y",
                                        "bbox": [60, 10, 100, 20],
                                    },
                                    {
                                        "type": "interline_equation",
                                        "content": "z",
                                        "bbox": [20, 25, 80, 40],
                                    },
                                ]
                            }
                        ],
                    }
                ],
            }
        ],
    }
    (artifact / "doc_middle.json").write_text(json.dumps(payload), encoding="utf-8")
    return artifact


def test_middle_index_matches_block_and_scales_span_boxes(tmp_path: Path) -> None:
    index = MinerUMiddleIndex.from_artifact_dir(_middle_artifact(tmp_path))

    boxes = index.span_boxes(
        0,
        (100, 100, 900, 500),
        (400, 200),
    )

    assert index.backend == "pipeline"
    assert index.engine_version == "2.1"
    assert boxes is not None
    assert boxes[0][:2] == ("text", "Hello")
    assert boxes[1][:2] == ("inline_equation", "x+y")
    assert boxes[0][2] == pytest.approx((40, 20, 120, 40))
    assert boxes[2][2] == pytest.approx((40, 50, 160, 80))
    assert index.span_boxes(0, (500, 500, 600, 600), (400, 200)) is None


def test_middle_index_uses_one_unit_unambiguous_bbox_tolerance() -> None:
    def index(*bboxes: list[float]) -> MinerUMiddleIndex:
        return MinerUMiddleIndex(
            [
                {
                    "page_idx": 0,
                    "page_size": [1000, 1000],
                    "para_blocks": [
                        {
                            "bbox": bbox,
                            "lines": [
                                {
                                    "spans": [
                                        {
                                            "type": "text",
                                            "content": "text",
                                            "bbox": [0, 0, 10, 10],
                                        }
                                    ]
                                }
                            ],
                        }
                        for bbox in bboxes
                    ],
                }
            ]
        )

    wanted = (100.0, 100.0, 900.0, 500.0)
    page_size = (1000.0, 1000.0)

    assert index([101.0, 99.0, 901.0, 499.0]).span_boxes(
        0, wanted, page_size
    )
    assert (
        index([101.5, 99.0, 901.0, 499.0]).span_boxes(0, wanted, page_size)
        is None
    )
    assert (
        index(
            [100.0, 100.0, 900.0, 500.0],
            [101.0, 101.0, 901.0, 499.0],
        ).span_boxes(0, wanted, page_size)
        is None
    )
    assert index([100.0, 100.0, 900.0, 500.0]).span_boxes(
        0, wanted, page_size
    )


def test_span_matcher_never_guesses_ambiguous_text_boxes() -> None:
    spans = InlineSpanSplitter().split("same $x$", kind="text")
    boxes = [
        ("text", "same", (0, 0, 10, 10)),
        ("text", "same", (10, 0, 20, 10)),
        ("inline_equation", "x", (20, 0, 30, 10)),
    ]

    filled = SpanBoxMatcher().fill(spans, boxes)

    assert filled[0].bbox is None
    assert filled[1].bbox == (20, 0, 30, 10)


def test_span_matcher_consumes_repeated_math_in_source_order() -> None:
    spans = InlineSpanSplitter().split("$x$ and $x$", kind="text")
    boxes = [
        ("inline_equation", "x", (0, 0, 10, 10)),
        ("inline_equation", "x", (10, 0, 20, 10)),
    ]

    filled = SpanBoxMatcher().fill(spans, boxes)

    assert [span.bbox for span in filled if span.kind == "inline_math"] == [
        (0, 0, 10, 10),
        (10, 0, 20, 10),
    ]


def _pdf(path: Path, text: str = "Hello x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with PDFBuilder() as pdf:
        page = pdf.add_page(width=400, height=200)
        page.text((40, 40), text)
        pdf.write(path)


def _source(path: Path, *, artifact_dir: Path) -> AdapterSource:
    return AdapterSource(
        path=path,
        kb_dir=path.parent.parent,
        document_key=path.name,
        source_digest="a" * 64,
        parsed=SimpleNamespace(
            markdown="",
            blocks=[
                {
                    "type": "text",
                    "text": "Hello $x + y$",
                    "bbox": [100, 100, 900, 500],
                    "page_idx": 0,
                }
            ],
            asset_dir=None,
            artifact_dir=artifact_dir,
            engine="mineru",
            parser_signature="mineru-test",
        ),
    )


def test_mineru_adapter_uses_only_middle_span_boxes(tmp_path: Path) -> None:
    path = tmp_path / "raw" / "spans.pdf"
    _pdf(path)
    document = MinerUBlockAdapter().convert(
        _source(path, artifact_dir=_middle_artifact(tmp_path))
    )
    block = document.pages[0].blocks[0]

    assert document.version == 2
    assert block.spans[0].bbox == pytest.approx((40, 20, 120, 40))
    assert block.spans[1].bbox == pytest.approx((120, 20, 200, 40))
    assert block.provenance is not None
    assert block.provenance.backend == "pipeline"
    assert PageTextBuilder(path, document_key=path.name).build(document)[0].text == (
        "Hello $x + y$"
    )


def test_old_artifact_without_middle_leaves_all_span_boxes_null(tmp_path: Path) -> None:
    path = tmp_path / "raw" / "no-middle.pdf"
    _pdf(path)
    empty = tmp_path / "empty-artifact"
    empty.mkdir()
    document = MinerUBlockAdapter().convert(_source(path, artifact_dir=empty))

    assert all(span.bbox is None for span in document.pages[0].blocks[0].spans)
    assert document.pages[0].blocks[0].provenance is not None
    assert document.pages[0].blocks[0].provenance.engine_version is None
    assert document.pages[0].blocks[0].provenance.backend is None


def test_mineru_adapter_end_to_end_v2_relations_and_note_kinds(
    tmp_path: Path,
) -> None:
    path = tmp_path / "raw" / "continuation.pdf"
    path.parent.mkdir(parents=True)
    with PDFBuilder() as pdf:
        pdf.add_page(width=200, height=100)
        pdf.add_page(width=200, height=100)
        pdf.write(path)
    source = AdapterSource(
        path=path,
        kb_dir=path.parent.parent,
        document_key=path.name,
        source_digest="a" * 64,
        parsed=SimpleNamespace(
            markdown="",
            blocks=[
                {"type": "aside_text", "text": "Margin.", "page_idx": 0},
                {"type": "text", "text": "The map is", "page_idx": 0},
                {"type": "text", "text": "linear near zero.", "page_idx": 1},
                {"type": "page_footnote", "text": "Note.", "page_idx": 1},
            ],
            asset_dir=None,
            artifact_dir=None,
            engine="mineru",
            parser_signature="mineru-test",
        ),
    )

    document = MinerUBlockAdapter().convert(source)

    assert document.pages[0].blocks[0].kind == "aside_text"
    assert document.pages[1].blocks[1].kind == "page_footnote"
    assert document.pages[1].blocks[0].relations.continues_from == (
        document.pages[0].blocks[1].block_id
    )
    assert PageTextBuilder(path, document_key=path.name).build(document)[1].text == (
        "linear near zero.\n\nNote."
    )
