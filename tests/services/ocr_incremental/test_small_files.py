# MIT-licensed project file (not derived from DeepTutor sources).
"""Few pages go to the cloud engines first and are not collected for a minute.

The queue, the runner and the cloud engines are real; only what would leave the machine is not.
"""

from __future__ import annotations

import json
from pathlib import Path
import time

import pikepdf
import pytest

from deeptutor.services.ocr_incremental import config, service
from deeptutor.services.ocr_incremental import engines as eng
from deeptutor.services.ocr_incremental.clock import SimClock
from deeptutor.services.ocr_incremental.queue import BatchInterrupted, IncrementalQueue
from deeptutor.services.ocr_incremental.runner import IncrementalBatchRunner
from deeptutor.services.ocr_incremental.spend import SpendLedger
from deeptutor.services.ocr_incremental.split import page_count
from tests.services.ocr_incremental.test_incremental_runner import noop_steps

LIMIT = 4


def scan(path: Path, pages: int, width: int = 200) -> Path:
    with pikepdf.Pdf.new() as document:
        for _ in range(pages):
            document.add_blank_page(page_size=(width, 200))
        document.save(path, deterministic_id=True)
    return path


def record(page: int) -> dict:
    text = {"category": "text", "content": f"SYNTH {page}", "bbox": [0, 0, 500, 500]}
    return {"page_index": page, "source": "ocr", "elements": [text]}


class Cloud:
    """The network side of one cloud engine; its jobs live on when the caller does not."""

    resumable = True

    def __init__(self, order: list) -> None:
        self.order, self.status, self.unread = order, "ok", set()
        #: Called while the job runs.
        self.running = lambda: None
        self.stop = None

    def convert(self, pdf_path, *, token, engine, resume=None, on_job_id=None):
        pages = page_count(pdf_path)
        self.order.append((engine, pages, resume) if resume else (engine, pages))
        if not resume:
            on_job_id(f"job-{engine}")
        self.running()
        if self.stop is not None and self.stop():
            return eng.CloudResult("error", None, "RuntimeError: stopped")
        if self.status != "ok":
            return eng.CloudResult(self.status, None, self.status)
        read = [p for p in range(pages) if p not in self.unread]
        payload = {"meta": {}, "response": {}}
        return eng.CloudResult("ok", [(p, record(p), {**payload, "engine": engine}) for p in read], None)


class Own:
    """The own service, which takes several documents in one paid run."""

    name = eng.OVIS

    def __init__(self, order: list) -> None:
        self.order = order

    def run_many(self, documents, _out_dir):
        self.order.append((self.name, *[len(pages) for _pdf, pages in documents]))
        return [self._read(pages) for _pdf, pages in documents]

    def run(self, _pdf, page_map, _out_dir):
        self.order.append((self.name, len(page_map)))
        return self._read(page_map)

    def _read(self, page_map):
        pages, archive = {}, {}
        for page in page_map:
            path = eng.vendor_relpath(page, self.name)
            archive[path] = payload = {"engine": self.name, "meta": {}, "response": {}}
            row = {**record(page), "engine": self.name, "vendor_raw": path}
            pages[page] = eng.PageOutcome(page, self.name, "ok", row, payload, {}, None)
        return eng.EngineResult(self.name, "ok", pages, [], None, None, archive)


class Library:
    def __init__(self, root: Path) -> None:
        self.root, self.order = root, []
        self.stopping = False
        self.clock = SimClock(100)
        self.mineru, self.paddle = Cloud(self.order), Cloud(self.order)
        self.ledger = SpendLedger(root / "spend.json", clock=self.clock)
        chain = [
            Own(self.order),
            eng.mineru_engine(self.mineru, ledger=self.ledger),
            eng.SubstituteEngine(
                eng.paddle_engine(self.paddle, ledger=self.ledger),
                after=eng.MINERU,
                on=("auth_failed", "unavailable"),
            ),
            eng.ManualEngine(),
        ]
        runner = IncrementalBatchRunner(
            chain,
            kb_base=root / "kbs",
            work_root=root / "work",
            steps=noop_steps(),
            small_max_pages=LIMIT,
            stop=lambda: self.stopping,
        )
        self.queue = IncrementalQueue(
            root / "state", clock=self.clock, runner=runner, small_max_pages=LIMIT
        )

    def add(self, name: str, pages: int, kb: str = "kb"):
        # The width makes files with equal page counts different.
        width = 200 + sum(map(ord, name))
        return self.queue.enqueue(kb, scan(self.root / f"{name}.pdf", pages, width))

    def states(self) -> dict[str, str]:
        return {row.name: row.state for row in self.queue.list_files()}

    def rebuild(self, *files: tuple[str, int]) -> None:
        """What an index rebuild queues."""
        items = [
            (scan(self.root / f"{name}.pdf", pages, 200 + sum(map(ord, name))), None, None)
            for name, pages in files
        ]
        self.queue.enqueue_many("kb", items, rebuild=True)


