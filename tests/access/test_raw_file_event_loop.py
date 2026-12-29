# MIT-licensed project file (not derived from DeepTutor sources).
"""Reader file requests over HTTP against the backend that refuses to block the loop."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio

from deeptutor.access import casdoor_backend
from deeptutor.access.casdoor_client import BoundedReads
from tests._knowledge_router_import import import_knowledge_router
from tests.access.test_casdoor import client as client
from tests.access.test_casdoor import server as server
from tests.access.test_casdoor_owners import owner_files as owner_files
from tests.access.test_casdoor_runtime import casdoor as casdoor

PDF = b"%PDF-1.4\n" + bytes(range(256)) * 8
BOOK_DOC_ID = "book-doc-id"
NOTE_DOC_ID = "note-doc-id"
URL = f"/api/knowledge-bases/{{}}/documents/{BOOK_DOC_ID}/file"


@pytest_asyncio.fixture
async def http(casdoor, client, owner_files):
    import json

    from deeptutor.access.account import account_context
    from deeptutor.api.main import app
    from tests.account_fixtures import auth_headers

    import_knowledge_router()
    for name in ("visible", "hidden"):
        kb_dir = owner_files / "knowledge_bases" / name
        raw = kb_dir / "raw"
        raw.mkdir()
        (raw / "book.pdf").write_bytes(PDF)
        (raw / "note.txt").write_text("plain note", encoding="utf-8")
        (kb_dir / "metadata.json").write_text(
            json.dumps(
                {
                    "library_search_documents": {
                        "book.pdf": {"document_id": BOOK_DOC_ID, "path": "book.pdf"},
                        "note.txt": {"document_id": NOTE_DOC_ID, "path": "note.txt"},
                    }
                }
            ),
            encoding="utf-8",
        )
    with account_context("d"):
        headers = auth_headers()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
        headers=headers,
    ) as session:
        yield session
    await client.aclose()


@pytest.mark.asyncio
async def test_original_book_file_is_served_whole_and_by_range(http):
    whole = await http.get(URL.format("visible"))
    assert whole.status_code == 200
    assert whole.content == PDF
    assert whole.headers["content-type"] == "application/pdf"

    part = await http.get(URL.format("visible"), headers={"Range": "bytes=100-199"})
    assert part.status_code == 206
    assert part.content == PDF[100:200]
    assert part.headers["content-range"] == f"bytes 100-199/{len(PDF)}"


@pytest.mark.asyncio
async def test_original_book_file_still_refuses_unreadable_and_escaping_paths(http):
    assert (await http.get(URL.format("hidden"))).status_code == 404
    escape = "/api/knowledge-bases/visible/files/%2e%2e/%2e%2e/kb_config.json"
    assert (await http.get(escape)).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        f"/api/knowledge-bases/visible/documents/{NOTE_DOC_ID}/preview-text",
        "/api/knowledge-bases/visible/ocr-queue",
        "/api/knowledge-bases/visible/ocr-review",
    ],
)
async def test_library_reads_do_not_check_access_on_the_event_loop(http, path, caplog):
    caplog.set_level("INFO", logger="deeptutor.access.casdoor_backend")
    assert (await http.get(path)).status_code == 200
    assert "sync_on_event_loop" not in caplog.text


@pytest.mark.asyncio
async def test_granted_admin_skill_reaches_the_turn_tool(http, casdoor, server, owner_files):
    from deeptutor.access.account import account_context
    from deeptutor.access.casdoor_translation import Permission, encode
    from deeptutor.access.entry import ResourceType
    from deeptutor.tools.builtin import ReadSkillTool

    skill = owner_files / "user" / "workspace" / "skills" / "shared-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: shared-skill\n---\nShared steps")
    server.policies["permissions"].append(
        Permission(
            "gradus/default", encode(ResourceType.skill, "admin:skill:shared-skill"), ("read",)
        ).object()
    )
    with account_context("d"):
        result = await ReadSkillTool().execute(name="shared-skill")
    assert result.success, result.content
    assert "Shared steps" in result.content


@pytest.mark.asyncio
async def test_a_burst_of_file_requests_waits_for_access_slots(http, monkeypatch, caplog):
    """More requests at once than local read slots are queued, not turned into errors."""
    caplog.set_level("INFO", logger="deeptutor.access.casdoor_backend")
    # The queue behind one slot can outlast the real limits on a busy machine.
    from deeptutor.access import casdoor_client

    now = [0.0]
    clock = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(casdoor_client, "time", clock)
    monkeypatch.setattr(casdoor_backend, "time", clock)
    monkeypatch.setattr(
        casdoor_client,
        "asyncio",
        SimpleNamespace(**{**vars(asyncio), "sleep": lambda _: asyncio.sleep(0)}),
    )
    reads = BoundedReads(1)
    monkeypatch.setattr(casdoor_backend, "LOCAL_READS", reads)
    try:
        replies = await asyncio.gather(*(http.get(URL.format("visible")) for _ in range(24)))
    finally:
        reads.executor.shutdown()
    assert {reply.status_code for reply in replies} == {200}
    assert "saturated" not in caplog.text


def test_concurrent_first_callers_share_one_library_manager(casdoor, owner_files):
    """The reader compares managers by identity; two instances hid shared books (404)."""
    from deeptutor.multi_user.knowledge_access import _cached_manager, _manager_for

    root = str((owner_files / "knowledge_bases").resolve())
    for _ in range(20):
        _cached_manager.cache_clear()
        start = threading.Barrier(8)

        def first_call(start=start):
            start.wait()
            return _manager_for(root)

        with ThreadPoolExecutor(8) as pool:
            managers = [call.result() for call in [pool.submit(first_call) for _ in range(8)]]
        assert len({id(manager) for manager in managers}) == 1


@pytest.mark.asyncio
async def test_access_slots_that_stay_busy_refuse_with_a_retryable_status(http, monkeypatch):
    from deeptutor.access import casdoor_client

    now = [0.0]
    # The backend sets the deadline and the client spends it; both read the same clock.
    clock = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(casdoor_client, "time", clock)
    monkeypatch.setattr(casdoor_backend, "time", clock)

    async def advance(delay):
        now[0] += delay
        await asyncio.sleep(0)

    monkeypatch.setattr(
        casdoor_client, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": advance})
    )
    reads = BoundedReads(1)
    monkeypatch.setattr(casdoor_backend, "LOCAL_READS", reads)
    release = threading.Event()
    assert reads.slots.acquire(blocking=False)
    held = reads.submit(release.wait)
    try:
        reply = await http.get(URL.format("visible"))
        assert reply.status_code == 503
        assert reply.headers["retry-after"] == "1"
        assert PDF not in reply.content
    finally:
        release.set()
        held.result()
        reads.executor.shutdown()


@pytest.mark.asyncio
async def test_waits_that_use_up_the_deadline_refuse_with_a_retryable_status(http, monkeypatch):
    """Each wait is short enough; together they outlast the operation."""
    from deeptutor.access import casdoor_client

    real = casdoor_backend.LOCAL_READS.run
    now = [0.0]
    clock = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(casdoor_client, "time", clock)
    monkeypatch.setattr(casdoor_backend, "time", clock)

    def queued(deadline, function, *args):
        now[0] += 1.6
        return real(deadline, function, *args)

    monkeypatch.setattr(casdoor_backend.LOCAL_READS, "run", queued)
    reply = await http.get(URL.format("visible"))
    assert reply.status_code == 503
    assert reply.headers["retry-after"] == "1"
    assert PDF not in reply.content


@pytest.mark.asyncio
async def test_a_failed_access_decision_never_serves_the_file(http, server):
    server.reply = {"status": "error", "data": []}
    reply = await http.get(URL.format("visible"))
    assert reply.status_code >= 400
    assert PDF not in reply.content
