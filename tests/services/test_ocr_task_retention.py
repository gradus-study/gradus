# MIT-licensed project file (not derived from DeepTutor sources).
"""OCR tasks go with their conversation, with inactivity and after their retention."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
import sqlite3
import subprocess
import sys
import threading

import pytest

from deeptutor.services import ocr
from deeptutor.services.ocr import retention
from deeptutor.services.path_service import PathService
from deeptutor.services.rag import (
    attachment_parse_status,
    attachment_retention,
    attachments,
    refresh_attachment_parse,
    session_deletion_consumer,
    submit_attachment_parse,
)
from deeptutor.services.rag.attachment_retention import (
    find_unneeded_ocr_tasks,
    remove_unneeded_ocr_tasks,
    take_finished_ocr_results,
)
from deeptutor.services.rag.attachments import _scope
from deeptutor.services.session.events import SessionDeleted, SessionScope
from deeptutor.services.storage.attachment_store import LocalDiskAttachmentStore
from deeptutor.utils import pdf_backend
from tests._support.timing import eventually
from tests.services.test_ocr_attachment_provider import (
    FakeGradusOcr,
    finish,
    pdf,
    provider,
    request,
)

DAY = 86400.0
NOW = 1_700_000_000.0


def task_event(service, name: str, key: str) -> threading.Event:
    return getattr(service, name).setdefault(key, threading.Event())


def observe_calls(transport) -> threading.Event:
    called = threading.Event()

    class Calls(list):
        def append(self, value):
            super().append(value)
            called.set()

    transport.calls = Calls(transport.calls)
    return called


@pytest.fixture
def student(tmp_path, monkeypatch):
    """One student's stores, with OCR where the application keeps it."""
    paths = PathService(workspace_root=tmp_path / "data")
    for module in ("rag.attachments", "ocr.factory"):
        monkeypatch.setattr(f"deeptutor.services.{module}.get_path_service", lambda: paths)
    store = LocalDiskAttachmentStore(tmp_path / "attachments")
    monkeypatch.setattr("deeptutor.services.storage.get_attachment_store", lambda: store)
    transport = FakeGradusOcr()
    service = provider(paths.get_user_root() / "ocr", transport)
    service._test_work_finished = {}
    work = service._work

    def tracked_work(key):
        try:
            work(key)
        finally:
            task_event(service, "_test_work_finished", key).set()

    service._work = tracked_work
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: service)
    return service


def scan(size: int = 0) -> bytes:
    return pdf(1) + b"%" + os.urandom(size)


async def send(session: str, content: bytes, *, wait: bool = True) -> dict:
    status = await submit_attachment_parse(
        session, "doc", filename="scan.pdf", content=content, media_type="application/pdf"
    )
    if wait and status["state"] not in {"parsed", "failed"}:
        service = ocr.get_ocr_service()
        key = service._key(status["request_id"], attachments._scope(session, "doc"))
        finished = task_event(service, "_test_work_finished", key)
        async with asyncio.timeout(30):
            while status["state"] not in {"parsed", "failed"}:
                assert await asyncio.to_thread(finished.wait, 30)
                finished.clear()
                status = await refresh_attachment_parse(session, "doc")
    return status


def delete(session: str) -> None:
    session_deletion_consumer(SessionScope(user_id="u", workspace_id="w"))(
        SessionDeleted(
            event_id=f"delete-{session}",
            session_id=session,
            user_id="u",
            workspace_id="w",
            occurred_at="2026-12-20T00:00:00Z",
        )
    )


def tasks(service) -> set[str]:
    with sqlite3.connect(service.root / "tasks.sqlite") as db:
        return {row[0] for row in db.execute("SELECT scope FROM tasks")}