@pytest.fixture
def library(tmp_path, monkeypatch) -> Library:
    for name in ("MINERU_API_KEY", "PADDLE_OCR_TOKEN"):
        monkeypatch.setenv(name, "not-a-real-key")
    return Library(tmp_path)


def test_a_small_file_goes_to_the_cloud_at_once_and_a_large_one_is_collected(library):
    library.add("large", LIMIT + 1)
    library.add("small", LIMIT)
    assert library.queue.next_due_at() == 100
    library.queue.tick()
    assert library.order == [(eng.MINERU, LIMIT)]
    assert library.states() == {"large.pdf": "queued", "small.pdf": "ingested"}
    library.clock.advance(59)
    assert library.queue.tick() == []
    library.clock.advance(1)
    library.queue.tick()
    assert library.order[1:] == [(eng.OVIS, LIMIT + 1)]
    assert set(library.states().values()) == {"ingested"}
    # The cloud call is on record although its price is unknown.
    (row,) = library.ledger.entries()
    assert (row["engine"], row["pages"], row["status"], row["actual_usd"]) == (
        eng.MINERU,
        LIMIT,
        "ok",
        None,
    )


@pytest.mark.parametrize("failure", ["error", "auth_failed"])
def test_a_small_file_falls_back_to_the_second_cloud_and_then_to_the_own_service(library, failure):
    library.mineru.status = failure
    library.paddle.unread = {1}
    library.add("small", 3)
    library.queue.tick()
    # Every engine gets only what is still open.
    assert library.order == [(eng.MINERU, 3), (eng.PADDLE, 3), (eng.OVIS, 1)]
    assert library.states() == {"small.pdf": "ingested"}


def test_a_large_file_keeps_the_configured_rule_for_the_second_cloud(library):
    chain = library.queue._runner.engines
    assert eng.route_by_size(chain, LIMIT + 1, LIMIT) == chain
    names = [engine.name for engine in eng.route_by_size(chain, LIMIT, LIMIT)]
    assert names == [eng.MINERU, eng.PADDLE, eng.OVIS, eng.MANUAL]
    # Without a cloud engine there is nothing to prefer.
    own = [chain[0], chain[-1]]
    assert eng.route_by_size(own, 1, LIMIT) == own


def test_large_files_still_share_one_run_and_a_small_one_beside_them_does_not_join(library):
    for name, pages in (("a", 5), ("b", 6), ("small", 2)):
        library.add(name, pages)
    library.clock.advance(60)
    library.queue.tick()
    # The small file does not wait for the large ones either.
    assert library.order == [(eng.MINERU, 2), (eng.OVIS, 5, 6)]


def test_the_same_small_file_is_recognized_once(library):
    library.add("small", 2)
    library.add("small", 2)
    library.queue.tick()
    library.add("small", 2)
    library.add("small", 2, kb="other")
    library.queue.tick()
    assert library.order == [(eng.MINERU, 2)]
    assert [row.state for row in library.queue.list_files()] == ["ingested", "ingested"]


def test_a_failed_small_file_is_retried_at_once(library, monkeypatch):
    row = library.add("small", 2)
    run = library.queue._runner.run_batch
    monkeypatch.setattr(library.queue._runner, "run_batch", lambda files: {row.file_id: "down"})
    library.queue.tick()
    assert library.states() == {"small.pdf": "failed_or_manual"}
    monkeypatch.setattr(library.queue._runner, "run_batch", run)
    library.queue.retry(row.file_id)
    library.queue.tick()
    assert library.states() == {"small.pdf": "ingested"}


