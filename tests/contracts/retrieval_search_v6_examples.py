"""Authenticated endpoint examples over synthetic retrieval dependencies."""

from __future__ import annotations

from typing import Any

REQUEST = {
    "schema_version": "dt.retrieval_search.v6",
    "material_kind": "reference",
    "grant": "SYNTH-opaque-grant-not-a-real-token",
    "user_id": "SYNTH-authorized-user",
    "turn_id": "SYNTH-turn",
    "kb_names": ["SYNTH-textbooks"],
    "query": "Explain the continuity hypothesis of the mean value theorem.",
}
SOURCE = {
    "chunk_id": "SYNTH-chunk-1",
    "text": "SYNTH: continuity on the closed interval is a hypothesis of the theorem.",
    "document_id": "SYNTH-document-id-calculus",
    "library_ref": "SYNTH-textbooks",
    "book_title": "Synthetic Calculus",
    "page": 12,
    "page_index": 11,
    "source_identity": "public_reference",
    "material_role": "none",
    "score": 0.85,
}
RESPONSE = {
    "schema_version": "dt.retrieval_search.v6",
    "outcome": "results",
    "reason_code": "retrieved",
    "notes": [],
    "sources": [SOURCE],
    "figures": [],
}


def build_retrieval_search_v6_examples() -> dict[str, Any]:
    """Build the examples as the stored example admin, wherever the caller runs."""
    from tests.contracts.examples_builder import example_admin_store

    with example_admin_store():
        return _build_retrieval_search_v6_examples()


def _build_retrieval_search_v6_examples() -> dict[str, Any]:
    """Build deterministic synthetic records without invoking retrieval runtime."""
    from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantSigner
    from deeptutor.adapters.tm_service.retrieval_search_v6_contract import (
        RetrievalSearchV6Request,
    )
    from tests.contracts.examples_builder import (
        NOW,
        SECRET,
    )

    grant = RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue(
        "local-admin",
        "",
        ["kb-a"],
        "turn-1",
        300,
        session_id="s",
    )
    basic = {
        "schema_version": "dt.retrieval_search.v6",
        "material_kind": "reference",
        "grant": grant,
        "user_id": "local-admin",
        "workspace": "",
        "turn_id": "turn-1",
        "kb_names": ["kb-a"],
        "query": "mean value theorem",
        "top_k": 8,
        "intent": {
            "intent_id": "proof",
            "intent_text": "find the theorem",
            "required_types": ["定理陈述"],
        },
    }
    variants = {
        "basic": {},
        "answers": {},
        "discipline": {"discipline": {"main": "math", "source": "course", "confidence": 1.0}},
        "from_student": {"material_kind": "from_student"},
        "from_student_saved": {"material_kind": "from_student"},
        "asked_again": {
            "exclude_chunk_ids": ["SYNTH-chunk-1", "web-1f0e3dad9990-8bd1b5ab51d3"],
            "exclude_asset_ids": ["SYNTH-asset"],
        },
        "learner_hint": {"learner_hint": {"learned_disciplines": ["math", "physics"]}},
        "scoped": {
            "scope": {
                "document_ids": ["SYNTH-document-id-a"],
                "page_index_start": 10,
                "page_index_end": 11,
                "exclude_document_ids": [],
            }
        },
    }
    cases = [
        *variants,
        "own_material",
        "web",
        "weak_low_match",
        "weak_no_sources",
        "weak_match_unmeasured",
        *(
            f"unavailable_{reason}"
            for reason in (
                "search_timeout",
                "index_unavailable",
                "search_failed",
                "dependency_unavailable",
                "configuration_unavailable",
            )
        ),
    ]
    out: dict[str, Any] = {}
    source = {
        "chunk_id": "SYNTH-chunk-1",
        "text": "SYNTH: continuity on the closed interval is a theorem hypothesis.",
        "document_id": "SYNTH-document-id-calculus",
        "library_ref": "SYNTH-textbooks",
        "page": 12,
        "page_index": 11,
        "source_identity": "public_reference",
        "material_role": "none",
        "score": 0.85,
    }
    for case in cases:
        request = {**basic, **variants.get(case, {})}
        RetrievalSearchV6Request.model_validate(request)
        if case.startswith("unavailable_"):
            reason = case.removeprefix("unavailable_")
            payload = {
                "outcome": "unavailable",
                "reason_code": reason,
                "notes": ["SYNTH: retrieval dependency unavailable."],
                "sources": [],
            }
        elif case in {"weak_no_sources", "asked_again"}:
            payload = {
                "outcome": "weak",
                "reason_code": "no_sources" if case == "weak_no_sources" else "no_more_sources",
                "notes": [],
                "sources": [],
            }
        else:
            row = dict(source)
            outcome, reason = "results", "retrieved"
            notes: list[str] = []
            if case == "weak_low_match":
                row["score"], outcome, reason = 0.2, "weak", "low_match"
            elif case == "weak_match_unmeasured":
                row.pop("score")
                outcome, reason = "weak", "match_unmeasured"
                notes = ["SYNTH: match measurement was unavailable."]
            if case == "web":
                row = {
                    "chunk_id": "web-1f0e3dad9990-8bd1b5ab51d3",
                    "text": source["text"],
                    "url": "https://example.edu/mean-value-theorem",
                    "source_identity": "web",
                    "material_role": "none",
                    "score": 0.85,
                }
                notes = ["Web supplement returned measured material."]
            if case == "from_student":
                row |= {
                    "chunk_id": "attachment:SYNTH-file:11:0",
                    "document_id": "SYNTH-document-id-attachment",
                    "title": "SYNTH-lecture.pdf",
                    "source_identity": "from_student",
                }
            rows = [row]
            if case == "from_student":
                del row["library_ref"]
            if case == "from_student_saved":
                # Nothing was sent in the conversation; the student saved the file earlier.
                row |= {
                    "chunk_id": "SYNTH-own-chunk",
                    "document_id": "SYNTH-document-id-notes",
                    "library_ref": "SYNTH-own-library",
                    "title": "SYNTH-lecture-notes.pdf",
                    "source_identity": "own_material",
                }
            if case == "own_material":
                own = {
                    "chunk_id": "SYNTH-own-chunk",
                    "document_id": "SYNTH-document-id-notes",
                    "library_ref": "SYNTH-own-library",
                    "title": "SYNTH-lecture-notes.pdf",
                    "source_identity": "own_material",
                    "score": 0.7,
                }
                rows.append(row | own)
                notes = ["Student's own materials not searched yet: 1 files."]
            payload = {
                "outcome": outcome,
                "reason_code": reason,
                "notes": notes,
                "sources": rows,
            }
        payload = {"schema_version": "dt.retrieval_search.v6", **payload}
        name = "results" if case == "basic" else case
        out[f"dt.retrieval_search.v6/response.{name}.json"] = payload
        if case in variants:
            request["schema_version"] = "dt.retrieval_search.v6"
            out[f"dt.retrieval_search.v6/request.{case}.json"] = request
    return out