def change(service, scope: str, *, age_days=None, expires_in_days=None) -> None:
    with sqlite3.connect(service.root / "tasks.sqlite") as db:
        if age_days is not None:
            db.execute(
                "UPDATE task_retention SET created_at=? "
                "WHERE key IN (SELECT key FROM tasks WHERE scope=?)",
                (NOW - age_days * DAY, scope),
            )
        if expires_in_days is not None:
            at = datetime.fromtimestamp(NOW, timezone.utc) + timedelta(days=expires_in_days)
            db.execute(
                "UPDATE tasks SET snapshot=json_set(snapshot, '$.expires_at', ?) WHERE scope=?",
                (at.isoformat(), scope),
            )


@pytest.mark.asyncio
async def test_deleting_a_conversation_frees_its_ocr_tasks_only(student):
    # Both conversations hold the same file.
    content = scan(4 * 1024 * 1024)
    for session in ("gone", "kept"):
        assert (await send(session, content))["state"] == "parsed"
    database = student.root / "tasks.sqlite"
    before = database.stat().st_size
    assert before > 8 * 1024 * 1024
    ledger = student.accounting.ledger.entries()

    delete("gone")
    assert tasks(student) == {_scope("kept", "doc")}
    assert database.stat().st_size < before * 0.6
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT count(DISTINCT key) FROM assets").fetchone()[0] == 1
    assert len(list(student.root.glob("?" * 64 + ".lock"))) == 1
    # What was spent stays on record.
    assert student.accounting.ledger.entries() == ledger
    delete("gone")
    assert attachment_parse_status("kept", "doc")["state"] == "parsed"


@pytest.mark.asyncio
async def test_a_deletion_interrupted_before_ocr_is_finished_on_redelivery(student, monkeypatch):
    await send("gone", scan())
    real = retention._discard

    def stopped(*_args, **_options):
        raise OSError("process stopped")

    monkeypatch.setattr(retention, "_discard", stopped)
    with pytest.raises(OSError):
        delete("gone")
    monkeypatch.setattr(retention, "_discard", real)
    delete("gone")
    assert tasks(student) == set()
    assert attachment_parse_status("gone", "doc") is None


@pytest.mark.asyncio
async def test_a_running_conversion_of_a_deleted_conversation_removes_itself(student):
    transport = student.transport
    transport.gate.clear()
    started = observe_calls(transport)
    status = await send("gone", scan(), wait=False)
    assert await asyncio.to_thread(started.wait, 10)
    try:
        delete("gone")
        # The worker still needs its rows for the accounting.
        assert tasks(student) == {_scope("gone", "doc")}
    finally:
        transport.gate.set()
    key = student._key(status["request_id"], attachments._scope("gone", "doc"))
    assert await asyncio.to_thread(task_event(student, "_test_work_finished", key).wait, 10)
    assert tasks(student) == set()
    assert student.accounting.ledger.entries()[0]["actual_usd"] == 0.03
    with sqlite3.connect(student.root / "tasks.sqlite") as db:
        assert db.execute("SELECT count(*) FROM assets").fetchone()[0] == 0
    assert status["state"] == "pending"


@pytest.mark.asyncio
async def test_a_waiting_conversion_of_a_deleted_conversation_is_never_paid(student, monkeypatch):
    jobs = []
    monkeypatch.setattr(student, "_schedule", jobs.append)
    await send("gone", scan(), wait=False)
    delete("gone")
    assert tasks(student) == set()
    for key in jobs:
        student._work(key)
    assert student.transport.calls == []


@pytest.mark.asyncio
async def test_a_conversation_deleted_during_the_submission_leaves_no_task(student, monkeypatch):
    submit = student.submit

    async def late(request, **kwargs):
        delete("gone")
        return await submit(request, **kwargs)

    monkeypatch.setattr(student, "submit", late)
    monkeypatch.setattr(student, "_schedule", lambda _key: None)
    await send("gone", scan(), wait=False)
    assert tasks(student) == set()