def test_a_small_file_interrupted_by_a_crash_waits_like_any_other(library, monkeypatch):
    library.add("small", 2)
    monkeypatch.setattr(
        library.queue._runner, "run_batch", lambda files: (_ for _ in ()).throw(SystemExit)
    )
    with pytest.raises(SystemExit):
        library.queue.tick()
    assert library.queue.tick() == []
    assert library.states() == {"small.pdf": "queued"}
    assert library.queue.next_due_at() == 160


def stop(library) -> None:
    library.stopping = True


def die(_library) -> None:
    raise SystemExit


@pytest.mark.parametrize("ends", [stop, die])
@pytest.mark.parametrize("engine", ["mineru", "paddle"])
def test_a_restart_keeps_what_the_clouds_did(library, ends, engine):
    """The page MinerU could not read is with Paddle, or the whole file still with MinerU."""
    library.mineru.unread = {1}
    cloud = getattr(library, engine)
    cloud.stop = lambda: library.stopping
    cloud.running = lambda: ends(library)
    library.add("small", 3)
    if ends is die:
        with pytest.raises(SystemExit):
            library.queue.tick()
    else:
        library.queue.tick()
    assert library.states() == {"small.pdf": "queued"} or ends is die

    library.stopping, cloud.running = False, lambda: None
    library.queue.recover()
    library.clock.advance(60)
    library.queue.tick()
    assert library.states() == {"small.pdf": "ingested"}
    if engine == "mineru":
        assert library.order == [
            (eng.MINERU, 3),
            (eng.MINERU, 3, f"job-{eng.MINERU}"),
            (eng.PADDLE, 1),
        ]
    else:
        assert library.order == [
            (eng.MINERU, 3),
            (eng.PADDLE, 1),
            (eng.PADDLE, 1, f"job-{eng.PADDLE}"),
        ]
    spent = [(row["engine"], row["pages"], row["status"]) for row in library.ledger.entries()]
    assert spent == [(eng.MINERU, 3, "ok"), (eng.PADDLE, 1, "ok")]


def test_a_retry_after_a_failure_asks_the_clouds_again(library, monkeypatch):
    monkeypatch.setattr(Own, "run", lambda self, _pdf, pages, _out: self.nothing(pages))
    monkeypatch.setattr(
        Own,
        "nothing",
        lambda self, pages: eng.EngineResult(self.name, "error", {}, pages, None, "down", {}),
        raising=False,
    )
    library.mineru.status = library.paddle.status = "error"
    library.add("small", 1)
    library.queue.tick()
    (row,) = library.queue.list_files()
    assert row.has_gaps
    library.mineru.status = "ok"
    library.add("small", 1, kb="other")
    library.queue.tick()
    assert [row.has_gaps for row in library.queue.list_files()] == [True, False]
    assert library.order == [(eng.MINERU, 1), (eng.PADDLE, 1), (eng.MINERU, 1)]


def test_interrupted_calls_nobody_took_up_are_removed(library):
    calls = library.queue._runner._cloud_calls("a" * 64)
    calls.begin(eng.MINERU, "digest")
    library.queue._runner.cleanup_work()
    assert len(calls.entry_ids()) == 1
    library.queue._runner.cleanup_work(now=2_000_000_000 + 8 * 86400)
    assert calls.entry_ids() == []


def test_a_file_just_sent_waits_for_one_file_of_a_rebuild_at_most(library):
    library.rebuild(*[(f"old{n}", 1) for n in range(5)])
    assert library.queue.next_due_at() == 160
    library.clock.advance(60)

    def send() -> None:
        library.mineru.running = lambda: None
        library.add("new", 2)

    library.mineru.running = send
    library.queue.tick()
    assert [call[1] for call in library.order] == [1, 2, 1, 1, 1, 1]
    assert set(library.states().values()) == {"ingested"}


def test_a_large_file_just_sent_goes_before_the_files_of_a_rebuild(library):
    library.rebuild(("old", 1), ("old-large", LIMIT + 1))
    library.clock.advance(30)
    library.add("large", LIMIT + 2)
    library.clock.advance(60)
    library.queue.tick()
    assert library.order == [(eng.OVIS, LIMIT + 2), (eng.MINERU, 1), (eng.OVIS, LIMIT + 1)]


