# Modified by the Gradus project, 2026.
"""CronService: scheduling math, persistence, scheduler loop, owner scoping."""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
import sys
import time
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.usefixtures("explicit_account")
from deeptutor.services.cron import repository as cron_repository
from deeptutor.services.cron import service as cron_module
from deeptutor.services.cron.service import (
    CronOwner,
    CronSchedule,
    CronService,
    compute_next_run,
    validate_schedule,
)


def _now_ms() -> int:
    return 1_700_000_000_000


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    now = [_now_ms()]
    monkeypatch.setattr(cron_module, "_now_ms", lambda: now[0])
    return now


def _chat_owner(user_id: str = "test-admin") -> CronOwner:
    return CronOwner(kind="chat", user_id=user_id, session_id="s1")


def test_cron_repository_does_not_bind_fcntl_at_import() -> None:
    assert "fcntl" not in cron_repository.__dict__


def test_cron_repository_uses_msvcrt_locking_on_windows(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[int, int]] = []
    fake_msvcrt = SimpleNamespace(
        LK_LOCK=1,
        LK_UNLCK=2,
        locking=lambda _fileno, mode, length: calls.append((mode, length)),
    )
    monkeypatch.setattr(cron_repository, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)

    repository = cron_repository.SQLiteCronRepository(tmp_path / "jobs.sqlite3")

    assert repository.revision() == 0
    assert calls == [
        (fake_msvcrt.LK_LOCK, 1),
        (fake_msvcrt.LK_UNLCK, 1),
        (fake_msvcrt.LK_LOCK, 1),
        (fake_msvcrt.LK_UNLCK, 1),
    ]
    assert repository._migration_lock_path.read_bytes() == b"\0"


class TestComputeNextRun:
    def test_at_future_and_expired(self):
        now = _now_ms()
        assert compute_next_run(CronSchedule(kind="at", at_ms=now + 5000), now) == now + 5000
        assert compute_next_run(CronSchedule(kind="at", at_ms=now - 5000), now) is None

    def test_every(self):
        now = _now_ms()
        assert compute_next_run(CronSchedule(kind="every", every_seconds=60), now) == now + 60_000
        assert compute_next_run(CronSchedule(kind="every", every_seconds=0), now) is None

    def test_cron_expression(self):
        pytest.importorskip("croniter")
        now = _now_ms()
        result = compute_next_run(CronSchedule(kind="cron", expr="0 9 * * *"), now)
        assert result is not None and result > now

    @pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs time.tzset (POSIX)")
    @pytest.mark.parametrize(
        ("now", "expected"),
        [
            # US DST starts Sun 2026-03-08 and ends Sun 2026-11-01.
            ((2026, 3, 7, 10, 0), (2026, 3, 8, 9, 0)),
            ((2026, 10, 31, 10, 0), (2026, 11, 1, 9, 0)),
        ],
    )
    def test_cron_without_tz_keeps_local_wall_clock_across_dst(
        self, monkeypatch: pytest.MonkeyPatch, now, expected
    ):
        pytest.importorskip("croniter")
        monkeypatch.setenv("TZ", "EST5EDT,M3.2.0,M11.1.0")
        time.tzset()
        try:
            now_ms = int(datetime(*now).timestamp() * 1000)
            result = compute_next_run(CronSchedule(kind="cron", expr="0 9 * * *"), now_ms)
            assert result is not None
            assert datetime.fromtimestamp(result / 1000) == datetime(*expected)
        finally:
            monkeypatch.undo()
            time.tzset()

    def test_bad_cron_expression_raises(self):
        pytest.importorskip("croniter")
        with pytest.raises(ValueError):
            compute_next_run(CronSchedule(kind="cron", expr="not a cron"), _now_ms())


class TestValidateSchedule:
    def test_rejects_past_at(self):
        with pytest.raises(ValueError):
            validate_schedule(CronSchedule(kind="at", at_ms=_now_ms() - 1000))

    def test_rejects_tiny_interval(self):
        with pytest.raises(ValueError):
            validate_schedule(CronSchedule(kind="every", every_seconds=5))

    def test_rejects_unknown_tz(self):
        pytest.importorskip("croniter")
        with pytest.raises(ValueError):
            validate_schedule(CronSchedule(kind="cron", expr="0 9 * * *", tz="Mars/Olympus"))