@pytest.mark.asyncio
async def test_a_task_accepted_while_its_conversation_is_deleted_goes(student, monkeypatch):
    """The deletion has already looked for OCR tasks, but still has its own rows."""
    looked, accepted = threading.Event(), threading.Event()
    discard = ocr.discard_ocr_scopes

    def slow(scopes):
        discard(scopes)
        if threading.current_thread() is deletion:
            looked.set()
            assert accepted.wait(20)

    native = attachments._native_pages

    async def native_then_deletion(*args):
        pages = await native(*args)
        deletion.start()
        assert await asyncio.to_thread(looked.wait, 20)
        return pages

    monkeypatch.setattr(ocr, "discard_ocr_scopes", slow)
    monkeypatch.setattr(attachments, "_native_pages", native_then_deletion)
    deletion = threading.Thread(target=delete, args=("gone",))
    await send("gone", scan(), wait=False)
    accepted.set()
    await asyncio.to_thread(deletion.join)
    await eventually(lambda: not tasks(student))
    assert student.transport.calls == [] and attachment_parse_status("gone", "doc") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["intent", "picture", "result"])
async def test_a_busy_database_postpones_and_loses_nothing(student, monkeypatch, step):
    busy = []

    def once(real, wanted):
        def call(*args, **options):
            if wanted(*args) and not busy:
                busy.append(step)
                raise sqlite3.OperationalError("database is locked")
            return real(*args, **options)

        return call

    if step == "picture":
        monkeypatch.setattr(
            pdf_backend, "render_page", once(pdf_backend.render_page, lambda *_args: True)
        )
    else:
        state = "parsing" if step == "intent" else "parsed"
        monkeypatch.setattr(student, "_save", once(student._save, lambda _k, t: t.state == state))
    status = await send("s", scan())
    assert busy and (status["state"], status["failure"]) == ("parsed", None)
    text = next(student.root.parents[2].rglob("*-p0.md")).read_text()
    assert "could not be saved" not in text and ".png" in text
    assert len({call["client_job_id"] for call in student.transport.calls}) == 1
    assert [entry["actual_usd"] for entry in student.accounting.ledger.entries()] == [0.03]


@pytest.mark.asyncio
async def test_the_sweep_removes_only_tasks_nobody_needs(student):
    now = NOW
    names = ("expired", "inactive", "new-in-inactive", "active", "unsettled")
    for session in names:
        await send(session, scan(1024 * 1024))
        change(student, _scope(session, "doc"), age_days=40, expires_in_days=5)
    change(student, _scope("expired", "doc"), expires_in_days=-1)
    change(student, _scope("new-in-inactive", "doc"), age_days=1)
    # Stored by an earlier release, for a conversation deleted since.
    await student.submit(request(scan(1024 * 1024), "ownerless"))
    await finish(student, "ownerless")
    change(student, "opaque-scope", age_days=2)
    # Another caller may record its owner after OCR accepted the task.
    await student.submit(request(scan(), "just-sent"))
    await finish(student, "just-sent")
    with sqlite3.connect(student.root / "tasks.sqlite") as db:
        db.execute(
            "UPDATE tasks SET scope='other' WHERE key=?",
            (student._key("just-sent", "opaque-scope"),),
        )
        db.execute(
            "DELETE FROM task_retention WHERE key=?", (student._key("ownerless", "opaque-scope"),)
        )
    active = {"active": now, "expired": now}
    options = {"now": now, "activity_lookup": lambda sid: active.get(sid, now - 31 * DAY)}

    preview = find_unneeded_ocr_tasks(**options)
    assert sorted(preview.tasks.values()) == ["expired", "inactive", "inactive", "without_owner"]
    assert preview.bytes_by_reason["without_owner"] > 1024 * 1024
    assert len(tasks(student)) == 7  # Looking changes nothing.

    assert remove_unneeded_ocr_tasks(**options) == 4
    assert tasks(student) == {_scope("active", "doc"), _scope("new-in-inactive", "doc"), "other"}
    assert remove_unneeded_ocr_tasks(**options) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", ["by nobody", "by the student"])
