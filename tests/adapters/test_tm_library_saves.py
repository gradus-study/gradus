# MIT-licensed project file (not derived from DeepTutor sources).
"""A student saves a file of the conversation among their materials.

Accounts, conversations, libraries, access lists and the routes are real. Indexing of the library
and the policy server are stand-ins.
"""

from __future__ import annotations

import asyncio
import errno

from fastapi import FastAPI
import httpx
import pytest

pytestmark = pytest.mark.usefixtures("library_search")

from deeptutor.access import entry
from deeptutor.access.account import account_context
from deeptutor.access.casdoor_backend import CasdoorBackend
from deeptutor.access.casdoor_client import CasdoorClient, Denied
from deeptutor.access.knowledge import account_kb_manager, resolve_kb
from deeptutor.api.main import access_error_handler
from deeptutor.api.routers import attachments, kb_catalog
from deeptutor.core.errors import AccessError
from deeptutor.knowledge.document_registry import document_id_for_path
from deeptutor.multi_user.paths import get_admin_path_service
from deeptutor.services.config import get_kb_config_service
from deeptutor.services.rag import attachment_library
from tests.adapters.test_tm_library_copies import BOOK, MINE, NAME
from tests.adapters.test_tm_library_copies import chat as chat  # noqa: F401
from tests.adapters.test_tm_own_materials import LECTURE
from tests.adapters.test_tm_own_materials import world as world  # noqa: F401
from tests.api.test_library_access import library_api as library_api  # noqa: F401
from tests.api.test_library_sharing import shared as shared

GUIDE = b"Set the window to Hann on channel 3."


def application() -> FastAPI:
    app = FastAPI()
    app.include_router(attachments.router, prefix="/files/attachments")
    app.include_router(kb_catalog.router, prefix="/api/kb-catalog")
    app.add_exception_handler(AccessError, access_error_handler)
    return app


def save(*names: str, user: str = "bob", session: str = "s", target: str | None = None) -> list:
    """The answers to requests that arrive at the same time."""

    async def act():
        transport = httpx.ASGITransport(app=application())
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            body = {"json": {"target_kb": target}} if target else {}
            return await asyncio.gather(
                *(client.post(f"/files/attachments/{session}/{a}/save", **body) for a in names)
            )

    with account_context(user):
        return asyncio.run(act())


def saved(response: httpx.Response) -> tuple[str, str]:
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"kb_id", "material_id"}
    return body["kb_id"], body["material_id"]


def opened(place: tuple[str, str], user: str = "bob") -> dict:
    """The answer of the catalogue about the book, as the page that opens it asks."""

    async def act():
        transport = httpx.ASGITransport(app=application())
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            params = {"kb": place[0], "document_id": document_id}
            return (await client.get("/api/kb-catalog/book", params=params)).json()

    with account_context(user):
        resource = resolve_kb(place[0])
        document_id = document_id_for_path(
            resource.base_dir / resource.name / "metadata.json", place[1]
        )
        return asyncio.run(act())


def test_the_first_save_creates_a_library_and_names_where_the_file_is(chat):  # noqa: F811
    chat.send(("a", "guide.txt", GUIDE))
    assert chat.libraries() == {}
    place = saved(*save("a"))
    assert chat.libraries() == {MINE: [place[1]]}
    answer = opened(place)
    assert answer["present"] is True
    assert (answer["book"]["kb_id"], answer["book"]["path"]) == place
    assert len(chat.indexed) == 1


def test_it_goes_to_the_default_library_of_the_student(chat):  # noqa: F811
    for name in ("algebra", "notes"):
        chat.world.own("bob", name, {"lecture.md": LECTURE})
    with account_context("bob"):
        get_kb_config_service().set_default_kb("notes")
    chat.send(("a", "guide.txt", GUIDE))
    place = saved(*save("a"))
    assert chat.libraries() == {"algebra": ["lecture.md"], "notes": [place[1], "lecture.md"]}
    assert opened(place)["present"] is True


def test_two_files_saved_at_once_share_one_new_library(chat):  # noqa: F811
    chat.send(("a", "one.txt", GUIDE), ("b", "two.txt", LECTURE.encode()))
    places = [saved(answer) for answer in save("a", "b")]
    assert chat.libraries() == {MINE: sorted(name for _, name in places)}
    assert len({library for library, _ in places}) == 1


def test_saving_the_same_file_again_stores_no_second_one(chat):  # noqa: F811
    chat.send(("a", "guide.txt", GUIDE), ("b", "copy.txt", GUIDE))
    first, repeated, other = (saved(answer) for answer in save("a", "a", "b"))
    assert saved(*save("a")) == first == repeated
    assert other != first
    assert [len(files) for files in chat.libraries().values()] == [2]
    assert opened(first)["present"] is opened(other)["present"] is True


@pytest.mark.parametrize("change", ["another default", "shared with others"])
def test_a_saved_file_is_found_where_it_is(chat, change):  # noqa: F811
    chat.world.own("bob", "notes", {"lecture.md": LECTURE})
    chat.send(("a", "guide.txt", GUIDE))
    place = saved(*save("a"))
    if change == "another default":
        chat.world.own("bob", "later", {"other.md": LECTURE})
        with account_context("bob"):
            get_kb_config_service().set_default_kb("later")
    else:
        chat.world.shared.grant("carol", ref="account:bob:kb:notes", by="bob")
    before = chat.libraries()
    assert saved(*save("a")) == place
    assert chat.libraries() == before


def test_a_long_file_kept_by_itself_is_not_saved_twice(chat):  # noqa: F811
    chat.send(("a", NAME, BOOK))
    before = chat.libraries()
    library, material = saved(*save("a"))
    assert chat.libraries() == before == {MINE: [material]}
    assert opened((library, material))["present"] is True


