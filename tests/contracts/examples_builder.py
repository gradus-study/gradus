"""Provider-generated example payloads of the gradus-app contracts (written to ``contracts/examples``).

Served-contract examples come from real code paths; unserved drafts use endpoint-independent records.
Strings are synthetic; the only normalisation is that
wall-clock ``seconds`` timings of the fallback trace are set to 0.0 so the files are deterministic.
Layout: ``<schema name>/<role>.<case>.json`` where ``role`` is a key of the schema's ``x-roles``.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterator
import contextlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.adapters.tm_service import retrieval_service as retrieval_service_module
from deeptutor.adapters.tm_service.retrieval_endpoint import TmRetrievalEndpoint
from deeptutor.adapters.tm_service.retrieval_grant import (
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_service import KbSearchPort, TmRetrievalService
from deeptutor.learning.course_models import CourseWireBlock
from deeptutor.multi_user.models import KnowledgeResource
from deeptutor.services.rag.pipelines.library_search.row_scope import RowScope
from tests.adapters.test_tm_figures_endpoint import StubFigureSearcher

NOW = 2_000_000_000
SECRET = "synthetic-endpoint-secret-0123456789"
TOKEN = "synthetic-endpoint-token-0123456789"
SEARCH_ROUTE = "/internal/tm/retrieval/search"
FIGURES_ROUTE = "/internal/tm/retrieval/figures"

SEARCH_RESULT = {
    "provider": "library_search",
    "sources": [
        {
            "chunk_id": "chunk-0001",
            "text": "Synthetic passage about the mean value theorem.",
            "document_id": "doc-synthetic-a",
            "document_key": "doc-synthetic-a",
            "title": "Synthetic Calculus",
            "page": 12,
            "page_index": 11,
            "section": "3.2",
            "chunk_type": "theorem",
            "score": 0.85,
        },
        {
            "chunk_id": "chunk-0002",
            "text": "Synthetic worked example.",
            "document_id": "doc-synthetic-a",
            "document_key": "doc-synthetic-a",
            "title": "Synthetic Calculus",
            "page": 13,
            "page_index": 12,
            "chunk_types": ["example"],
            "score": 0.75,
        },
        {
            "chunk_id": "chunk-0003",
            "text": "Synthetic answer key entry.",
            "document_id": "doc-synthetic-a",
            "document_key": "doc-synthetic-a",
            "title": "Synthetic Calculus",
            "page": 301,
            "page_index": 300,
            "score": 0.65,
        },
        {
            "chunk_id": "chunk-0004",
            "text": "Synthetic solutions manual entry.",
            "document_id": "doc-synthetic-solutions",
            "document_key": "doc-synthetic-solutions",
            "title": "Synthetic Solutions",
            "page": 5,
            "page_index": 4,
            "score": 0.55,
        },
    ],
    "retrieval": {"degraded": False, "warnings": [], "qgate": {"status": "passed"}},
}


class ScopeAwareSearcher(KbSearchPort):
    """Returns ``SEARCH_RESULT`` filtered the way the pipeline filters: allow-list, then ``row_scope``."""

    async def search(
        self, *, kb_name: str, query: str, top_k: int, intent: Any, **options: Any
    ) -> dict[str, Any]:
        result = json.loads(json.dumps(SEARCH_RESULT))
        rows = result["sources"]
        if options.get("document_keys"):
            rows = [row for row in rows if row["document_key"] in options["document_keys"]]
        if isinstance(options.get("row_scope"), RowScope):
            rows = options["row_scope"].keep(rows)
        result["sources"] = rows[:top_k]
        return result


def _zero_timings(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: 0.0 if k == "seconds" else _zero_timings(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_zero_timings(v) for v in value]
    return value


def _client(monkeypatch: pytest.MonkeyPatch, kb_dir: Path, *, searcher: Any = None) -> TestClient:
    (kb_dir / "kb_config.json").write_text(
        json.dumps(
            {"knowledge_bases": {"kb-a": {"purpose": "textbook", "rag_provider": "library_search"}}}
        ),
        encoding="utf-8",
    )
    resource = KnowledgeResource(id="admin:kb:kb-a", name="kb-a", base_dir=kb_dir, source="admin")
    monkeypatch.setattr(
        retrieval_service_module,
        "resolve_for_rag",
        lambda name: resource if name == "kb-a" else None,
    )
    from deeptutor.adapters.tm_service.retrieval_settings import TmRetrievalSettings

    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        searcher or ScopeAwareSearcher(),
        clock=lambda: NOW,
        figure_searcher=StubFigureSearcher(),
        course_books=SimpleNamespace(books_for_turn=lambda turn, session_id="": []),
    )
    app = FastAPI()
    settings = TmRetrievalSettings(secret=SECRET, token=TOKEN, configured=True)
    app.include_router(TmRetrievalEndpoint(settings, service).build_router())
    return TestClient(app)


def _settings_for_examples() -> Any:
    from deeptutor.adapters.tm_service.retrieval_settings import TmRetrievalSettings

    return TmRetrievalSettings(secret=SECRET, token=TOKEN, configured=True)


@contextlib.contextmanager
def example_admin_store() -> Iterator[None]:
    """Generate examples as a stored admin whose id keeps the published example bytes."""
    from deeptutor.access.account import account_context
    from deeptutor.multi_user import identity, paths

    with pytest.MonkeyPatch.context() as patch, tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        patch.setattr(identity, "USERS_FILE", root / "accounts.json")
        patch.setattr(identity, "AUTH_DIR", root)
        patch.setattr(paths, "ADMIN_WORKSPACE_ROOT", root)
        patch.setattr(paths, "SYSTEM_ROOT", root / "system")
        patch.setattr(paths, "_path_services", {})
        identity._write_users(
            {"local-admin": {"id": "local-admin", "hash": "synthetic", "role": "admin"}}
        )
        with account_context("local-admin"):
            yield


def build_about_me_examples() -> dict[str, Any]:
    """Endpoint-independent synthetic records for the unserved 关于我 draft."""
    version = "dt.about_me.v1"
    records = {
        "request.basic": {"schema_version": version, "grant": "synthetic-per-turn-grant"},
        "response.written": {
            "schema_version": version,
            "address": "小林",
            "free_text": (
                "Synthetic: second-year electrical engineering student taking Signals and Systems; "
                "already took Circuits. Prefers a worked example before the definition."
            ),
        },
        "response.empty": {"schema_version": version, "address": "", "free_text": ""},
    }
    return {f"{version}/{name}.json": payload for name, payload in records.items()}


def build_source_text_examples() -> dict[str, Any]:
    """Endpoint-independent synthetic records; attachments are not implemented by the endpoint yet."""
    from copy import deepcopy

    version = "dt.source_text.v2"
    request = {
        "schema_version": version,
        "turn_id": "synthetic-turn",
        "user_id": "synthetic-user",
        "grant": "synthetic-per-turn-grant",
        "material": {
            "kind": "library",
            "kb_name": "synthetic-library",
            "document_key": "synthetic-notes.pdf",
        },
        "range": {"kind": "all"},
        "include_page_images": False,
        "max_page_images": 4,
        "image_max_side": 1600,
        "image_rotation": 0,
    }
    returned = {
        "schema_version": version,
        "outcome": "ok",
        "reason_code": "returned",
        "notes": [],
        "material": {
            "kind": "library",
            "source_type": "my_materials",
            "title": "Synthetic notes",
            "document_key": "synthetic-notes.pdf",
            "page_count": 2,
        },
        "pages": [
            {"page_index": 0, "page": "i", "text": "# Synthetic section\nSynthetic $x=1$."},
            {"page_index": 1, "page": "1", "text": "Synthetic second page."},
        ],
        "images_omitted": 0,
    }
    records = {
        "request.all": request,
        "request.pages": {**request, "range": {"kind": "pages", "page_start": 0, "page_end": 2}},
        "request.section": {
            **request,
            "range": {"kind": "section", "heading": "Synthetic section"},
        },
        "request.attachment": {
            **request,
            "material": {
                "kind": "attachment",
                "session_id": "synthetic-session",
                "attachment_id": "synthetic-attachment",
            },
        },
        "response.ok": returned,
    }
    image_response = deepcopy(returned)
    image_response["pages"][0]["image"] = {
        "media_type": "image/png",
        "data_base64": (
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
            "+A8AAQUBAScY42YAAAAASUVORK5CYII="
        ),
        "width": 1,
        "height": 1,
    }
    records["response.ok_image"] = image_response
    section_response = deepcopy(returned)
    section_response["section_heading"] = "Synthetic section"
    section_response["pages"] = section_response["pages"][:1]
    records["response.ok_section"] = section_response
    attachment_response = deepcopy(returned)
    attachment_response["material"] = {
        "kind": "attachment",
        "source_type": "chat_attachment",
        "title": "Synthetic attachment",
        "attachment_id": "synthetic-attachment",
        "page_count": 2,
    }
    records["response.ok_attachment"] = attachment_response
    # A photo is one page that was never recognized: null text plus the upright original as JPEG.
    records["request.attachment_photo"] = {
        **records["request.attachment"],
        "material": {
            "kind": "attachment",
            "session_id": "synthetic-session",
            "attachment_id": "synthetic-photo",
        },
        "include_page_images": True,
    }
    # The first answer showed sideways writing, so the tutor asks for the same photo turned.
    records["request.attachment_photo_rotated"] = {
        **records["request.attachment_photo"],
        "image_rotation": 90,
    }
    photo_response = deepcopy(attachment_response)
    photo_response["material"].update(
        title="synthetic-photo.jpg", attachment_id="synthetic-photo", page_count=1
    )
    photo_page = {"page_index": 0, "page": "1", "text": None}
    photo_response["pages"] = [photo_page]
    photo_image = {
        "media_type": "image/jpeg",
        "data_base64": (
            "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABsSFBcUERsXFhceHBsgKEIrKCUlKFE6PTBCYFVl"
            "ZF9VXVtqeJmBanGQc1tdhbWGkJ6jq62rZ4C8ybqmx5moq6T/wAALCAABAAEBAREA/8QAFAAB"
            "AAAAAAAAAAAAAAAAAAAABv/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8ATP/Z"
        ),
        "width": 1,
        "height": 1,
    }
    records["response.ok_photo"] = {
        **photo_response,
        "pages": [{**photo_page, "image": photo_image}],
    }
    records["response.ok_photo_image_not_requested"] = {**photo_response, "images_omitted": 1}
    for name, outcome, reason, fields in [
        ("too_long", "refused", "too_long", {"page_count": 21}),
        ("not_readable", "refused", "not_readable", {}),
        ("pending", "not_ready", "parsing", {"parse_state": "pending"}),
        ("parsing", "not_ready", "parsing", {"parse_state": "parsing"}),
        ("parse_failed", "not_ready", "parse_failed", {"parse_state": "failed"}),
        ("dependency_unavailable", "unavailable", "dependency_unavailable", {}),
    ]:
        records[f"response.{name}"] = {
            "schema_version": version,
            "outcome": outcome,
            "reason_code": reason,
            "notes": [],
            **fields,
        }
    return {f"{version}/{name}.json": payload for name, payload in records.items()}


def build_examples() -> dict[str, Any]:
    with example_admin_store():
        return _build_examples()


def _build_examples() -> dict[str, Any]:
    """``{relative path under contracts/examples: JSON value}``."""
    from tests.adapters.test_tm_session_source import build_session_source_examples
    from tests.contracts.learning_draft_examples import build_learning_draft_examples
    from tests.contracts.retrieval_search_v6_examples import build_retrieval_search_v6_examples
    from tests.contracts.retrieval_v3_examples import (
        build_book_bibliography_examples,
        build_retrieval_v3_examples,
    )
    from tests.contracts.session_source_v2_examples import build_session_source_v2_examples

    grant = RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue(
        "local-admin", "", ["kb-a"], "turn-1", 300
    )
    headers = {"Authorization": f"Bearer {TOKEN}"}
    common = {
        "grant": grant,
        "user_id": "local-admin",
        "workspace": "",
        "turn_id": "turn-1",
        "kb_names": ["kb-a"],
    }
    search_request = {
        "schema_version": "dt.retrieval_search.v6",
        "material_kind": "reference",
        **common,
        "query": "mean value theorem",
        "intent": {
            "intent_id": "proof",
            "intent_text": "find the theorem",
            "required_types": ["定理陈述"],
        },
        "top_k": 8,
    }
    figures_request = {
        "schema_version": "dt.retrieval_figures.v4",
        "mode": "select",
        **common,
        "query": "what does the brachial plexus supply",
        "step_text": "show the plexus",
        "ref_chunk_ids": ["chunk-0001", "chunk-0002"],
    }
    images_request = {**figures_request, "include_images": True, "image_max_side": 512}
    out: dict[str, Any] = {
        **build_about_me_examples(),
        **build_book_bibliography_examples(),
        **build_learning_draft_examples(),
        **build_retrieval_search_v6_examples(),
        **build_retrieval_v3_examples(),
        **build_session_source_v2_examples(),
        **build_source_text_examples(),
    }
    with pytest.MonkeyPatch.context() as monkeypatch, tempfile.TemporaryDirectory() as tmp:
        out.update(build_session_source_examples(Path(tmp), monkeypatch))
    with pytest.MonkeyPatch.context() as monkeypatch, tempfile.TemporaryDirectory() as tmp:
        for key in (
            "EXA_API_KEY",
            "TAVILY_API_KEY",
            "DEEPTUTOR_JEV_URL",
            "DEEPTUTOR_JEV_API_KEY_ENV",
            "DEEPTUTOR_LIBRARY_SEARCH_QUERY_PROVIDER",
            "OPENROUTER_API_KEY",
            "DEEPSEEK_API_KEY",
        ):
            monkeypatch.delenv(key, raising=False)
        client = _client(monkeypatch, Path(tmp))
        figures = client.post(FIGURES_ROUTE, headers=headers, json=figures_request)
        assert figures.status_code == 200, figures.text
        figures_discipline_request = {
            **figures_request,
            "discipline": {"main": "medical", "sub": "anatomy", "source": "jev", "confidence": 0.9},
        }
        figures_discipline = client.post(
            FIGURES_ROUTE, headers=headers, json=figures_discipline_request
        )
        assert figures_discipline.status_code == 200, figures_discipline.text
        out["dt.retrieval_figures.v4/request.discipline.json"] = figures_discipline_request
        out["dt.retrieval_figures.v4/response.discipline.json"] = figures_discipline.json()
        figures_other_request = {
            **figures_discipline_request,
            "discipline": {"main": "other", "source": "keyword"},
        }
        figures_other = client.post(FIGURES_ROUTE, headers=headers, json=figures_other_request)
        assert figures_other.status_code == 200, figures_other.text
        out["dt.retrieval_figures.v4/request.discipline_other.json"] = figures_other_request
        out["dt.retrieval_figures.v4/response.discipline_other.json"] = figures_other.json()
        # The planner's coarse candidates (no JEV); same response shape, unscored.
        figures_candidates_request = {**figures_request, "mode": "candidates"}
        figures_candidates = client.post(
            FIGURES_ROUTE, headers=headers, json=figures_candidates_request
        )
        assert figures_candidates.status_code == 200, figures_candidates.text
        out["dt.retrieval_figures.v4/request.candidates.json"] = figures_candidates_request
        out["dt.retrieval_figures.v4/response.candidates.json"] = figures_candidates.json()
        out["dt.retrieval_figures.v4/request.basic.json"] = figures_request
        out["dt.retrieval_figures.v4/request.images.json"] = images_request
        out["dt.retrieval_figures.v4/response.basic.json"] = figures.json()
        errors = {
            "unauthorized": client.post(SEARCH_ROUTE, headers={}, json=search_request),
            "bad_request": client.post(SEARCH_ROUTE, headers=headers, json={"nonsense": 1}),
            # An unknown *string* version is its own code, not ``bad_request``.
            "unsupported_schema_version": client.post(
                SEARCH_ROUTE,
                headers=headers,
                json={**search_request, "schema_version": "dt.retrieval_search.v1"},
            ),
            "grant_invalid": client.post(
                SEARCH_ROUTE, headers=headers, json={**search_request, "user_id": "other"}
            ),
            "kb_forbidden": client.post(
                FIGURES_ROUTE, headers=headers, json={**figures_request, "kb_names": ["kb-x"]}
            ),
        }
        assert (
            errors["unsupported_schema_version"].json()["error"]["code"]
            == "unsupported_schema_version"
        ), errors["unsupported_schema_version"].text
        for name, response in errors.items():
            assert response.status_code >= 400, name
            out[f"dt.error.v1/envelope.{response.status_code}_{name}.json"] = response.json()
    bound = CourseWireBlock.bounded(
        {
            "status": "bound",
            "course_id": "course-synthetic",
            "canonical_name": "Synthetic Calculus",
            "discipline": "math",
            "discipline_sub": "calculus",
            "aliases": ["calc"],
            "path_id": "path-synthetic",
            "path_status": "ready",
            "kind": "textbook",
            "books": ["doc-synthetic-a"],
            "binding_id": "binding-synthetic",
            "binding_source": "user_pick",
            "confirmed": True,
        }
    )
    out["deeptutor.course.v1/block.bound.json"] = bound
    out["deeptutor.course.v1/block.none.json"] = CourseWireBlock.none()
    return json.loads(json.dumps(out))


def render_example(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def example_files(contracts: Path) -> dict[str, Path]:
    """Backend-owned examples, excluding tutor and library-search service output."""
    root = contracts / "examples"
    return {
        path.relative_to(root).as_posix(): path
        for path in sorted(root.rglob("*.json"))
        if not path.relative_to(root).parts[0].startswith(("tm.", "lib."))
    }
