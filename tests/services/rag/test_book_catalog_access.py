# MIT-licensed project file (not derived from DeepTutor sources).
"""Who may see the table of contents of a book, and what is said when there is none."""

from __future__ import annotations

import pytest

from deeptutor.access.account import account_context
from deeptutor.services.kb_visibility import KbRecordView
from tests._support.recognized_books import CatalogRoute, kept_catalogs

pytestmark = pytest.mark.usefixtures("library_search")

KB = "books"
GUIDE = "# 安装\n\n合成正文。\n"


@pytest.fixture
def route() -> CatalogRoute:
    return CatalogRoute()


@pytest.fixture
def student(make_user):
    return make_user("student")


def _titles(response) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["title"] for item in response.json()["sections"]]


@pytest.mark.parametrize(
    ("name", "status"),
    [(KB, 404), (f"admin:kb:{KB}", 403)],
    ids=["by name", "by reference"],
)
def test_a_library_that_was_not_granted_gives_no_catalog(
    libraries, route, student, name, status
) -> None:
    books = libraries.site(KB, {"guide.md": GUIDE})
    books.index()
    # It is on the disk already, so the refusal does not come from a missing file.
    books.open_book("guide.md")

    response = route.get(student, name, "guide.md")

    assert response.status_code == status
    assert "安装" not in response.text


def test_a_grant_opens_the_catalog_and_its_end_closes_it(libraries, route, student) -> None:
    books = libraries.site(KB, {"guide.md": GUIDE})
    books.index()

    libraries.grant(student.id, books.ref)
    assert _titles(route.get(student, books.ref, "guide.md")) == ["安装"]
    assert list(kept_catalogs(books)) == ["guide.md"]

    libraries.revoke(student.id, books.ref)
    refused = route.get(student, books.ref, "guide.md")
    assert refused.status_code == 403
    assert "安装" not in refused.text


def test_a_library_of_the_same_name_shows_each_account_its_own_book(
    libraries, route, explicit_account, student
) -> None:
    """Names repeat per account, and so does the document key here."""
    shared = libraries.site(KB, {"guide.md": GUIDE})
    shared.index()
    own = libraries.own(student.id, KB, {"guide.md": "# 自己的笔记\n\n合成正文。\n"})
    with account_context(student.id):
        own.index()

    for _ in range(2):  # Built the first time, read from the kept file the second time.
        assert _titles(route.get(explicit_account, KB, "guide.md")) == ["安装"]
        assert _titles(route.get(student, KB, "guide.md")) == ["自己的笔记"]


def test_a_knowledge_base_without_an_index_is_the_generic_422(
    libraries, route, explicit_account
) -> None:
    """An unindexed KB has no catalog to answer with; that is a build failure."""
    libraries.site(KB, {"guide.md": GUIDE})

    response = route.get(explicit_account, KB, "guide.md")

    assert response.status_code == 422
    assert response.json()["detail"] == KbRecordView.GENERIC_CATALOG_ERROR
    # Only a timeout is worth asking again; a broken build is permanent.
    assert "retry-after" not in response.headers
    assert "fulltext_index" not in response.text


def test_the_503_contract_declares_the_detail_body(route) -> None:
    """The OpenAPI contract must describe the JSON the route really returns."""
    paths = route.app.openapi()["paths"]
    operation = paths["/api/knowledge-bases/{kb_name}/book-catalog"]["get"]
    schema = operation["responses"]["503"]["content"]["application/json"]["schema"]

    assert schema == {
        "properties": {"detail": {"type": "string"}},
        "required": ["detail"],
        "type": "object",
    }