@pytest.mark.parametrize("has_own", [True, False])
def test_a_read_only_library_from_the_teacher_is_never_the_target(chat, has_own):  # noqa: F811
    chat.world.textbook({"other.md": LECTURE})
    if has_own:
        chat.world.own("bob", "notes", {"lecture.md": LECTURE})
    with account_context("bob"):
        get_kb_config_service().set_default_kb("textbooks")
    chat.send(("a", "guide.txt", GUIDE))
    place = saved(*save("a"))
    assert place[1] in chat.libraries()["notes" if has_own else MINE]
    raw = get_admin_path_service().get_knowledge_bases_root() / "textbooks" / "raw"
    assert [path.name for path in raw.rglob("*") if path.is_file()] == ["other.md"]


def test_a_file_the_shared_library_has_is_opened_there(chat):  # noqa: F811
    chat.world.textbook({"other.md": LECTURE})
    raw = get_admin_path_service().get_knowledge_bases_root() / "textbooks" / "raw"
    (raw / "guide.txt").write_bytes(GUIDE)
    from deeptutor.knowledge.document_registry import register_library_document

    register_library_document(raw.parent / "metadata.json", "guide.txt")
    chat.send(("a", "mine.txt", GUIDE))
    place = saved(*save("a"))
    assert place == ("admin:kb:textbooks", "guide.txt")
    assert (chat.libraries(), opened(place)["present"]) == ({}, True)


def test_a_file_no_library_takes_leaves_no_new_library(chat):  # noqa: F811
    chat.send(("a", "tool.exe", b"MZ"))
    assert save("a")[0].status_code == 409
    assert save("missing")[0].status_code == 404
    assert chat.libraries() == {}


def test_an_administrator_has_to_name_the_library(chat):  # noqa: F811
    chat.send(("a", "guide.txt", GUIDE), user="operator")
    before = chat.libraries("operator")
    assert save("a", user="operator")[0].status_code == 409
    assert chat.libraries("operator") == before


def test_a_named_library_is_answered_by_its_catalogue_id(chat):  # noqa: F811
    chat.world.own("bob", "notes", {"lecture.md": LECTURE})
    chat.send(("a", "guide.txt", GUIDE))
    places = {saved(*save("a", target=name)) for name in ("notes", "account:kb:notes")}
    assert len(places) == 1
    place = places.pop()
    assert opened(place)["present"] is True
    chat.world.own("bob", "other", {"other.md": LECTURE})
    refused = save("a", target="other")[0]
    assert refused.status_code == 409
    assert refused.json()["detail"] == "Attachment is already saved in another library"
    assert chat.libraries()["other"] == ["other.md"]
    assert opened(place)["present"] is True


@pytest.mark.parametrize("outage", ["", "get-permissions"])
@pytest.mark.parametrize("has_own", [True, False])
def test_nothing_is_stored_while_access_is_undecided(chat, has_own, outage):  # noqa: F811
    if has_own:
        chat.world.own("bob", "notes", {"lecture.md": LECTURE})
    else:
        chat.world.textbook({"other.md": LECTURE})
    chat.send(("a", "guide.txt", GUIDE))
    before = chat.libraries()
    arguments = CasdoorClient._arguments

    def broken(self, operation, value):
        if outage in operation:
            raise Denied("rpc_error")
        return arguments(self, operation, value)

    with chat.monkeypatch.context() as patch:
        # The stand-in takes every failure for a refusal; the real one tells them apart.
        patch.setattr(type(entry._casdoor()), "_run", CasdoorBackend._run)
        patch.setattr(CasdoorClient, "_arguments", broken)
        (answer,) = save("a")
    assert (answer.status_code, answer.headers.get("Retry-After")) == (503, "1"), answer.text
    assert chat.libraries() == before
    saved(*save("a"))


@pytest.mark.parametrize("target", [None, "notes"])
@pytest.mark.parametrize("place", ["own", "shared"])
def test_a_library_file_that_cannot_be_read_is_passed_over(chat, caplog, place, target):  # noqa: F811
    chat.world.own("bob", "notes", {"lecture.md": LECTURE})
    chat.world.textbook({"other.md": LECTURE})
    if place == "own":
        with account_context("bob"):
            raw = account_kb_manager().get_knowledge_base_path("notes") / "raw"
    else:
        raw = get_admin_path_service().get_knowledge_bases_root() / "textbooks" / "raw"
    damaged = raw / "damaged.txt"
    damaged.write_bytes(GUIDE)
    read = attachment_library.content_hash

    def content_hash(path):
        if path == damaged:
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return read(path)

    chat.monkeypatch.setattr(attachment_library, "content_hash", content_hash)
    chat.send(("a", "guide.txt", GUIDE))
    library, material = saved(*save("a", target=target))
    assert library == "account:" + chat.id("bob") + ":kb:notes"
    assert (material != "damaged.txt", material in chat.libraries()["notes"]) == (True, True)
    if target is None:  # An explicit target does not look for duplicate content.
        assert "damaged.txt" in caplog.text


def test_a_library_whose_folder_cannot_be_made_is_not_left_behind(chat):  # noqa: F811
    chat.send(("a", "guide.txt", GUIDE))
    with chat.monkeypatch.context() as patch:
        patch.setattr(
            "deeptutor.knowledge.initializer.ensure_data_volume_writable",
            lambda path: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space", str(path))),
        )
        (answer,) = save("a")
    assert answer.status_code == 500
    assert "No space" not in answer.text and "/" not in answer.json()["detail"]
    assert chat.libraries() == {}
    place = saved(*save("a"))
    assert chat.libraries() == {MINE: [place[1]]}
