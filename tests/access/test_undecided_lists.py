# MIT-licensed project file (not derived from DeepTutor sources).
"""Lists of what an account may use, while the permission service does not answer."""

import httpx
import pytest

from tests.access.test_casdoor import client as client
from tests.access.test_casdoor import server as server
from tests.access.test_casdoor_owners import owner_files as owner_files
from tests.access.test_casdoor_runtime import _start_student_turn
from tests.access.test_casdoor_runtime import casdoor as casdoor
from tests.access.test_casdoor_runtime import shared_model as shared_model
from tests.access.test_raw_file_event_loop import BOOK_DOC_ID
from tests.access.test_raw_file_event_loop import http as http

BUSY = {"detail": "Access check is busy; retry shortly"}
MODELS = "/api/settings/llm-options"
LISTS = [
    MODELS,
    "/api/tools",
    "/api/skills/list",
    "/api/skills/unknown-skill",
    "/api/knowledge-bases/list",
    "/api/knowledge-bases/list?resource_library=true",
    "/api/dashboard/source-library/knowledge",
    "/api/kb-catalog/books",
    f"/api/kb-catalog/book?kb=admin:kb:visible&document_id={BOOK_DOC_ID}",
    "/api/settings/workspace/resources",
]
FAILURES = [httpx.ReadTimeout("slow"), httpx.ConnectError("down"), 502]


@pytest.fixture
def outage(client, monkeypatch):
    """Make the named operations of the permission service fail, or work again."""
    failing = {}
    real_sync = client._sync.request
    real_async = httpx.AsyncClient.request

    def answer(path):
        failure = failing.get(path.removeprefix("/api/"), failing.get("*"))
        if isinstance(failure, Exception):
            raise failure
        return httpx.Response(failure) if failure else None

    def request(method, path, **kwargs):
        return answer(path) or real_sync(method, path, **kwargs)

    async def arequest(self, method, path, **kwargs):
        # The test's own HTTP client is not the permission service.
        service = str(self.base_url).startswith("http://casdoor.test")
        return (service and answer(path)) or await real_async(self, method, path, **kwargs)

    monkeypatch.setattr(client._sync, "request", request)
    monkeypatch.setattr(httpx.AsyncClient, "request", arequest)
    return failing


@pytest.mark.asyncio
@pytest.mark.parametrize("url", LISTS)
@pytest.mark.parametrize("failure", FAILURES, ids=["timeout", "refused", "502"])
async def test_a_list_without_a_decision_asks_to_come_back(
    http, shared_model, outage, url, failure
):
    before = await http.get(url)
    outage["*"] = failure
    reply = await http.get(url)
    assert (reply.status_code, reply.json()) == (503, BUSY)
    assert reply.headers["retry-after"] == "1"
    outage.clear()
    after = await http.get(url)
    assert (after.status_code, after.json()) == (before.status_code, before.json())


@pytest.mark.asyncio
async def test_a_book_is_not_called_gone_when_only_its_library_is_undecided(http, monkeypatch):
    from deeptutor.access import knowledge
    from deeptutor.core.errors import AccessError

    url = f"/api/kb-catalog/book?kb=admin:kb:visible&document_id={BOOK_DOC_ID}"
    before = await http.get(url)
    assert before.json()["book"]["file_name"] == "book.pdf"

    def undecided(_ref, **_kwargs):
        raise AccessError(503, BUSY["detail"])

    with monkeypatch.context() as patched:
        patched.setattr(knowledge, "resolve_kb", undecided)
        reply = await http.get(url)
    assert (reply.status_code, reply.json()) == (503, BUSY)
    assert (await http.get(url)).json() == before.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", FAILURES, ids=["timeout", "refused", "502"])
async def test_recent_reading_is_not_called_empty_without_a_decision(http, outage, failure):
    url = "/api/kb-catalog/reading"
    book = f"/api/kb-catalog/book/position?kb=admin:kb:visible&document_id={BOOK_DOC_ID}"
    written = await http.put(book, json={"page": 3, "read_at": 1000})
    assert written.status_code == 200, written.text
    before = await http.get(url)
    assert [row["position"]["page"] for row in before.json()["books"]] == [3]
    outage["*"] = failure
    for reply in (await http.get(url), await http.put(book, json={"page": 4, "read_at": 2000})):
        assert (reply.status_code, reply.json()) == (503, BUSY)
        assert reply.headers["retry-after"] == "1"
    outage.clear()
    assert (await http.get(url)).json() == before.json()


@pytest.mark.asyncio
async def test_the_model_list_returns_with_the_permission_service(http, shared_model, outage):
    outage["batch-enforce"] = httpx.ReadTimeout("slow")
    assert (await http.get(MODELS)).status_code == 503
    outage.clear()
    options = (await http.get(MODELS)).json()["options"]
    assert [row["model_id"] for row in options] == ["m"]


@pytest.mark.asyncio
async def test_an_account_without_models_still_gets_an_empty_list(http):
    reply = await http.get(MODELS)
    assert (reply.status_code, reply.json()["options"]) == (200, [])


@pytest.mark.asyncio
async def test_a_refusal_is_not_retryable(http, server):
    next(row for row in server.catalog["accounts"] if row["id"] == "d")["disabled"] = True
    for url in LISTS[:4]:
        reply = await http.get(url)
        assert reply.status_code != 503, url


@pytest.mark.asyncio
async def test_a_turn_does_not_start_on_an_undecided_model(
    casdoor, shared_model, client, outage, tmp_path, monkeypatch
):
    from deeptutor.access.account import account_context

    outage["*"] = httpx.ReadTimeout("slow")
    try:
        with account_context("d"), pytest.raises(RuntimeError) as refused:
            await _start_student_turn(tmp_path, monkeypatch, {})
    finally:
        await client.aclose()
    assert "assigned" not in str(refused.value)


@pytest.mark.asyncio
async def test_a_turn_runs_without_the_tools_nobody_decided_on(
    casdoor, shared_model, client, tmp_path, monkeypatch
):
    from deeptutor.access.account import account_context
    from deeptutor.access.casdoor_client import Denied

    real = client.acall

    async def acall(operation, value, deadline):
        if operation == "batch-enforce" and "tool" in str(value):
            raise Denied("rpc_error")
        return await real(operation, value, deadline)

    monkeypatch.setattr(client, "acall", acall)
    try:
        with account_context("d"):
            started = await _start_student_turn(
                tmp_path, monkeypatch, {"tools": ["web_search", "brainstorm"]}
            )
    finally:
        await client.aclose()
    assert started["tools"] == []


def test_a_turn_keeps_its_own_skills_and_drops_undecided_ones(casdoor, outage):
    from deeptutor.access.account import account_context
    from deeptutor.services.skill.runtime import runtime_skills, skill_sources

    with account_context("d"):
        outage["*"] = httpx.ReadTimeout("slow")
        assert "admin" not in {source for _, _, source in skill_sources(for_turn=True)}
        runtime_skills()
