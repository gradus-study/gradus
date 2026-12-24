"""Synthetic, endpoint-independent examples for the DRAFT retrieval boundary."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

BOOK_DOCUMENT_KEY = "SYNTH-calculus.pdf"
BOOK = {
    "title": "SYNTH Calculus",
    "bibliography": {
        "kind": "book",
        "language": "en",
        "title": "SYNTH Calculus",
        "subtitle": "A Synthetic Example",
        "authors": [{"family": "Example", "given": "A"}],
        "publisher": "SYNTH Press",
        "publish_place": "SYNTH City",
        "year": 2026,
        "edition_num": 2,
        "isbn": "SYNTH-ISBN",
        "doi": "10.5555/synth.example",
    },
}
BOOKS = {BOOK_DOCUMENT_KEY: BOOK}
SOURCE = {
    "kind": "book",
    "document_key": BOOK_DOCUMENT_KEY,
    "location": {
        "section": "Chapter 3 / 3.2 Mean value theorem",
        "page": "42",
        "page_index": 48,
        "chunk_id": "SYNTH-chunk-a",
        "window_members": ["SYNTH-chunk-b"],
    },
}
ANCHOR = {
    "document_key": BOOK_DOCUMENT_KEY,
    "location": SOURCE["location"],
}
MATCH = {
    "description": "Directly states the requested theorem.",
    "measure": {"basis": "jev", "value": 1.8},
    "source_discipline": {"main": "math"},
    "cross_discipline": False,
}
IMAGE = {
    "format": "png",
    "data_base64": (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/F78AAAAASUVORK5CYII="
    ),
    "width": 1,
    "height": 1,
}
REQUEST = {
    "schema_version": "dt.retrieval.v3",
    "grant": "SYNTH-opaque-grant-not-a-real-token",
    "turn_id": "SYNTH-turn",
    "user_id": "SYNTH-authorized-user",
    "kb_names": ["SYNTH-textbooks"],
    "include_image_content": False,
    "retrieval_request": {
        "content_to_explain": "Explain why the mean value theorem requires continuity on the closed interval.",
        "criteria": {
            "content_types": ["定理陈述", "定义"],
            "discipline": {"main": "math"},
            "preferred_books": [BOOK_DOCUMENT_KEY],
        },
    },
}
RESPONSE = {
    "schema_version": "dt.retrieval.v3",
    "books": BOOKS,
    "materials": [
        {
            "kind": "text",
            "text": "SYNTH: continuity on [a,b] is one hypothesis of the mean value theorem.",
            "source": SOURCE,
            "source_identity": "course_material",
            "material_role": "none",
            "content_types": ["定理陈述"],
            "match_strength": MATCH,
        },
        {
            "kind": "figure_table",
            "image_reference": "SYNTH-asset-9",
            "image_content": IMAGE,
            "figure_title": "Figure 3-2. Secant and tangent",
            "caption": "SYNTH: the tangent has the same slope as the secant.",
            "source": SOURCE,
            "source_identity": "course_material",
            "material_role": "none",
            "match_strength": {
                **MATCH,
                "measure": {"basis": "visual", "value": 0.82},
            },
        },
    ],
    "notes": [],
    "uncovered_content": [],
}


def build_retrieval_v3_examples() -> dict[str, Any]:
    """Return fresh examples; no endpoint exists or is implied by this draft."""
    from deeptutor.adapters.tm_service.retrieval_v3_contract import (
        RetrievalV3Request,
        RetrievalV3Response,
    )

    figures = deepcopy(REQUEST)
    criteria = figures["retrieval_request"]["criteria"]
    figures["include_image_content"] = True
    criteria.update(content_types=["图表/插图"], anchor_materials=[deepcopy(ANCHOR)])
    figures["retrieval_request"]["content_to_explain"] = (
        "Find an original figure or table illustrating the theorem in these materials."
    )
    restricted = deepcopy(REQUEST)
    restricted["retrieval_request"]["criteria"].update(
        restricted_books=[BOOK_DOCUMENT_KEY]
    )
    table = deepcopy(RESPONSE)
    table["materials"] = [deepcopy(RESPONSE["materials"][1])]
    table["materials"][0].update(
        image_reference="SYNTH-table-asset",
        figure_title="Table 3-1. Hypotheses",
        caption="SYNTH table note: all intervals are closed.",
    )
    weak = deepcopy(RESPONSE)
    weak["materials"] = [deepcopy(RESPONSE["materials"][0])]
    weak["materials"][0]["text"] = (
        "SYNTH: a position-time curve illustrates average and instantaneous velocity."
    )
    weak["materials"][0]["content_types"] = ["应用"]
    weak["materials"][0]["match_strength"] = {
        "description": "Related physical application; does not state the requested theorem.",
        "measure": {"basis": "jev", "value": 0.7},
        "source_discipline": {"main": "physics"},
        "cross_discipline": True,
    }
    weak["notes"] = ["Only a physics application was returned; no material states the theorem."]
    weak["uncovered_content"] = [
        {
            "content": "The requested theorem statement was not located.",
            "content_types": ["定理陈述"],
        }
    ]
    web = deepcopy(RESPONSE)
    web["materials"] = [deepcopy(RESPONSE["materials"][0])]
    web["materials"][0]["source"] = {
        "kind": "web",
        "url": "https://example.org/SYNTH-theorem",
        "title": "SYNTH theorem reference",
    }
    web["books"] = {}
    examples = {
        "request.text": REQUEST,
        "request.figures": figures,
        "request.restricted": restricted,
        "response.mixed": RESPONSE,
        "response.table": table,
        "response.weak": weak,
        "response.web": web,
        "response.empty": {
            "schema_version": "dt.retrieval.v3",
            "books": {},
            "materials": [],
            "notes": ["No matching materials were found."],
            "uncovered_content": [
                {"content": "Requested material was not found.", "content_types": []}
            ],
        },
    }
    normalized: dict[str, Any] = {}
    for name, payload in examples.items():
        model = RetrievalV3Request if name.startswith("request.") else RetrievalV3Response
        normalized[f"dt.retrieval.v3/{name}.json"] = model.model_validate(payload).model_dump(
            mode="json",
            exclude_none=True,
        )
    return normalized


def build_book_bibliography_examples() -> dict[str, Any]:
    """Return a static synthetic book bibliography record."""
    from deeptutor.adapters.tm_service.book_bibliography_contract import BookBibliography

    payload = deepcopy(BOOK["bibliography"])
    normalized = BookBibliography.model_validate(payload).model_dump(
        mode="json",
        exclude_none=True,
    )
    return {"dt.book_bibliography.v1/bibliography.compact.json": normalized}