class TestJobManagement:
    def test_add_list_cancel_persist(self, tmp_path):
        store = tmp_path / "jobs.json"
        service = CronService(store_path=store)
        job = service.add_job(
            name="reminder",
            message="say hi",
            schedule=CronSchedule(kind="every", every_seconds=60),
            owner=_chat_owner(),
        )
        assert store.exists()

        # A fresh instance sees the persisted job.
        service2 = CronService(store_path=store)
        jobs = service2.list_jobs(owner_key="chat:test-admin")
        assert [j.id for j in jobs] == [job.id]
        assert jobs[0].state.next_run_at_ms is not None

        assert service2.cancel_job(job.id, owner_key="chat:test-admin") is True
        assert CronService(store_path=store).list_jobs() == []

    def test_owner_scoping(self, tmp_path, make_user):
        service = CronService(store_path=tmp_path / "jobs.json")
        chat_job = service.add_job(
            name="a",
            message="x",
            schedule=CronSchedule(kind="every", every_seconds=60),
            owner=_chat_owner(),
        )
        from deeptutor.access.account import account_context
        make_user("other-user")
        with account_context("other-user"):
            other_job = service.add_job(
                name="b",
                message="y",
                schedule=CronSchedule(kind="every", every_seconds=60),
                owner=CronOwner(kind="chat", user_id="other-user", session_id="other-session"),
            )
        assert [j.id for j in service.list_jobs(owner_key="chat:other-user")] == [other_job.id]
        # Cancelling with the wrong owner is refused.
        assert service.cancel_job(chat_job.id, owner_key="chat:other-user") is False
        assert service.remove_owner_jobs("chat:other-user") == 1
        assert [j.id for j in service.list_jobs()] == [chat_job.id]

    def test_one_shot_defaults_to_delete_after_run(self, tmp_path):
        service = CronService(store_path=tmp_path / "jobs.json")
        job = service.add_job(
            name="once",
            message="x",
            schedule=CronSchedule(kind="at", at_ms=_now_ms() + 60_000),
            owner=_chat_owner(),
        )
        assert job.delete_after_run is True

    def test_corrupt_store_is_preserved_not_wiped(self, tmp_path):
        store = tmp_path / "jobs.json"
        store.write_text("{not json", encoding="utf-8")
        service = CronService(store_path=store)
        assert service.list_jobs() == []
        # The corrupt original was moved aside, not overwritten.
        assert any(p.name.startswith("jobs") and "corrupt" in p.name for p in tmp_path.iterdir())

    def test_two_service_instances_observe_each_others_changes(self, tmp_path):
        store = tmp_path / "jobs.sqlite3"
        first = CronService(store_path=store)
        second = CronService(store_path=store)
        one = first.add_job(
            name="one",
            message="first",
            schedule=CronSchedule(kind="every", every_seconds=60),
            owner=_chat_owner(),
        )
        two = second.add_job(
            name="two",
            message="second",
            schedule=CronSchedule(kind="every", every_seconds=60),
            owner=_chat_owner(),
        )

        assert {job.id for job in first.list_jobs()} == {one.id, two.id}
        assert first.cancel_job(two.id) is True
        assert [job.id for job in second.list_jobs()] == [one.id]
        assert store.read_bytes().startswith(b"SQLite format 3\x00")

    def test_legacy_json_is_migrated_once_and_archived(self, tmp_path):
        legacy = tmp_path / "jobs.json"
        database = tmp_path / "jobs.sqlite3"
        future = _now_ms() + 60_000
        legacy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "jobs": [
                        {
                            "id": "legacy-job",
                            "name": "legacy",
                            "message": "remember",
                            "schedule": {"kind": "at", "at_ms": future},
                            "owner": {
                                "kind": "chat",
                                "user_id": "test-admin",
                                "session_id": "s1",
                            },
                            "enabled": True,
                            "delete_after_run": True,
                            "created_at_ms": _now_ms(),
                            "state": {"next_run_at_ms": future, "run_history": []},
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        service = CronService(store_path=database, legacy_store_path=legacy)
        assert [job.id for job in service.list_jobs()] == ["legacy-job"]
        assert not legacy.exists()
        assert len(list(tmp_path.glob("jobs.legacy-*.json"))) == 1
        assert [job.id for job in CronService(store_path=database).list_jobs()] == ["legacy-job"]


class TestSchedulerLoop:
    @pytest.mark.asyncio
    async def test_retired_owner_jobs_survive_start_and_chat_changes(self, tmp_path):
        fired = []

        async def on_job(job):
            fired.append(job.id)
            return "ok", None

        service = CronService(store_path=tmp_path / "jobs.sqlite3", on_job=on_job)
        legacy = {
            "id": "legacy-partner-job",
            "owner": {"kind": "partner", "partner_id": "p1"},
            "schedule": {"kind": "at", "at_ms": 1},
            "state": {"next_run_at_ms": 1},
        }
        service.repository.upsert(legacy)
        job = service.add_job(
            name="chat",
            message="keep scheduling chat",
            schedule=CronSchedule(kind="every", every_seconds=60),
            owner=_chat_owner(),
        )
        await service.start()
        try:
            assert [item.id for item in service.list_jobs()] == [job.id]
            job.state.next_run_at_ms = 1
            await service._tick()
        finally:
            await service.stop()
        assert fired == [job.id]
        assert service.remove_owner_jobs("chat:test-admin") == 1
        service.reload()
        assert service.list_jobs() == []
        assert service.repository.list_payloads() == [legacy]

    @pytest.mark.asyncio
    async def test_due_job_fires_and_one_shot_is_removed(self, tmp_path, clock):
        fired: list[str] = []
        fired_event = asyncio.Event()

        async def on_job(job):
            fired.append(job.id)
            fired_event.set()
            return "ok", None

        service = CronService(store_path=tmp_path / "jobs.json", on_job=on_job)
        job = service.add_job(
            name="soon",
            message="x",
            schedule=CronSchedule(kind="at", at_ms=_now_ms() + 150),
            owner=_chat_owner(),
        )
        await service.start()
        try:
            clock[0] += 150
            service._wake.set()
            await asyncio.wait_for(fired_event.wait(), timeout=5)
        finally:
            await service.stop()
        assert fired == [job.id]
        assert service.get_job(job.id) is None  # one-shot removed after run

    @pytest.mark.asyncio
    async def test_failed_run_records_error(self, tmp_path):
        async def on_job(job):
            raise RuntimeError("boom")

        service = CronService(store_path=tmp_path / "jobs.json", on_job=on_job)
        service.add_job(
            name="failing",
            message="x",
            schedule=CronSchedule(kind="every", every_seconds=3600),
            owner=_chat_owner(),
        )
        # Force the job due immediately, then run one tick directly.
        job = service.list_jobs()[0]
        job.state.next_run_at_ms = _now_ms() - 10
        await service._tick()
        refreshed = service.get_job(job.id)
        assert refreshed is not None  # repeating job survives a failure
        assert refreshed.state.last_status == "error"
        assert "boom" in (refreshed.state.last_error or "")
        assert refreshed.state.next_run_at_ms is not None
