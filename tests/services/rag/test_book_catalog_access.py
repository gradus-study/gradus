# MIT-licensed project file (not derived from DeepTutor sources).
"""Who may see a service-backed table of contents."""

from __future__ import annotations

import pytest

from deeptutor.services.kb_visibility import KbRecordView
from tests._support.library_seed import seed_library
from tests._support.recognized_books import CatalogRoute

pytestmark = pytest.mark.usefixtures("library_search")

KB = "books"


@pytest.fixture
def route() -> CatalogRoute:
    return CatalogRoute()


@pytest.fixture
def student(make_user):
    return make_user("student")


def _seed(library, library_search):
    return seed_library(
        library.folder,
        library_search.fresh_label(),
        {"guide.md": [{"text": "安装", "section": "安装"}]},
    )["guide.md"]


def _titles(response) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["title"] for item in response.json()["sections"]]


@pytest.mark.parametrize(
    ("name", "status"),
    [("books", 404), ("admin:kb:books", 403)],
    ids=["by name", "by reference"],
)
def test_a_library_that_was_not_granted_gives_no_catalog(
    libraries, route, student, library_search, name, status
) -> None:
    books = libraries.site(KB)
    document_id = _seed(books, library_search)

    response = route.get(student, name, document_id)

    assert response.status_code == status
    assert "安装" not in response.text


def test_a_grant_opens_the_catalog_and_its_end_closes_it(
    libraries, route, student, library_search
) -> None:
    books = libraries.site(KB)
    document_id = _seed(books, library_search)

    libraries.grant(student.id, books.ref)
    assert _titles(route.get(student, books.ref, document_id)) == ["安装"]

    libraries.revoke(student.id, books.ref)
    refused = route.get(student, books.ref, document_id)
    assert refused.status_code == 403
    assert "安装" not in refused.text


def test_a_library_of_the_same_name_shows_each_account_its_own_book(
    libraries, route, explicit_account, student, library_search
) -> None:
    shared = libraries.site(KB)
    shared_id = _seed(shared, library_search)
    own = libraries.own(student.id, KB)
    own_id = _seed(own, library_search)

    assert _titles(route.get(explicit_account, KB, shared_id)) == ["安装"]
    assert _titles(route.get(student, KB, own_id)) == ["安装"]


def test_a_knowledge_base_without_an_index_is_the_generic_422(
    libraries, route, explicit_account
) -> None:
    books = libraries.site(KB, {"not-indexed.md": "synthetic"})
    document_id = books.document_id("not-indexed.md")

    response = route.get(explicit_account, KB, document_id)

    assert response.status_code == 422
    assert response.json()["detail"] == KbRecordView.GENERIC_CATALOG_ERROR
    assert "retry-after" not in response.headers


def test_the_503_contract_declares_the_detail_body(route) -> None:
    paths = route.app.openapi()["paths"]
    operation = paths["/api/knowledge-bases/{kb_name}/book-catalog"]["get"]
    schema = operation["responses"]["503"]["content"]["application/json"]["schema"]

    assert schema == {
        "properties": {"detail": {"type": "string"}},
        "required": ["detail"],
        "type": "object",
    }
