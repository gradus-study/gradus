"""Where an account stopped reading: privacy, order of writes, lost access, clean-up."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import time

from fastapi import FastAPI
import httpx
import pytest

from deeptutor.access import account
from deeptutor.access.account import AccountEvent, account_context
from tests.api.test_main_catalog_prebuild_lifespan import (
    FakeContainer,
    _patch_lifespan_dependencies,
)
from tests.multi_user.test_kb_catalog_api import catalog as catalog

pytestmark = pytest.mark.usefixtures("explicit_admin")

CALCULUS = ("admin:kb:shared-x", "calculus.pdf")  # 400 pages
ALGEBRA = ("admin:kb:shared-x", "algebra.pdf")  # 512 pages
FAILED = ("admin:kb:shared-y", "failed.pdf")  # length unknown
NOW = time.time()


async def call(catalog, user, method, path, book=None, **kwargs):
    catalog.installer.user = user
    if book is not None:
        kwargs["params"] = {"kb": book[0], "document_key": book[1]}
    transport = httpx.ASGITransport(app=catalog.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, f"/api/kb-catalog{path}", **kwargs)


async def save(catalog, user, book, page, read_at):
    body = {"page": page, "read_at": read_at}
    return await call(catalog, user, "PUT", "/book/position", book, json=body)


async def position(catalog, user, book):
    return (await call(catalog, user, "GET", "/book", book)).json()["position"]


async def recent(catalog, user, **params):
    reply = await call(catalog, user, "GET", "/reading", params=params)
    assert reply.status_code == 200, reply.text
    return [(row["book"]["document_key"], row["position"]["page"]) for row in reply.json()["books"]]


@pytest.mark.asyncio
async def test_a_position_is_the_accounts_own(catalog) -> None:
    assert await position(catalog, catalog.alice, CALCULUS) is None
    assert await recent(catalog, catalog.alice) == []
    reply = await save(catalog, catalog.alice, CALCULUS, 12, NOW - 50)
    assert (reply.status_code, reply.json()) == (200, {"page": 12, "read_at": NOW - 50})
    await save(catalog, catalog.bob, CALCULUS, 90, NOW - 40)

    assert (await position(catalog, catalog.alice, CALCULUS))["page"] == 12
    assert await recent(catalog, catalog.alice) == [("calculus.pdf", 12)]
    assert await recent(catalog, catalog.bob) == [("calculus.pdf", 90)]
    # Administrators share one storage area, but not what they read.
    assert await recent(catalog, catalog.admin) == []
    assert await position(catalog, catalog.admin, CALCULUS) is None
    await save(catalog, catalog.admin, CALCULUS, 7, NOW - 30)
    assert await recent(catalog, catalog.admin) == [("calculus.pdf", 7)]

    await call(catalog, catalog.bob, "DELETE", "/book/position", CALCULUS)
    assert await recent(catalog, catalog.alice) == [("calculus.pdf", 12)]


@pytest.mark.asyncio
async def test_recent_books_come_newest_first_with_their_catalogue_rows(catalog) -> None:
    await save(catalog, catalog.alice, CALCULUS, 1, NOW - 30)
    await save(catalog, catalog.alice, ALGEBRA, 2, NOW - 10)
    await save(catalog, catalog.alice, ("user:kb:alice-private", "mine.pdf"), 3, NOW - 20)
    rows = [("algebra.pdf", 2), ("mine.pdf", 3), ("calculus.pdf", 1)]
    assert await recent(catalog, catalog.alice) == rows
    assert await recent(catalog, catalog.alice, limit=2) == rows[:2]

    listed = (await call(catalog, catalog.alice, "GET", "/reading")).json()["books"]
    books = (await call(catalog, catalog.alice, "GET", "/books")).json()["items"]
    assert all(row["book"] in books for row in listed)


@pytest.mark.asyncio
async def test_the_later_reading_wins_whichever_arrives_last(catalog) -> None:
    await save(catalog, catalog.alice, CALCULUS, 30, NOW - 10)
    late = await save(catalog, catalog.alice, CALCULUS, 5, NOW - 100)
    # The device that lost learns the position that holds.
    assert (late.status_code, late.json()) == (200, {"page": 30, "read_at": NOW - 10})
    assert (await position(catalog, catalog.alice, CALCULUS))["page"] == 30
    # Going back to an earlier page later on is a later reading.
    await save(catalog, catalog.alice, CALCULUS, 7, NOW - 5)
    assert (await position(catalog, catalog.alice, CALCULUS))["page"] == 7


@pytest.mark.asyncio
async def test_a_clock_far_ahead_does_not_block_other_devices(catalog) -> None:
    ahead = (await save(catalog, catalog.alice, CALCULUS, 5, NOW + 86_400)).json()
    assert NOW <= ahead["read_at"] <= time.time()
    assert (await save(catalog, catalog.alice, CALCULUS, 6, time.time())).json()["page"] == 6
    # Seconds ahead are kept: two quick page turns may arrive in the wrong order.
    soon = time.time() + 5
    await save(catalog, catalog.alice, ALGEBRA, 9, soon + 1)
    assert (await save(catalog, catalog.alice, ALGEBRA, 8, soon)).json()["page"] == 9


@pytest.mark.asyncio
async def test_a_page_outside_the_book_is_refused(catalog) -> None:
    for page in (0, -1, 401, 10**30, 1.5, None):
        reply = await save(catalog, catalog.alice, CALCULUS, page, NOW)
        assert reply.status_code == 422, page
    assert (await save(catalog, catalog.alice, CALCULUS, 400, NOW)).status_code == 200
    # Nothing says how long this one is.
    assert (await save(catalog, catalog.alice, FAILED, 4000, NOW)).status_code == 200
    for read_at in (0, -5, "nan", "inf", None):
        assert (await save(catalog, catalog.alice, ALGEBRA, 1, read_at)).status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "book",
    [
        ("admin:kb:unknown", "calculus.pdf"),
        ("admin:kb:shared-x", "unknown.pdf"),
        ("admin:kb:shared-x", "calculus.compare.pdf"),  # hidden from students
        ("admin:kb:shared-x", "new-book.pdf"),  # an upload still waiting
    ],
)
async def test_a_book_the_account_cannot_open_is_not_written(catalog, book) -> None:
    reply = await save(catalog, catalog.alice, book, 1, NOW)
    assert (reply.status_code, reply.json()) == (404, {"detail": "Book not found"})
    his = (f"account:{catalog.bob.id}:kb:bob-private", "bob.pdf")
    assert (await save(catalog, catalog.alice, his, 1, NOW)).status_code == 404


@pytest.mark.asyncio
async def test_a_deleted_book_is_unlisted_and_back_when_it_returns(catalog) -> None:
    await save(catalog, catalog.alice, CALCULUS, 12, NOW - 20)
    await save(catalog, catalog.alice, ALGEBRA, 3, NOW - 10)
    file = catalog.root / "shared-x" / "raw" / "algebra.pdf"
    kept = file.read_bytes()
    file.unlink()
    assert await recent(catalog, catalog.alice) == [("calculus.pdf", 12)]
    # A missing book does not use up the limit.
    assert await recent(catalog, catalog.alice, limit=1) == [("calculus.pdf", 12)]
    assert await position(catalog, catalog.alice, ALGEBRA) is None
    file.write_bytes(kept)
    assert await recent(catalog, catalog.alice) == [("algebra.pdf", 3), ("calculus.pdf", 12)]


@pytest.mark.asyncio
async def test_a_library_taken_away_is_unlisted_and_back_when_given_again(catalog) -> None:
    from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService

    config = KnowledgeBaseConfigService.get_instance(catalog.root / "kb_config.json")
    await save(catalog, catalog.alice, CALCULUS, 12, NOW)
    config.set_kb_config("shared-x", {"visible_to_students": False})
    assert await recent(catalog, catalog.alice) == []
    assert (await save(catalog, catalog.alice, CALCULUS, 13, NOW + 1)).status_code == 404
    config.set_kb_config("shared-x", {"visible_to_students": True})
    assert await recent(catalog, catalog.alice) == [("calculus.pdf", 12)]


@pytest.mark.asyncio
async def test_clearing_a_book_forgets_its_position(catalog) -> None:
    await save(catalog, catalog.alice, CALCULUS, 12, NOW - 20)
    await save(catalog, catalog.alice, ("user:kb:alice-private", "mine.pdf"), 3, NOW - 10)
    books = (await call(catalog, catalog.alice, "GET", "/reading")).json()["books"]
    for row in books:
        listed = (row["book"]["kb_id"], row["book"]["document_key"])
        for _ in range(2):
            reply = await call(catalog, catalog.alice, "DELETE", "/book/position", listed)
            assert (reply.status_code, reply.content) == (204, b"")
        assert await position(catalog, catalog.alice, listed) is None
    assert await recent(catalog, catalog.alice) == []


@pytest.mark.asyncio
async def test_a_book_that_is_gone_can_still_be_cleared(catalog) -> None:
    await save(catalog, catalog.alice, CALCULUS, 12, NOW)
    file = catalog.root / "shared-x" / "raw" / "calculus.pdf"
    kept = file.read_bytes()
    file.unlink()
    await call(catalog, catalog.alice, "DELETE", "/book/position", CALCULUS)
    file.write_bytes(kept)
    assert await recent(catalog, catalog.alice) == []


def test_writes_at_the_same_moment_leave_the_latest(catalog) -> None:
    from deeptutor.services.kb_catalog.reading import ReadingPositions

    positions = ReadingPositions(user_id=catalog.alice.id, is_admin=False)

    def write(page: int) -> None:
        with account_context(catalog.alice.id):
            positions.save(*CALCULUS, page=page, read_at=NOW - 1000 + page)

    pages = [*range(1, 60, 2), *range(60, 0, -2)]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(write, pages))
    with account_context(catalog.alice.id):
        assert positions.of(*CALCULUS).page == 60


def test_a_moved_library_keeps_its_positions(catalog) -> None:
    from deeptutor.services.kb_catalog.reading import ReadingPositions
    from deeptutor.services.workspace import ContentWorkspaceService
    from deeptutor.services.workspace.context import workspace_context
    from deeptutor.services.workspace.kb_move import move_kb

    positions = ReadingPositions(user_id=catalog.alice.id, is_admin=False)
    with account_context(catalog.alice.id), workspace_context():
        # What the catalogue calls the library before and after.
        old = f"account:{catalog.alice.id}:kb:alice-private"
        positions.save(old, "mine.pdf", page=3, read_at=NOW - 10)
        target = ContentWorkspaceService().create_workspace("Research")["workspace_id"]
        move_kb("account:kb:alice-private", target)
        assert [(r.item.document_key, r.position.page) for r in positions.recent(5)] == [
            ("mine.pdf", 3)
        ]
        with workspace_context(target):
            inside = positions.recent(5)
            assert [r.position.page for r in inside] == [3]
            item = inside[0].item
            positions.save(item.kb_id, "mine.pdf", page=4, read_at=NOW)
        assert [r.position.page for r in positions.recent(5)] == [4]
        positions.clear(item.kb_id, "mine.pdf")
        assert positions.recent(5) == []


def test_libraries_of_one_name_in_two_workspaces_stay_apart(catalog) -> None:
    from deeptutor.services.kb_catalog.reading import ReadingPositions
    from deeptutor.services.workspace import ContentWorkspaceService
    from deeptutor.services.workspace.context import workspace_context

    positions = ReadingPositions(user_id=catalog.alice.id, is_admin=False)
    with account_context(catalog.alice.id), workspace_context():
        positions.save("user:kb:alice-private", "mine.pdf", page=3, read_at=NOW)
        other = ContentWorkspaceService().create_workspace("Research")["workspace_id"]
        with workspace_context(other):
            assert positions.of("user:kb:alice-private", "mine.pdf") is None


def test_deleting_an_account_deletes_its_positions(catalog, monkeypatch) -> None:
    from deeptutor.api import main as api_main
    from deeptutor.multi_user import identity
    from deeptutor.services.kb_catalog.reading import ReadingPositions

    owners = {
        user.id: ReadingPositions(user_id=user.id, is_admin=False)
        for user in (catalog.alice, catalog.bob)
    }

    def stored() -> list[int]:
        found = []
        with account_context(catalog.admin.id):
            for positions in owners.values():
                position = positions.of(*CALCULUS)
                found.append(position.page if position else 0)
        return found

    with account_context(catalog.admin.id):
        for page, positions in enumerate(owners.values(), start=1):
            positions.save(*CALCULUS, page=page, read_at=NOW)
    assert stored() == [1, 2]
    monkeypatch.setattr(account, "_handlers", defaultdict(list))
    _patch_lifespan_dependencies(monkeypatch)

    async def run() -> None:
        app = FastAPI()
        app.state.application_container = FakeContainer()
        async with api_main.lifespan(app):
            with account_context(catalog.admin.id):
                account.emit_account_event(AccountEvent.disabled, catalog.alice.id, "")
                assert stored() == [1, 2]
                assert identity.delete_user("alice")

    asyncio.run(run())
    assert stored() == [0, 2]
