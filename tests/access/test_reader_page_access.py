# MIT-licensed project file (not derived from DeepTutor sources).
"""Reader pages over HTTP: how often one request asks Casdoor, and what a busy one answers."""

from collections import Counter
import json

import httpx
import pytest

from deeptutor.access.account import Principal
from deeptutor.access.casdoor_backend import Busy
from deeptutor.access.casdoor_client import Denied
from deeptutor.access.casdoor_translation import Permission
from deeptutor.access.entry import Action, Forbidden, Resource, ResourceType
from tests.access.test_casdoor import client as client
from tests.access.test_casdoor import server as server
from tests.access.test_casdoor_owners import owner_files as owner_files
from tests.access.test_casdoor_runtime import casdoor as casdoor
from tests.access.test_raw_file_event_loop import BOOK_DOC_ID
from tests.access.test_raw_file_event_loop import http as http

FILE = f"/api/knowledge-bases/{{}}/documents/{BOOK_DOC_ID}/file"
IMAGE = f"/api/knowledge-bases/visible/source-page?document_id={BOOK_DOC_ID}&page=1"
TEXT = f"/api/knowledge-bases/visible/reflow-pages?document_id={BOOK_DOC_ID}&first=1&count=8"


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [FILE.format("visible"), IMAGE, TEXT])
async def test_one_request_asks_casdoor_each_question_once(http, server, url):
    server.calls.clear()
    await http.get(url)
    asked = Counter(str(call) for call in server.calls)
    # The account, whether it administers storage, and whether it may read the book.
    assert sorted(kind for kind, _ in server.calls) == ["enforce", "enforce", "get-user"], asked
    assert set(asked.values()) == {1}


@pytest.mark.asyncio
async def test_a_revoked_library_is_refused_on_the_very_next_request(http, server):
    assert (await http.get(FILE.format("visible"))).status_code == 200
    kept = server.policies["permissions"]
    server.policies["permissions"] = []
    assert (await http.get(FILE.format("visible"))).status_code == 404
    server.policies["permissions"] = kept
    assert (await http.get(FILE.format("visible"))).status_code == 200


@pytest.mark.asyncio
async def test_a_disabled_account_is_refused_on_the_very_next_request(http, server):
    assert (await http.get(FILE.format("visible"))).status_code == 200
    next(row for row in server.catalog["accounts"] if row["id"] == "d")["disabled"] = True
    reply = await http.get(FILE.format("visible"))
    assert reply.status_code == 403
    assert "retry-after" not in reply.headers


@pytest.mark.asyncio
@pytest.mark.parametrize("library", ["visible", "hidden", "absent"])
@pytest.mark.parametrize("operation", ["get-user", "enforce"])
@pytest.mark.parametrize(
    "failure", [httpx.ReadTimeout("slow"), httpx.ConnectError("down"), 502, RuntimeError("fault")]
)
async def test_an_unreachable_permission_service_is_retryable(
    http, client, monkeypatch, library, operation, failure
):
    real = client._sync.request

    def request(method, path, **kwargs):
        if path != "/api/" + operation:
            return real(method, path, **kwargs)
        if isinstance(failure, int):
            return httpx.Response(failure)
        raise failure

    monkeypatch.setattr(client._sync, "request", request)
    reply = await http.get(FILE.format(library))
    assert reply.status_code == 503
    assert reply.headers["retry-after"] == "1"
    # The answer must not tell a readable library from a hidden or absent one.
    assert reply.json() == {"detail": "Access check is busy; retry shortly"}


UNREADABLE = [
    "hidden",
    "absent",
    "admin:kb:hidden",
    "admin:kb:absent",
    "account:p:kb:own",
    "account:p:kb:absent",
    "account:nobody:kb:own",
]
BUSY = {"detail": "Access check is busy; retry shortly"}


def _fail_library_check(client, monkeypatch, failure):
    """Only the question about one library fails; account and storage checks answer."""
    real = client.call

    def call(operation, value, deadline):
        if operation == "enforce" and "knowledge" in json.dumps(value):
            raise Denied(failure)
        return real(operation, value, deadline)

    monkeypatch.setattr(client, "call", call)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["http_error", "rpc_error", "saturated", "deadline"])
async def test_a_failed_library_check_does_not_show_which_libraries_exist(
    http, client, monkeypatch, failure
):
    _fail_library_check(client, monkeypatch, failure)
    for library in ["visible", *UNREADABLE]:
        reply = await http.get(FILE.format(library))
        assert (library, reply.status_code, reply.json()) == (library, 503, BUSY)
        assert reply.headers["retry-after"] == "1"


@pytest.mark.asyncio
async def test_unreadable_libraries_answer_as_before_when_the_check_works(http):
    for library in UNREADABLE:
        reply = await http.get(FILE.format(library))
        expected = (
            (403, "Knowledge base access denied")
            if library.startswith("admin:kb:")
            else (404, "Knowledge base not found")
        )
        assert (library, reply.status_code, reply.json()["detail"]) == (library, *expected)


@pytest.mark.parametrize("action", [Action.read, Action.use, Action.write])
@pytest.mark.parametrize("granted", [False, True])
@pytest.mark.parametrize("failing", [None, "library", "manage", "assignments"])
def test_hidden_and_absent_libraries_fail_alike(
    casdoor, client, server, owner_files, monkeypatch, action, granted, failing
):
    if granted:
        # Publication covers every library; a hidden one still needs an assignment.
        server.policies["permissions"].append(
            Permission("gradus/default", "knowledge-base:*", (action.value,)).object()
            | {"users": [], "groups": ["gradus/standard-users"]}
        )
    real = client.call

    def call(operation, value, deadline):
        text = json.dumps(value)
        kind = (
            "assignments"
            if operation in {"batch-enforce", "get-permissions"}
            else "library"
            if "knowledge" in text
            else "manage"
            if "manage" in text
            else ""
        )
        if kind == failing:
            raise Denied("http_error")
        return real(operation, value, deadline)

    monkeypatch.setattr(client, "call", call)

    def outcome(name):
        try:
            casdoor.resolve(Principal("d", ""), action, Resource(ResourceType.knowledge_base, name))
        except (Busy, Forbidden) as exc:
            return type(exc), str(exc)
        return None

    for prefix in ("", "admin:kb:"):
        hidden, absent = outcome(prefix + "hidden"), outcome(prefix + "absent")
        if hidden is not None:
            assert absent == hidden


@pytest.mark.asyncio
async def test_absurd_page_numbers_are_refused(http):
    reply = await http.get(TEXT.replace("first=1", "first=" + "9" * 30))
    assert reply.status_code == 422
    assert reply.json()["detail"][0]["loc"] == ["query", "first"]
