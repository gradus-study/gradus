"""OCR queue: locking, recovery, attempts, staging, tickers."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess
import sys
import textwrap
import threading

import pytest

from deeptutor.services.ocr_incremental import queue as queue_mod
from deeptutor.services.ocr_incremental import service
from deeptutor.services.ocr_incremental.queue import IncrementalQueue
from tests._support.clock import SimClock

REPO = Path(__file__).resolve().parents[3]


class Crash(BaseException):
    pass


class Runner:
    def __init__(self, outcome=None):
        self.outcome = outcome
        self.calls = []

    def run_batch(self, files):
        self.calls.append([f.file_id for f in files])
        if hasattr(self, "done"):
            self.done.set()
        if self.outcome:
            return self.outcome(files)
        return {f.file_id: None for f in files}


def pdf(path: Path, tag: str) -> Path:
    path.write_bytes(b"%PDF-1.4 SYNTH " + tag.encode())
    return path


def disk(state: Path) -> dict:
    return json.loads((state / "queue.json").read_text(encoding="utf-8"))


def mk(tmp_path, clock, runner=None, sub="state", **kw):
    return IncrementalQueue(tmp_path / sub, clock=clock, runner=runner or Runner(), **kw)


# -- rule 3: two instances / processes on one directory ------------------------------


def test_two_instances_see_each_others_writes_and_get_distinct_batch_ids(tmp_path):
    clock = SimClock(0)
    a, b = mk(tmp_path, clock), mk(tmp_path, clock)
    a.enqueue("kb", pdf(tmp_path / "1.pdf", "1"))
    clock.set(61)
    b.enqueue("kb", pdf(tmp_path / "2.pdf", "2"))
    assert len(a.list_files("kb")) == 2 and len(b.list_files("kb")) == 2
    batch_ids = {r["batch_id"] for r in disk(tmp_path / "state")["batches"]}
    assert len(batch_ids) == 2
    assert not list((tmp_path / "state").glob("*.tmp"))


def test_concurrent_processes_lose_no_rows(tmp_path):
    code = textwrap.dedent(
        """
        import sys
        from pathlib import Path
        from tests._support.clock import SimClock
        from deeptutor.services.ocr_incremental.queue import IncrementalQueue
        class R:
            def run_batch(self, files): return {}
        state, work = Path(sys.argv[1]), Path(sys.argv[2])
        q = IncrementalQueue(state, clock=SimClock(0), runner=R())
        for i in range(8):
            p = work / f"child{i}.pdf"
            p.write_bytes(b"%PDF-1.4 child" + str(i).encode())
            q.enqueue("kb", p)
        """
    )
    state = tmp_path / "state"
    proc = subprocess.Popen(
        [sys.executable, "-c", code, str(state), str(tmp_path)], cwd=REPO
    )
    q = mk(tmp_path, SimClock(0))
    for i in range(8):
        q.enqueue("kb", pdf(tmp_path / f"parent{i}.pdf", f"p{i}"))
    assert proc.wait(timeout=60) == 0
    assert len(q.list_files("kb")) == 16


def test_ticker_leader_lock_is_exclusive_across_processes(tmp_path, reset_ocr_service):
    (tmp_path / "state").mkdir()
    code = textwrap.dedent(
        """
        import signal, sys
        from pathlib import Path
        from deeptutor.services.ocr_incremental import service
        assert service.try_become_leader(Path(sys.argv[1]))
        print("held", flush=True)
        signal.pause()
        """
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code, str(tmp_path / "state")],
        cwd=REPO,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout.readline().strip() == "held"
        reset_ocr_service()
        assert service.try_become_leader(tmp_path / "state") is False
    finally:
        proc.kill()
        proc.wait()
    assert service.try_become_leader(tmp_path / "state") is True
    reset_ocr_service()


# -- rule 5/6/7: attempts, back-off, dispatch persistence ----------------------------


def _crash_runner():
    def boom(files):
        raise Crash()

    return Runner(outcome=boom)


def test_two_crashed_dispatches_end_in_failed_or_manual_with_backoff(tmp_path):
    clock = SimClock(0)
    q = mk(tmp_path, clock, _crash_runner())
    fid = q.enqueue("kb", pdf(tmp_path / "a.pdf", "a")).file_id
    clock.set(60)
    with pytest.raises(Crash):
        q.tick()
    row = disk(tmp_path / "state")["files"][0]
    assert row["state"] == "ocr_running" and row["attempts"] == 1 and row["dispatched_at"] == 60
    good = Runner()
    q2 = mk(tmp_path, clock, good)  # restart: recovered with a back-off
    assert q2.status(fid).state == "queued" and q2.status(fid).attempts == 1
    assert q2.tick() == []
    clock.set(119.9)
    assert q2.tick() == [] and good.calls == []
    clock.set(120)
    q3 = mk(tmp_path, clock, _crash_runner())
    with pytest.raises(Crash):
        q3.tick()
    assert disk(tmp_path / "state")["files"][0]["attempts"] == 2
    q4 = mk(tmp_path, clock, good)  # second recovery: attempts exhausted
    final = q4.status(fid)
    assert final.state == "failed_or_manual" and "2 times" in (final.error or "")
    clock.set(500)
    assert q4.tick() == [] and good.calls == []  # never auto-redispatched


def test_rows_of_a_live_run_are_not_recovered_by_another_instance(tmp_path):
    clock = SimClock(0)
    seen = {}
    holder = {}

    def outcome(files):
        other = mk(tmp_path, clock, Runner(), sub="state")
        seen["state"] = other.status(files[0].file_id).state
        seen["recovered"] = other.recover()
        return {f.file_id: None for f in files}

    q = mk(tmp_path, clock, Runner(outcome=outcome))
    holder["q"] = q
    fid = q.enqueue("kb", pdf(tmp_path / "a.pdf", "a")).file_id
    clock.set(60)
    q.tick()
    assert seen == {"state": "ocr_running", "recovered": False}
    assert q.status(fid).state == "ingested"


def test_dispatch_save_failure_leaves_rows_queued(tmp_path, monkeypatch):
    clock = SimClock(0)
    runner = Runner()
    q = mk(tmp_path, clock, runner)
    fid = q.enqueue("kb", pdf(tmp_path / "a.pdf", "a")).file_id
    clock.set(60)
    real = q._save

    def flaky(files=None, batches=None):
        if files is not None:
            raise OSError("disk full")
        return real(files, batches)

    monkeypatch.setattr(q, "_save", flaky)
    assert q.tick() == [] and runner.calls == []
    monkeypatch.setattr(q, "_save", real)
    assert q.status(fid).state == "queued" and q.status(fid).attempts == 0
    assert len(q.tick()) == 1 and q.status(fid).state == "ingested"


def test_running_batch_survives_prune_and_missing_batches_are_rebuilt(tmp_path):
    clock = SimClock(0)
    mid = {}

    def outcome(files):
        mid["batches"] = [b["batch_id"] for b in disk(tmp_path / "state")["batches"]]
        return {f.file_id: None for f in files}

    q = mk(tmp_path, clock, Runner(outcome=outcome))
    q.enqueue("kb", pdf(tmp_path / "a.pdf", "a"))
    clock.set(60)
    q.tick()
    assert len(mid["batches"]) == 1  # ocr_running rows keep their batch
    assert disk(tmp_path / "state")["batches"] == []  # finished: pruned
    # A queued row whose batch vanished gets a rebuilt batch.
    q.enqueue("kb", pdf(tmp_path / "b.pdf", "b"))
    data = disk(tmp_path / "state")
    data["batches"] = []
    (tmp_path / "state" / "queue.json").write_text(json.dumps(data), encoding="utf-8")
    runner = Runner()
    q2 = mk(tmp_path, clock, runner)
    clock.set(500)
    assert len(q2.tick()) == 1 and len(runner.calls) == 1


# -- rule 8: staged file ------------------------------------------------------------------


def test_staged_copy_is_verified_and_restored(tmp_path):
    q = mk(tmp_path, SimClock(0))
    src = pdf(tmp_path / "a.pdf", "a")
    row = q.enqueue("kb1", src)
    staged = Path(row.staged_path)
    staged.write_bytes(b"corrupt")
    q.enqueue("kb2", src)
    assert staged.read_bytes() == src.read_bytes()
    staged.unlink()
    q.enqueue("kb3", src)
    assert staged.read_bytes() == src.read_bytes()


# -- rule 10: re-upload ----------------------------------------------------------------


def test_reupload_of_failed_requeues_and_keeps_history_ingested_is_untouched(tmp_path):
    clock = SimClock(0)
    fail = Runner(outcome=lambda files: {f.file_id: "ocr failed" for f in files})
    q = mk(tmp_path, clock, fail)
    src = pdf(tmp_path / "a.pdf", "a")
    fid = q.enqueue("kb", src).file_id
    clock.set(60)
    q.tick()
    assert q.status(fid).state == "failed_or_manual" and q.status(fid).attempts == 1
    again = q.enqueue("kb", src)
    assert again.file_id == fid and again.state == "queued" and again.attempts == 0
    assert [e["error"] for e in again.previous_errors] == ["ocr failed"]
    fail.outcome = None
    clock.set(120)
    q.tick()
    assert q.status(fid).state == "ingested"
    batches_before = disk(tmp_path / "state")["batches"]
    assert q.enqueue("kb", src).state == "ingested"
    assert disk(tmp_path / "state")["batches"] == batches_before


# -- rule 2: two users with the same KB name ---------------------------------------------


def test_two_users_same_kb_name_do_not_share_or_dedupe(tmp_path):
    q = mk(tmp_path, SimClock(0))
    src = pdf(tmp_path / "a.pdf", "same")
    one = q.enqueue("u/1/physics", src, owner="1", kb_ref="physics", base_dir="/b1")
    two = q.enqueue("u/2/physics", src, owner="2", kb_ref="physics", base_dir="/b2")
    admin = q.enqueue("physics", src)
    assert len({one.file_id, two.file_id, admin.file_id}) == 3
    assert [r.file_id for r in q.list_files("u/1/physics")] == [one.file_id]
    assert [r.file_id for r in q.list_files("u/2/physics")] == [two.file_id]
    assert q.status(one.file_id).base_dir == "/b1" and q.status(two.file_id).owner == "2"


def _users_app(tmp_path, monkeypatch, current):
    from types import SimpleNamespace

    from fastapi import FastAPI

    from deeptutor.access import account as context
    from deeptutor.access import knowledge as knowledge_access
    from deeptutor.api.routers import knowledge as kb_router
    from deeptutor.api.routers import ocr_queue as router_mod
    from deeptutor.multi_user.models import KnowledgeResource

    q = mk(tmp_path, SimClock(0))
    monkeypatch.setattr(kb_router, "_overridden_kb_manager", lambda: None)
    monkeypatch.setattr(router_mod, "get_incremental_queue", lambda: q)
    monkeypatch.setattr(context, "get_current_user", lambda: current["user"])

    def fake_resolve(ref, require_write=False):
        user = current["user"]
        return KnowledgeResource(
            id=f"user:kb:{ref}",
            name=ref,
            base_dir=Path(current.get("base") or Path("/kb") / user.id),
            source="admin" if user.id == "admin" else "user",
        )

    monkeypatch.setattr(knowledge_access, "resolve_kb", fake_resolve)
    app = FastAPI()
    app.include_router(router_mod.router)
    return q, app, SimpleNamespace


def test_status_routes_are_scoped_per_user(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    current = {"user": None}
    from types import SimpleNamespace

    from deeptutor.api.routers.ocr_queue import resolve_queue_scope

    q, app, _ = _users_app(tmp_path, monkeypatch, current)
    src = pdf(tmp_path / "a.pdf", "same")
    ids = []
    for uid in ("1", "2"):
        current["user"] = SimpleNamespace(id=uid)
        scope = resolve_queue_scope("physics")
        ids.append(q.enqueue(scope.key, src, base_dir=scope.base_dir, owner=scope.owner).file_id)
    f1, f2 = ids
    client = TestClient(app)
    current["user"] = SimpleNamespace(id="1")
    listed = client.get("/knowledge-bases/physics/ocr-queue").json()["files"]
    assert [r["file_id"] for r in listed] == [f1]
    assert client.get(f"/knowledge-bases/physics/ocr-queue/{f2}").status_code == 404
    current["user"] = SimpleNamespace(id="2")
    listed = client.get("/knowledge-bases/physics/ocr-queue").json()["files"]
    assert [r["file_id"] for r in listed] == [f2]
    assert client.get(f"/knowledge-bases/physics/ocr-queue/{f1}").status_code == 404


def test_same_user_account_and_workspace_kbs_do_not_collide(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from deeptutor.api.routers.ocr_queue import resolve_queue_scope

    current = {"user": SimpleNamespace(id="7"), "base": "/data/u7/knowledge_bases"}
    q, app, _ = _users_app(tmp_path, monkeypatch, current)
    src = pdf(tmp_path / "a.pdf", "same")
    ids = {}
    for label, base in (("account", "/data/u7/knowledge_bases"), ("w1", "/data/ws/W1/knowledge_bases")):
        current["base"] = base
        scope = resolve_queue_scope("physics")
        row = q.enqueue(scope.key, src, base_dir=scope.base_dir, owner=scope.owner, kb_ref="physics")
        ids[label] = row.file_id
        assert row.base_dir == base
    assert ids["account"] != ids["w1"] and len(q.list_files()) == 2
    client = TestClient(app)
    for label, base in (("account", "/data/u7/knowledge_bases"), ("w1", "/data/ws/W1/knowledge_bases")):
        other = "w1" if label == "account" else "account"
        current["base"] = base
        listed = client.get("/knowledge-bases/physics/ocr-queue").json()["files"]
        assert [r["file_id"] for r in listed] == [ids[label]]
        assert client.get(f"/knowledge-bases/physics/ocr-queue/{ids[other]}").status_code == 404


def test_admin_account_level_kb_keeps_the_bare_name(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from deeptutor.access import knowledge as knowledge_access
    from deeptutor.api.routers.ocr_queue import resolve_queue_scope

    admin_base = tmp_path / "admin_kbs"
    current = {"user": SimpleNamespace(id="admin"), "base": str(admin_base)}
    _users_app(tmp_path, monkeypatch, current)
    # ocr_queue keeps its privileged import of the multi_user implementation.
    monkeypatch.setattr(
        "deeptutor.multi_user.knowledge_access.admin_kb_base_dir", lambda: admin_base
    )
    assert resolve_queue_scope("physics").key == "physics"
    current["base"] = str(tmp_path / "admin_workspace_kbs")  # admin inside a workspace
    assert resolve_queue_scope("physics").key != "physics"


# -- rule 4: ticker dispatches recovered rows without a new upload ---------------------


def test_ticker_loop_dispatches_recovered_rows_after_restart(tmp_path, reset_ocr_service):
    state = tmp_path / "state"
    clock = SimClock(0)
    q0 = IncrementalQueue(state, clock=clock, runner=_crash_runner(), window_s=0.1)
    fid = q0.enqueue("kb", pdf(tmp_path / "a.pdf", "a")).file_id
    clock.set(0.2)
    with pytest.raises(Crash):
        q0.tick()
    runner = Runner()
    q1 = IncrementalQueue(state, clock=clock, runner=runner, window_s=0.1)
    clock.set(1)
    completed = threading.Event()
    real_run = q1._run

    def run(batch_id, snapshot):
        result = real_run(batch_id, snapshot)
        completed.set()
        return result

    q1._run = run

    async def drive():
        task = asyncio.get_running_loop().create_task(service._tick_loop(q1))
        try:
            await asyncio.wait_for(asyncio.to_thread(completed.wait, 2), timeout=3)
            return q1.status(fid).state
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    try:
        assert asyncio.run(drive()) == "ingested"
    finally:
        reset_ocr_service()
    assert len(runner.calls) == 1


def test_app_lifespan_starts_the_ticker():
    source = (REPO / "deeptutor" / "api" / "main.py").read_text(encoding="utf-8")
    assert "ocr_incremental_service.ensure_ticker()" in source
    assert queue_mod.MAX_ATTEMPTS == 2
