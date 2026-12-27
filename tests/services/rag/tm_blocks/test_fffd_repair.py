# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.services.rag.tm_blocks import (
    AdapterSource,
    FffdRepairStep,
    MinerUBlockAdapter,
    OcrRerunIndex,
    OcrRerunStrategy,
)
from tests._support.pdf_fixtures import PDFBuilder


def _pdf(
    path: Path,
    texts: list[str],
    *,
    page_size: tuple[float, float] = (200, 100),
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with PDFBuilder() as pdf:
        for text in texts:
            page = pdf.add_page(width=page_size[0], height=page_size[1])
            if text:
                page.text((10, 30), text)
        pdf.write(path)


def _source(
    path: Path,
    blocks: list[dict[str, object]],
) -> AdapterSource:
    return AdapterSource(
        path=path,
        kb_dir=path.parent.parent,
        document_key=path.name,
        source_digest="a" * 64,
        parsed=SimpleNamespace(
            markdown="",
            blocks=blocks,
            asset_dir=None,
            engine="mineru",
            parser_signature="fffd-repair-test",
        ),
    )


def _index_document(path: Path, blocks: list[dict[str, object]]):
    return MinerUBlockAdapter().convert(_source(path, blocks))


def test_disabled_step_leaves_document_and_adapter_version_unchanged(
    tmp_path: Path,
) -> None:
    path = tmp_path / "raw" / "disabled.pdf"
    _pdf(path, ["broken"])
    blocks = [
        {
            "type": "text",
            "text": "broken\ufffd",
            "bbox": [100, 100, 900, 900],
            "page_idx": 0,
        }
    ]
    rerun_path = tmp_path / "raw" / "rerun-disabled.pdf"
    _pdf(rerun_path, ["clean"])
    index = OcrRerunIndex(
        _index_document(
            rerun_path,
            [
                {
                    "type": "text",
                    "text": "clean",
                    "bbox": [100, 100, 900, 900],
                    "page_idx": 0,
                }
            ],
        ),
        {0: 0},
    )
    baseline = MinerUBlockAdapter().convert(_source(path, blocks))
    zero_step_document = baseline.model_copy(deep=True)
    zero_report = FffdRepairStep().apply(zero_step_document)
    assert zero_step_document.model_dump() == baseline.model_dump()
    assert (
        zero_report.candidates,
        zero_report.repaired,
        zero_report.unrepaired,
        zero_report.fffd_before,
        zero_report.fffd_after,
    ) == (0, 0, 0, 0, 0)

    for mode in ("absent", "default_step", "disabled", "no_strategy"):
        if mode == "absent":
            adapter = MinerUBlockAdapter()
        elif mode == "default_step":
            adapter = MinerUBlockAdapter(repair_step=FffdRepairStep())
        elif mode == "disabled":
            adapter = MinerUBlockAdapter(
                repair_step=FffdRepairStep(
                    OcrRerunStrategy(index),
                    enabled=False,
                )
            )
        else:
            adapter = MinerUBlockAdapter(
                repair_step=FffdRepairStep(enabled=True)
            )

        document = adapter.convert(_source(path, blocks))

        assert document.model_dump() == baseline.model_dump()
        assert adapter.version == "2"
        assert document.adapter.version == "2"
        block = document.pages[0].blocks[0]
        assert block.provenance is not None
        assert block.provenance.confidence == "low"
        assert block.provenance.flags == ["fffd:1"]


def test_clean_and_furniture_blocks_are_not_repair_candidates(tmp_path: Path) -> None:
    path = tmp_path / "raw" / "non-candidates.pdf"
    _pdf(path, ["page"])
    document = _index_document(
        path,
        [
            {"type": "text", "text": "already clean", "bbox": [100, 100, 900, 400], "page_idx": 0},
            {"type": "text", "text": "header\ufffd", "bbox": [100, 500, 900, 900], "page_idx": 0},
        ],
    )
    document.pages[0].blocks[1].kind = "furniture"

    class _UnexpectedStrategy:
        method = "test"

        def replacement(self, *_args):
            raise AssertionError("non-candidates must not call the repair strategy")

    report = FffdRepairStep(_UnexpectedStrategy(), enabled=True).apply(document)

    assert (report.candidates, report.repaired, report.unrepaired) == (0, 0, 0)
    assert report.fffd_before == report.fffd_after == 1
    assert [block.text for block in document.pages[0].blocks] == ["already clean", "header\ufffd"]


def test_enabled_matching_repair_updates_text_spans_equation_and_provenance(
    tmp_path: Path,
) -> None:
    path = tmp_path / "raw" / "matching.pdf"
    _pdf(path, ["original", "rerun"])
    original_blocks = [
        {
            "type": "text",
            "text": "The val\ufffd\ufffd is $x$",
            "bbox": [100, 100, 900, 400],
            "page_idx": 0,
            "image_caption": ["Keep caption"],
            "image_footnote": ["Keep note"],
            "table_body": "<table>keep</table>",
        },
        {
            "type": "equation",
            "text": "$$\ufffd^2$$",
            "bbox": [100, 500, 500, 900],
            "page_idx": 0,
        },
    ]
    rerun_blocks = [
        {
            "type": "text",
            "text": "The value is $x$",
            "bbox": [100, 100, 900, 400],
            "page_idx": 0,
        },
        {
            "type": "text",
            "text": "$$\nx^2\n$$",
            "bbox": [100, 500, 500, 900],
            "page_idx": 0,
        },
    ]
    rerun_index = OcrRerunIndex(_index_document(path, rerun_blocks), {0: 0})
    step = FffdRepairStep(OcrRerunStrategy(rerun_index), enabled=True)
    document = MinerUBlockAdapter().convert(_source(path, original_blocks))

    report = step.apply(document)

    text_block, equation = document.pages[0].blocks
    assert text_block.text == "The value is $x$"
    assert text_block.caption == ["Keep caption"]
    assert text_block.footnote == ["Keep note"]
    assert text_block.table_html == "<table>keep</table>"
    assert text_block.bbox == (20.0, 10.0, 180.0, 40.0)
    assert text_block.kind == "text"
    assert text_block.source_kind == "text"
    assert text_block.provenance is not None
    assert text_block.provenance.method == "ocr_rerun"
    assert text_block.provenance.confidence == "high"
    assert text_block.provenance.flags == ["fffd_repaired:2"]
    assert [span.text for span in text_block.spans] == [
        "The value is ",
        "x",
    ]
    assert all(span.bbox is None for span in text_block.spans)

    assert equation.text == "$$\nx^2\n$$"
    assert equation.latex == "x^2"
    assert equation.caption == []
    assert equation.footnote == []
    assert equation.table_html is None
    assert equation.bbox == (20.0, 50.0, 100.0, 90.0)
    assert equation.kind == "equation"
    assert equation.source_kind == "equation"
    assert equation.provenance is not None
    assert equation.provenance.method == "ocr_rerun"
    assert equation.provenance.confidence == "high"
    assert equation.provenance.flags == ["fffd_repaired:1"]
    assert equation.spans
    assert all(span.bbox is None for span in equation.spans)
    assert report.candidates == 2
    assert report.repaired == 2
    assert report.unrepaired == 0
    assert report.fffd_before == 3
    assert report.fffd_after == 0
    document.validate_integrity()

    adapter = MinerUBlockAdapter(repair_step=step)
    repaired_document = adapter.convert(_source(path, original_blocks))
    assert MinerUBlockAdapter.version == "2"
    assert adapter.version == "2+ocr_rerun"
    assert repaired_document.adapter.version == "2+ocr_rerun"


@pytest.mark.parametrize(
    ("original_bbox", "candidate_text", "candidate_bbox"),
    [
        ([100, 100, 900, 400], "clean text", [100, 500, 900, 900]),
        ([100, 100, 900, 400], "still\ufffd", [100, 100, 900, 400]),
        ([100, 100, 900, 400], " \n\t", [100, 100, 900, 400]),
        (None, "clean text", [100, 100, 900, 400]),
    ],
)
def test_unmatched_damaged_or_bboxless_candidates_remain_low_confidence(
    tmp_path: Path,
    original_bbox: list[int] | None,
    candidate_text: str,
    candidate_bbox: list[int],
) -> None:
    path = tmp_path / "raw" / "unrepaired.pdf"
    _pdf(path, ["original"])
    original_record: dict[str, object] = {
        "type": "text",
        "text": "bad\ufffd",
        "page_idx": 0,
    }
    if original_bbox is not None:
        original_record["bbox"] = original_bbox
    candidate_record: dict[str, object] = {
        "type": "text",
        "text": candidate_text,
        "bbox": candidate_bbox,
        "page_idx": 0,
    }
    index = OcrRerunIndex(_index_document(path, [candidate_record]), {0: 0})
    step = FffdRepairStep(OcrRerunStrategy(index), enabled=True)
    document = MinerUBlockAdapter().convert(_source(path, [original_record]))
    original_model = document.pages[0].blocks[0].model_dump()

    report = step.apply(document)

    block = document.pages[0].blocks[0]
    assert block.model_dump() == original_model
    assert block.text == "bad\ufffd"
    assert block.provenance is not None
    assert block.provenance.confidence == "low"
    assert block.provenance.flags == ["fffd:1"]
    assert report.candidates == 1
    assert report.repaired == 0
    assert report.unrepaired == 1
    assert report.fffd_before == 1
    assert report.fffd_after == 1


@pytest.mark.parametrize(
    ("candidate_y", "expected"),
    [
        (60, True),
        (40, False),
    ],
)
def test_match_uses_iou_threshold(
    tmp_path: Path,
    candidate_y: int,
    expected: bool,
) -> None:
    path = tmp_path / "raw" / f"iou-{candidate_y}.pdf"
    _pdf(path, ["page"], page_size=(1000, 1000))
    document = _index_document(
        path,
        [
            {
                "type": "text",
                "text": "candidate",
                "bbox": [0, 0, 100, candidate_y],
                "page_idx": 0,
            }
        ],
    )
    index = OcrRerunIndex(document, {0: 0})

    match = index.match(0, (0, 0, 100, 100))

    assert (match is not None) is expected


def test_match_uses_page_map_and_ignores_furniture_image_and_zero_area(
    tmp_path: Path,
) -> None:
    path = tmp_path / "raw" / "match-rules.pdf"
    _pdf(path, ["page"], page_size=(1000, 1000))
    document = _index_document(
        path,
        [
            {
                "type": "text",
                "text": "mapped",
                "bbox": [10, 10, 90, 90],
                "page_idx": 0,
            },
            {
                "type": "image",
                "text": "image",
                "bbox": [0, 0, 100, 100],
                "page_idx": 0,
            },
            {
                "type": "header",
                "text": "header",
                "bbox": [0, 0, 100, 100],
                "page_idx": 0,
            },
        ],
    )
    index = OcrRerunIndex(document, {5: 0})

    match = index.match(5, (10, 10, 90, 90))

    assert match is not None
    assert match.text == "mapped"
    assert index.match(4, (10, 10, 90, 90)) is None
    assert index.match(5, (0, 0, 0, 100)) is None

    for kind in ("image", "header"):
        visual = _index_document(
            path,
            [
                {
                    "type": kind,
                    "text": kind,
                    "bbox": [0, 0, 100, 100],
                    "page_idx": 0,
                }
            ],
        )
        assert OcrRerunIndex(visual, {0: 0}).match(0, (0, 0, 100, 100)) is None


def test_match_breaks_equal_iou_ties_by_block_order(tmp_path: Path) -> None:
    path = tmp_path / "raw" / "match-tie.pdf"
    _pdf(path, ["page"], page_size=(1000, 1000))
    document = _index_document(
        path,
        [
            {
                "type": "text",
                "text": "first",
                "bbox": [0, 0, 100, 100],
                "page_idx": 0,
            },
            {
                "type": "text",
                "text": "second",
                "bbox": [0, 0, 100, 100],
                "page_idx": 0,
            },
        ],
    )

    match = OcrRerunIndex(document, {0: 0}).match(0, (0, 0, 100, 100))

    assert match is not None
    assert match.block_id == "p0-b0"


@pytest.mark.parametrize(
    ("before", "after", "expected_link"),
    [
        ("?\ufffd", "linear near the origin.", "p0-b0"),
        ("linear\ufffd near the origin.", "Linear near the origin.", None),
    ],
)
def test_repair_recomputes_continuation_links(
    tmp_path: Path,
    before: str,
    after: str,
    expected_link: str | None,
) -> None:
    path = tmp_path / "raw" / "continuation.pdf"
    _pdf(path, ["first page", "second page"])
    original_blocks = [
        {
            "type": "text",
            "text": "The map is",
            "bbox": [100, 100, 900, 400],
            "page_idx": 0,
        },
        {
            "type": "text",
            "text": before,
            "bbox": [100, 100, 900, 400],
            "page_idx": 1,
        },
    ]
    rerun_blocks = [
        {
            "type": "text",
            "text": "The map is",
            "bbox": [100, 100, 900, 400],
            "page_idx": 0,
        },
        {
            "type": "text",
            "text": after,
            "bbox": [100, 100, 900, 400],
            "page_idx": 1,
        },
    ]
    index = OcrRerunIndex(
        _index_document(path, rerun_blocks),
        {0: 0, 1: 1},
    )
    step = FffdRepairStep(OcrRerunStrategy(index), enabled=True)
    document = MinerUBlockAdapter().convert(_source(path, original_blocks))
    previously_linked = (
        document.pages[1].blocks[0].relations.continues_from == "p0-b0"
    )

    step.apply(document)

    assert previously_linked is (expected_link is None)
    assert document.pages[1].blocks[0].relations.continues_from == expected_link
    document.validate_integrity()


def test_from_artifact_dir_loads_content_list_and_maps_original_page(
    tmp_path: Path,
) -> None:
    artifact_dir = tmp_path / "ocr-rerun"
    pdf_path = tmp_path / "rerun.pdf"
    _pdf(pdf_path, ["rerun"])
    blocks = [
        {
            "type": "text",
            "text": "artifact text",
            "bbox": [100, 100, 900, 900],
            "page_idx": 0,
        }
    ]
    artifact_dir.mkdir()
    (artifact_dir / "document_content_list.json").write_text(
        json.dumps(blocks),
        encoding="utf-8",
    )

    index = OcrRerunIndex.from_artifact_dir(
        artifact_dir,
        pdf_path,
        {5: 0},
    )

    match = index.match(5, (30, 20, 170, 80))
    assert match is not None
    assert match.text == "artifact text"
    assert match.bbox == (20.0, 10.0, 180.0, 90.0)