def test_a_collected_batch_is_not_put_off_for_ever(library):
    library.add("large", LIMIT + 1)
    library.clock.advance(60 + 599)
    library.add("a", 1)
    library.queue._run = lambda batch, files: names.append([file.name for file in files])
    names: list[list[str]] = []
    library.queue.tick(stop=lambda: len(names) == 1)
    assert names == [["a.pdf"]]
    library.add("b", 1)
    library.clock.advance(1)
    library.queue.tick(stop=lambda: len(names) == 3)
    assert names[1:] == [["large.pdf"], ["b.pdf"]]


def test_overdue_large_batches_take_turns_with_files_just_sent(library):
    for name in ("large1", "large2", "large3"):
        library.add(name, LIMIT + 1)
        library.clock.advance(60)
    library.clock.advance(600)
    names: list[str] = []

    def run(_batch, files) -> None:
        names.extend(file.name for file in files)
        library.add(f"small{len(names)}", 1)  # Somebody keeps sending small files.

    library.queue._run = run
    library.add("small0", 1)
    library.queue.tick(stop=lambda: len(names) >= 9)
    assert [name for name in names if name.startswith("large")] == [
        "large1.pdf", "large2.pdf", "large3.pdf"
    ]
    large = [index for index, name in enumerate(names) if name.startswith("large")]
    assert large[0] == 0 and all(b - a > 1 for a, b in zip(large, large[1:], strict=False))


@pytest.mark.parametrize("ends", [stop, die])
def test_a_rebuild_that_was_interrupted_still_goes_last(library, ends):
    library.rebuild(("old", 1), ("old2", 1))
    library.clock.advance(60)
    library.mineru.stop = lambda: library.stopping
    library.mineru.running = lambda: ends(library)
    if ends is die:
        with pytest.raises(SystemExit):
            library.queue.tick()
    else:
        library.queue.tick()
    library.stopping, library.mineru.running = False, lambda: None
    library.queue.recover()
    library.clock.advance(60)
    library.add("large", LIMIT + 1)
    library.clock.advance(60)
    library.order.clear()
    library.queue.tick()
    assert library.order[0] == (eng.OVIS, LIMIT + 1)
    assert set(library.states().values()) == {"ingested"}


def test_a_file_of_a_rebuild_that_is_sent_while_it_is_read_no_longer_goes_last(library):
    library.rebuild(("old", 1), ("same", 1))
    library.clock.advance(60)
    source = library.root / "same.pdf"

    def run(files) -> dict:
        if files[0].name == "same.pdf":
            library.queue.enqueue_many("kb", [(source, None, None)], in_library=True)
        raise BatchInterrupted({})

    library.queue._runner.run_batch = run
    library.queue.tick()
    kinds = {b["batch_id"]: b.get("kind") for b in library.queue._batches}
    assert {r.name: kinds[r.batch_id] for r in library.queue.list_files()} == {
        "old.pdf": "rebuild_one",
        "same.pdf": None,
    }


def test_a_file_of_a_rebuild_that_is_sent_again_moves_ahead(library):
    library.rebuild(("old", 1), ("same", 2))
    library.add("same", 2)
    library.queue.tick()
    assert library.order == [(eng.MINERU, 2)]


def test_a_file_whose_pages_cannot_be_counted_is_queued_as_before(library):
    broken = library.root / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4 not a document")
    library.queue.enqueue("kb", broken)
    assert library.queue.next_due_at() == 160


def test_the_limit_is_a_setting(tmp_path, monkeypatch):
    path = tmp_path / "ocr_incremental.json"
    monkeypatch.setenv(config.ENV_FILE, str(path))
    assert config.small_file_max_pages() == 60
    path.write_text("{}")
    assert config.load_settings().small_file_max_pages == 60
    path.write_text(json.dumps({"small_file_max_pages": 12}))
    assert config.small_file_max_pages() == 12
    monkeypatch.setattr(service, "_queue", None)
    monkeypatch.setattr(service, "default_state_dir", lambda: tmp_path / "state")
    assert service.get_queue()._small_max_pages == 12
    for wrong in (-1, "60", True, None):
        path.write_text(json.dumps({"small_file_max_pages": wrong}))
        with pytest.raises(ValueError, match="small_file_max_pages"):
            config.load_settings()
        assert config.small_file_max_pages() == 60