async def test_a_result_nobody_took_is_stored_before_its_task_goes(student, asked):
    await send("away", scan(), wait=False)
    await finish(
        student, attachment_parse_status("away", "doc")["request_id"], _scope("away", "doc")
    )
    change(student, _scope("away", "doc"), age_days=8, expires_in_days=-1)
    with attachments._database() as db:
        db.execute("UPDATE attachment_jobs SET snapshot=json_set(snapshot, '$.started_at', 1)")
    options = {"now": NOW, "activity_lookup": lambda _sid: NOW}
    assert remove_unneeded_ocr_tasks(**options) == 0
    if asked == "by nobody":
        assert await take_finished_ocr_results() == 1
        status = attachment_parse_status("away", "doc")
    else:
        status = await refresh_attachment_parse("away", "doc")
    assert (status["state"], status["failure"]) == ("parsed", None)
    assert await take_finished_ocr_results() == 0
    assert remove_unneeded_ocr_tasks(**options) == 1
    assert len(student.transport.calls) == 1


@pytest.mark.asyncio
async def test_taking_results_never_resumes_unpaid_work(student, monkeypatch):
    jobs = []
    monkeypatch.setattr(student, "_schedule", jobs.append)
    await send("away", scan(), wait=False)
    jobs.clear()
    assert await take_finished_ocr_results() == 0
    assert jobs == []


@pytest.mark.asyncio
async def test_a_registry_created_again_proves_nothing(student):
    await send("s", scan())
    change(student, _scope("s", "doc"), age_days=5)
    next(student.root.parents[1].rglob("chat_attachments.sqlite")).unlink()
    assert attachment_parse_status("s", "doc") is None  # Creates an empty one.
    assert find_unneeded_ocr_tasks(now=NOW).tasks == {}
    delete("other")  # A conversation was deleted here, so having no attachment is a fact.
    assert list(find_unneeded_ocr_tasks(now=NOW).tasks.values()) == ["without_owner"]


@pytest.mark.asyncio
async def test_missing_records_do_not_make_tasks_ownerless(student, monkeypatch):
    await student.submit(request(scan()))
    await finish(student)
    change(student, "opaque-scope", age_days=20)
    assert find_unneeded_ocr_tasks(activity_lookup=lambda _sid: None).tasks == {}


@pytest.mark.asyncio
async def test_a_running_task_survives_the_sweep(student):
    student.transport.gate.clear()
    started = observe_calls(student.transport)
    await send("old", scan(), wait=False)
    assert await asyncio.to_thread(started.wait, 10)
    change(student, _scope("old", "doc"), age_days=40)
    try:
        assert remove_unneeded_ocr_tasks(
            now=NOW, activity_lookup=lambda _sid: 0.0
        ) == 0
    finally:
        student.transport.gate.set()
    request_id = attachment_parse_status("old", "doc")["request_id"]
    key = student._key(request_id, _scope("old", "doc"))
    assert await asyncio.to_thread(task_event(student, "_test_work_finished", key).wait, 10)
    status = await refresh_attachment_parse("old", "doc")
    assert status["state"] == "parsed"


@pytest.mark.asyncio
async def test_a_sweep_killed_halfway_is_finished_by_the_next_process(student):
    for index in range(3):
        await send(f"s{index}", scan(256 * 1024))
        change(student, _scope(f"s{index}", "doc"), expires_in_days=-1)
    script = """
import os, sys
from pathlib import Path
from deeptutor.services.ocr import retention
root = Path(sys.argv[1])
keys = [task.key for task in retention.stored_tasks(root)]
connect, seen = retention.open_tasks, []
real = retention._discard
def discard(root, key, **options):
    if seen:
        with connect(root) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM tasks WHERE key=?", (key,))
            os._exit(9)
    seen.append(key)
    return real(root, key, **options)
retention._discard = discard
retention.discard_tasks(root, keys)
"""
    done = subprocess.run([sys.executable, "-c", script, str(student.root)], timeout=60)
    assert done.returncode == 9
    assert len(tasks(student)) == 2
    assert remove_unneeded_ocr_tasks(
        now=NOW, activity_lookup=lambda _sid: NOW
    ) == 2
    with sqlite3.connect(student.root / "tasks.sqlite") as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("SELECT count(*) FROM assets").fetchone()[0] == 0


