"""Cross-language parity for the settled-message trace preview.

The backend and the web reducer each trim and dedupe citation rows. The
fixture holds synthetic event sequences plus the preview both must produce, so
the Python test and ``web/tests/trace-memory/parity.test.ts`` assert the same values.

The ``boolean n`` and ``sources + done`` cases are where the two sides
are most likely to drift apart.

The vectors with thousands of mechanically repeated rows store a ``generate``
recipe instead of the expanded input. Both tests expand the recipe with the
same rule and compare their own output against a sha256 of its canonical
compact JSON, plus the kept row count and citation numbers.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from deeptutor.services.session.event_preview import compact_trace_preview

FIXTURE = Path(__file__).resolve().parents[3] / "web/tests/fixtures/trace-preview-parity.json"


def _expand_events(generate: dict[str, Any]) -> list[dict[str, Any]]:
    """Rebuild a generated vector's events from its recipe.

    Keep this in step with ``expandGeneratedEvents`` in
    ``web/tests/trace-memory/parity.test.ts``: both sides must hand their own
    implementation the same synthetic stream.
    """
    fill = generate["fill"]
    events: list[dict[str, Any]] = []
    for spec in generate["events"]:
        row_blocks = spec.get("row_blocks")
        if row_blocks is None:
            events.append(dict(spec))
            continue
        rows: list[dict[str, Any]] = []
        for block in row_blocks:
            block_fill = block.get("fill", fill)
            for index in range(block["count"]):
                row: dict[str, Any] = {}
                if "n_from" in block:
                    row["n"] = block["n_from"] + index * block.get("n_step", 1)
                row["type"] = block.get("type", "web")
                if "url_prefix" in block:
                    row["url"] = f"{block['url_prefix']}{index + 1}"
                elif "url" in block:
                    row["url"] = block["url"]
                for field in ("title", "page_label", "kind"):
                    chars = block.get(f"{field}_chars", 0)
                    if chars:
                        row[field] = block.get(f"{field}_fill", block_fill) * chars
                rows.append(row)
        events.append(
            {
                "type": spec["type"],
                "seq": spec["seq"],
                "metadata": {**spec.get("metadata", {}), "sources": rows},
            }
        )
    return events


def _canonical_sha256(preview: list[dict[str, Any]], truncated: bool) -> str:
    """Hash the preview the way the web test hashes it: sorted keys, no spaces."""
    canonical = json.dumps(
        {"events": preview, "truncated": truncated},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _kept_source_rows(preview: list[dict[str, Any]]) -> list[Any]:
    for event in preview:
        if event.get("type") == "sources":
            return event["metadata"]["sources"]
    return []


def test_python_preview_matches_the_shared_parity_fixture() -> None:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))

    assert fixture["cases"]
    for case in fixture["cases"]:
        generate = case.get("generate")
        events = _expand_events(generate) if generate else case["events"]
        preview, truncated = compact_trace_preview(events)
        expected = case["expected"]

        assert truncated is expected["truncated"], case["name"]
        if generate:
            rows = _kept_source_rows(preview)
            kept_n = [
                row["n"]
                for row in rows
                if isinstance(row, dict)
                and isinstance(row.get("n"), int)
                and not isinstance(row.get("n"), bool)
            ]
            assert len(rows) == expected["kept_rows"], case["name"]
            assert kept_n == expected["kept_n"], case["name"]
            assert _canonical_sha256(preview, truncated) == expected["sha256"], case["name"]
        else:
            assert preview == expected["events"], case["name"]