def earlier_release(root, *, finished: int = 6) -> None:
    """A task file as the previous release wrote it, without returned space."""
    root.mkdir(parents=True)
    with sqlite3.connect(root / "tasks.sqlite") as db:
        db.execute("""CREATE TABLE tasks (key TEXT PRIMARY KEY, scope TEXT NOT NULL,
            fingerprint TEXT NOT NULL, request TEXT NOT NULL, content BLOB NOT NULL,
            prepared BLOB, snapshot TEXT NOT NULL)""")
        db.execute("CREATE TABLE assets (key TEXT, ref TEXT, content BLOB, PRIMARY KEY(key, ref))")
        for index in range(finished):
            at = datetime.fromtimestamp(NOW, timezone.utc) + timedelta(
                days=-1 if index else 3
            )
            db.execute(
                "INSERT INTO tasks VALUES (?, ?, 'f', '{}', ?, NULL, ?)",
                (
                    f"{index:064x}",
                    f"scope-{index}",
                    os.urandom(1024 * 1024),
                    json.dumps({"state": "parsed", "expires_at": at.isoformat()}),
                ),
            )


def test_a_file_from_the_previous_release_is_shortened(student):
    root = student.root
    for path in root.iterdir():
        path.unlink()
    root.rmdir()
    earlier_release(root)
    before = (root / "tasks.sqlite").stat().st_size
    (root / "spend.json.lock").touch()
    stray = root / f"{'a' * 64}.lock"
    stray.touch()
    for path in (stray, root / "spend.json.lock"):
        os.utime(path, (1, 1))

    found = find_unneeded_ocr_tasks(now=NOW)
    assert list(found.tasks.values()) == ["expired"] * 5
    with sqlite3.connect(root / "tasks.sqlite") as db:
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert names == {"tasks", "assets"}  # The preview wrote nothing.

    assert remove_unneeded_ocr_tasks(now=NOW) == 5
    assert (root / "tasks.sqlite").stat().st_size < before / 4
    assert not stray.exists() and (root / "spend.json.lock").exists()
    # The previous release can still write after a rollback.
    with sqlite3.connect(root / "tasks.sqlite") as db:
        db.execute("INSERT INTO tasks VALUES ('k', 's', 'f', '{}', x'00', NULL, '{}')")


def test_a_full_disk_postpones_the_rewrite(student, monkeypatch):
    root = student.root / "old"
    earlier_release(root)
    before = (root / "tasks.sqlite").stat().st_size
    usage = type("Usage", (), {"free": 1024 * 1024 * 1024})
    monkeypatch.setattr(retention.shutil, "disk_usage", lambda _path: usage)
    retention.discard_tasks(root, [f"{index:064x}" for index in range(1, 6)])
    retention.compact(root)
    assert len(retention.stored_tasks(root)) == 1
    assert (root / "tasks.sqlite").stat().st_size == pytest.approx(before, rel=0.05)


@pytest.mark.asyncio
async def test_the_daily_sweep_cleans_every_workspace_away_from_the_event_loop(monkeypatch):
    from deeptutor.services.rag import attachment_cleanup

    async def each(run):
        for user in ("a", "b"):
            await run(user, "")

    threads = []

    def remove():
        threads.append(threading.current_thread())
        if len(threads) == 1:
            raise OSError("one student's disk")

    async def products():
        return 1

    async def take():
        return 0

    monkeypatch.setattr(attachment_cleanup, "_each_workspace", each)
    monkeypatch.setattr(
        "deeptutor.services.rag.attachments.cleanup_inactive_attachment_products", products
    )
    monkeypatch.setattr(attachment_retention, "remove_unneeded_ocr_tasks", remove)
    monkeypatch.setattr(attachment_retention, "take_finished_ocr_results", take)
    assert await attachment_cleanup.cleanup_all_accounts() == 2
    assert len(threads) == 2 and threading.main_thread() not in threads
