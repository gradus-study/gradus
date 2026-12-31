"""A newly imported book gets a main discipline (one of seven) and a free-text fine label."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import concurrent.futures
import json
import threading

import pytest

from deeptutor.knowledge.document_registry import document_id_for_path
from deeptutor.learning.course_models import CourseVocabulary
from deeptutor.services.ocr_incremental import ingest
from deeptutor.services.ocr_incremental.discipline_label import DisciplineLabeler
from deeptutor.services.ocr_incremental.runner import IncrementalBatchRunner
from deeptutor.services.ocr_incremental.steps import ProductionSteps
from tests._support.document_metadata import write_document_metadata
from tests.services.ocr_incremental.test_replacement_and_retries import (
    FakeEngine,
    eng,
    job_for,
    kb,
    make_pdf,
    noop_steps,
    qfile,
    runner_mod,
    sha,
)


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ('{"main": "math", "fine": "Linear Algebra"}', ("math", "linear_algebra")),
        (
            'Sure: {"main": "Mathematics", "fine": "analysis"}',
            ("math", "analysis"),
        ),  # alias via the course matcher
        ('{"main": "other", "fine": "economics"}', ("other", "economics")),
        ('{"main": "medical", "fine": ""}', ("medical", "")),
        ('{"main": "astrology", "fine": "stars"}', ("", "")),  # not one of the seven: stays empty
        ('{"main": 3}', ("", "")),
        ("not json", ("", "")),
        ("", ("", "")),
        ('["math"]', ("", "")),
    ],
)
def test_the_main_discipline_is_one_of_the_seven_or_empty(reply, expected):
    assert DisciplineLabeler.parse_reply(reply) == expected
    main, _fine = DisciplineLabeler.parse_reply(reply)
    assert main == "" or main in CourseVocabulary.DISCIPLINES


def test_fine_label_is_short_free_text_without_spaces():
    main, fine = DisciplineLabeler.parse_reply(
        json.dumps({"main": "engineering", "fine": "Digital Signal Processing " * 5})
    )
    assert main == "engineering" and len(fine) <= 40 and " " not in fine


def test_labeler_failure_leaves_the_book_unlabelled(tmp_path):
    def boom(_prompt):
        raise RuntimeError("model down")

    assert DisciplineLabeler(boom).label("a.pdf", "kb1", tmp_path / "missing.json") == ("", "")
    assert DisciplineLabeler(lambda _p: '{"main": "cs", "fine": "os"}').label(
        "a.pdf", "kb1", tmp_path / "x"
    ) == ("cs", "os")


def test_prompt_carries_the_file_name_and_front_matter_only(tmp_path):
    pages = tmp_path / "ocr_pages.json"
    pages.write_text(
        json.dumps(
            {
                "pages": [
                    {"elements": [{"text": "Signals and Systems"}, {"text": "Contents"}]},
                    {"elements": []},
                ]
            }
        ),
        encoding="utf-8",
    )
    text = DisciplineLabeler.front_text(pages)
    assert "Signals and Systems" in text and len(text) <= 1200
    prompt = DisciplineLabeler.build_prompt("dsp.pdf", "kb1", text)
    assert "dsp" in prompt and "Signals and Systems" in prompt and "math, cs, engineering" in prompt
    assert DisciplineLabeler.front_text(tmp_path / "nope.json") == ""


def test_runner_label_uses_the_labeler_and_never_raises(tmp_path):
    runner = IncrementalBatchRunner.__new__(IncrementalBatchRunner)
    runner.discipline_labeler = None
    assert runner._label("a.pdf", "kb1", tmp_path, "x") == (
        "",
        "",
    )  # no labeler: the old empty label
    runner.discipline_labeler = DisciplineLabeler(
        lambda _p: '{"main": "physics", "fine": "optics"}'
    )
    assert runner._label("a.pdf", "kb1", tmp_path, "x") == ("physics", "optics")

    class Broken:
        def label(self, *_args):
            raise ValueError("boom")

    runner.discipline_labeler = Broken()
    assert runner._label("a.pdf", "kb1", tmp_path, "x") == ("", "")


def test_a_model_configured_after_the_runner_is_built_labels_the_next_book(tmp_path, monkeypatch):
    from deeptutor.services import llm

    class Configured:
        async def complete(self, _prompt):
            return '{"main": "math", "fine": "analysis"}'

    configured = False

    def get_client():
        if not configured:
            raise RuntimeError("the LLM is not configured yet")
        return Configured()

    monkeypatch.setattr(llm, "get_llm_client", get_client)
    runner = IncrementalBatchRunner.__new__(IncrementalBatchRunner)
    runner.discipline_labeler = (
        DisciplineLabeler.build()
    )  # installed before any model is configured
    assert runner._label("a.pdf", "kb1", tmp_path, "x") == ("", "")
    configured = True
    assert runner._label("a.pdf", "kb1", tmp_path, "x") == ("math", "analysis")


def test_a_client_swap_is_used_by_the_next_label(tmp_path, monkeypatch):
    from deeptutor.services import llm

    class Client:
        def __init__(self, main):
            self.main = main

        async def complete(self, _prompt):
            return json.dumps({"main": self.main, "fine": ""})

    replies = ["math", "physics"]
    monkeypatch.setattr(llm, "get_llm_client", lambda: Client(replies.pop(0)))
    labeler = DisciplineLabeler.build()
    assert labeler.label("a.pdf", "kb1", tmp_path / "x") == ("math", "")
    assert labeler.label("b.pdf", "kb1", tmp_path / "x") == ("physics", "")  # not the first client
    assert replies == []


def test_an_already_labelled_book_is_not_asked_again(tmp_path):
    base = kb(tmp_path)
    path = base / "kb1" / "doc_meta.json"
    ids = write_document_metadata(
        base / "kb1", {"a.pdf": {"discipline": "physics", "fine_discipline": "optics"}}
    )
    calls = []

    def complete(prompt):
        calls.append(prompt)
        return '{"main": "cs", "fine": "os"}'

    runner = IncrementalBatchRunner.__new__(IncrementalBatchRunner)
    runner.discipline_labeler = DisciplineLabeler(complete)
    assert runner._label("a.pdf", "kb1", base, tmp_path / "x") == ("physics", "optics")
    assert calls == []  # a retry or re-index of a labelled book spends no model call
    path.write_text(json.dumps({ids["a.pdf"]: {"discipline": ""}}))
    assert runner._label("a.pdf", "kb1", base, tmp_path / "x") == ("cs", "os")
    assert len(calls) == 1  # an entry that was left empty is filled


def test_a_replacement_reuses_the_replaced_books_label(tmp_path):
    """Review: write_doc_meta carries the replaced entry's label over, so asking the model is waste."""
    base = kb(tmp_path)
    path = base / "kb1" / "doc_meta.json"
    ids = write_document_metadata(
        base / "kb1", {"old.pdf": {"discipline": "physics", "fine_discipline": "optics"}}
    )
    calls: list[str] = []

    runner = IncrementalBatchRunner.__new__(IncrementalBatchRunner)
    runner.discipline_labeler = DisciplineLabeler(
        lambda prompt: calls.append(prompt) or '{"main": "cs", "fine": "os"}'
    )
    assert runner._label("new.pdf", "kb1", base, tmp_path / "x", reuse_name="old.pdf") == (
        "physics",
        "optics",
    )
    assert calls == []

    # An unlabelled replaced entry still asks once, so a legacy replacement can get a label.
    path.write_text(json.dumps({ids["old.pdf"]: {"discipline": ""}}))
    assert runner._label("new.pdf", "kb1", base, tmp_path / "x", reuse_name="old.pdf") == (
        "cs",
        "os",
    )
    assert len(calls) == 1


def test_a_replacement_label_future_carries_the_replaced_name(tmp_path):
    """Review: the worker must look up the replaced entry, not only the new file's name."""
    from types import SimpleNamespace

    runner = IncrementalBatchRunner.__new__(IncrementalBatchRunner)
    runner.discipline_labeler = object()
    runner._cancelled = None
    runner._stop = None
    submitted: list[tuple] = []

    class Pool:
        def submit(self, fn, *args):
            submitted.append((fn, args))
            return object()

    replaced_by = SimpleNamespace(
        file_id="f1",
        name="new.pdf",
        kb_name="kb1",
        base_dir=tmp_path,
        replaces="old-id",
        replaces_name="old.pdf",
    )
    runner._label_futures({"sha1": [replaced_by]}, {}, {"sha1": tmp_path / "p1"}, {}, Pool())
    assert submitted[0][1][-1] == "old.pdf"


def test_a_book_is_ingested_before_a_later_ocr_interrupts_the_batch(tmp_path):
    """Review: submit the label per sha and keep per-sha ingest, so an interrupted later OCR
    cannot lose the books already imported (all-OCR-first lost the whole batch's doc_meta)."""
    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    b = make_pdf(tmp_path / "b.pdf", 1, "b")
    stopping = {"now": False}

    class StoppingSecond(FakeEngine):
        def __init__(self):
            super().__init__("ovisocr3")
            self.runs = 0

        def run(self, pdf_path, page_map, out_dir):
            self.runs += 1
            result = super().run(pdf_path, page_map, out_dir)
            if self.runs == 2:
                stopping["now"] = True  # the shutdown arrives during the second book's OCR
            return result

    written: list[tuple[str, str]] = []
    base_steps = noop_steps()
    steps = ingest.StepSet(
        import_cache=base_steps.import_cache,
        assemble=base_steps.assemble,
        add_documents=base_steps.add_documents,
        write_doc_meta=lambda job: written.append((job.raw_name, job.discipline)),
        write_manifest=base_steps.write_manifest,
    )
    runner = runner_mod.IncrementalBatchRunner(
        [StoppingSecond(), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=steps,
        stop=lambda: stopping["now"],
    )
    runner.discipline_labeler = DisciplineLabeler(lambda _prompt: '{"main": "math", "fine": "x"}')

    from deeptutor.services.ocr_incremental.queue import BatchInterrupted

    with pytest.raises(BatchInterrupted) as info:
        runner.run_batch([qfile("f1", "kb1", a), qfile("f2", "kb1", b)])
    assert info.value.results == {"f1": None}  # the first book was ingested before the stop
    assert written == [("a.pdf", "math")]  # doc_meta was written before the second OCR stopped


def test_same_content_is_labelled_once_through_several_files(tmp_path):
    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    calls: list[str] = []

    class Counting:
        def label(self, raw_name, _kb_id, _doc_path):
            calls.append(raw_name)
            return "math", "x"

    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
    )
    runner.discipline_labeler = Counting()
    assert runner.run_batch([qfile("f1", "kb1", a), qfile("f2", "kb1", a, name="b.pdf")]) == {
        "f1": None,
        "f2": None,
    }
    assert calls == ["a.pdf"]  # one model call for the one book, whatever the number of files


def test_labels_of_several_books_are_submitted_together_and_run_concurrently(tmp_path):
    """Review: all labels of the import are submitted before the first ingest, so their model
    calls overlap instead of being joined one book at a time before the next book is imported."""
    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    b = make_pdf(tmp_path / "b.pdf", 1, "b")

    class Concurrent:
        def __init__(self):
            self.lock = threading.Lock()
            self.active = 0
            self.peak = 0
            self.both = threading.Barrier(2, timeout=5)

        def label(self, _raw_name, _kb_id, _doc_path):
            with self.lock:
                self.active += 1
                self.peak = max(self.peak, self.active)
            try:
                self.both.wait()  # only passes when both books' labels are running
            finally:
                with self.lock:
                    self.active -= 1
            return "math", "x"

    labeler = Concurrent()
    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
    )
    runner.discipline_labeler = labeler
    assert runner.run_batch([qfile("f1", "kb1", a), qfile("f2", "kb1", b)]) == {
        "f1": None,
        "f2": None,
    }
    assert labeler.peak == 2


def test_a_deleted_kb_does_not_hold_the_label_pool_for_later_books(tmp_path):
    """Review: a content skipped because its KB was deleted must set its ``doc_ready`` event.

    Four such contents otherwise occupy every label worker while they wait for an OCR that the
    loop will never run; a later book's label future is then queued behind them and its ingest
    waits forever.
    """
    pdfs = [make_pdf(tmp_path / f"{name}.pdf", 1, name) for name in ("a", "b", "c", "d", "e")]
    for number in range(1, 6):
        (tmp_path / "kbs" / f"kb{number}").mkdir(parents=True)
    deleted: set[str] = set()
    stop = threading.Event()
    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
        cancelled=lambda file_id: file_id in deleted,
        stop=stop.is_set,
    )
    runner.discipline_labeler = DisciplineLabeler(lambda _prompt: '{"main": "math", "fine": "x"}')

    label_futures = runner._label_futures

    def submit_then_delete(*args, **kwargs):
        futures = label_futures(*args, **kwargs)
        deleted.update({"f1", "f2", "f3", "f4"})  # four KBs are deleted while the labels run
        return futures

    runner._label_futures = submit_then_delete
    files = [qfile(f"f{number}", f"kb{number}", pdf) for number, pdf in enumerate(pdfs, 1)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(runner.run_batch, files)
        try:
            results = task.result(timeout=10)
        except concurrent.futures.TimeoutError:
            raise AssertionError(
                "a later book waited for labels of books whose OCR never runs"
            ) from None
        finally:
            stop.set()  # only matters when the assertion above fires

    assert results == {f"f{number}": runner_mod.CANCELLED for number in range(1, 5)} | {"f5": None}


def test_a_stopped_batch_starts_no_more_paid_label_calls(tmp_path):
    """Review: a stop seen before the labels start must not submit the whole batch to the model."""
    from types import SimpleNamespace

    runner = IncrementalBatchRunner.__new__(IncrementalBatchRunner)
    runner.discipline_labeler = object()
    runner._cancelled = None
    # entry check, first content, then the stop arrives before the second content
    states = iter([False, False, True])
    runner._stop = lambda: next(states, True)
    submitted: list[tuple] = []

    class Pool:
        def submit(self, fn, *args):
            submitted.append((fn, args))
            return object()

    def file(file_id: str, name: str):
        return SimpleNamespace(file_id=file_id, name=name, kb_name="kb1", base_dir=tmp_path)

    groups = {"sha1": [file("f1", "a.pdf")], "sha2": [file("f2", "b.pdf")]}
    parse_hits = {"sha1": tmp_path / "p1", "sha2": tmp_path / "p2"}
    futures = runner._label_futures(groups, {}, parse_hits, {}, Pool())
    assert len(submitted) == 1 and set(futures) == {"f1"}


def test_a_stop_does_not_wait_for_a_slow_label():
    """Review: shutdown cancels queued labels and stops joining a running one (a thread cannot be killed)."""
    from concurrent.futures import Future

    runner = IncrementalBatchRunner.__new__(IncrementalBatchRunner)
    runner._stop = lambda: True
    assert runner._label_result(Future()) == ("", "")


def test_a_stop_while_a_label_runs_returns_without_waiting_for_it(tmp_path):
    """Review: a shutdown during the model call lets the book import unlabelled instead of
    holding the batch for ``LABEL_TIMEOUT_S``."""
    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    b = make_pdf(tmp_path / "b.pdf", 1, "b")
    stopping = {"now": False}
    release = threading.Event()

    class SlowLabel:
        def label(self, _raw_name, _kb_id, _doc_path):
            stopping["now"] = True
            release.wait(10)
            return "math", "x"

    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
        stop=lambda: stopping["now"],
    )
    runner.discipline_labeler = SlowLabel()

    from concurrent.futures import ThreadPoolExecutor

    from deeptutor.services.ocr_incremental.queue import BatchInterrupted

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(runner.run_batch, [qfile("f1", "kb1", a), qfile("f2", "kb1", b)])
        try:
            with pytest.raises(BatchInterrupted):
                future.result(timeout=2)
        finally:
            release.set()


def test_doc_meta_gets_main_and_fine_and_a_retry_fills_an_empty_label(tmp_path):
    base = kb(tmp_path)
    pdf = make_pdf(base / "kb1" / "raw" / "a.pdf", 1, "alpha")
    job = job_for(base, pdf, "a.pdf", fine_discipline="optics")
    job.discipline = "physics"
    ProductionSteps().write_doc_meta(job)
    document_id = document_id_for_path(base / "kb1" / "metadata.json", "a.pdf")
    entry = json.loads((base / "kb1" / ingest.DOC_META_FILENAME).read_text())[document_id]
    assert entry["discipline"] == "physics" and entry["fine_discipline"] == "optics"

    # an existing label is never overwritten by a later job (a re-index passes none)
    again = job_for(base, pdf, "a.pdf")
    ProductionSteps().write_doc_meta(again)
    assert (
        json.loads((base / "kb1" / ingest.DOC_META_FILENAME).read_text())[document_id]["discipline"]
        == "physics"
    )

    # an entry that was left empty is filled by the next labelled job
    path = base / "kb1" / ingest.DOC_META_FILENAME
    meta = json.loads(path.read_text())
    meta[document_id]["discipline"] = ""
    meta[document_id].pop("fine_discipline")
    path.write_text(json.dumps(meta), encoding="utf-8")
    job2 = job_for(base, pdf, "a.pdf", fine_discipline="mechanics")
    job2.discipline = "physics"
    ProductionSteps().write_doc_meta(job2)
    entry = json.loads(path.read_text())[document_id]
    assert entry["discipline"] == "physics" and entry["fine_discipline"] == "mechanics"


def test_the_plan_carries_the_fine_label_and_a_retry_fills_a_missing_one(tmp_path):
    base = kb(tmp_path)
    pdf = make_pdf(base / "kb1" / "raw" / "a.pdf", 1, "alpha")
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps({"schema": "kb_plan", "version": 1, "kbs": {"kb1": {"documents": []}}})
    )
    job = job_for(base, pdf, "a.pdf", fine_discipline="optics", kb_key="kb1")
    job.discipline = "physics"
    ProductionSteps(plan_path=plan).write_doc_meta(job)
    doc = json.loads(plan.read_text())["kbs"]["kb1"]["documents"][0]
    assert doc["discipline"] == "physics" and doc["fine_discipline"] == "optics"

    # A retry that fills an empty label also updates the existing plan entry.
    meta_path = base / "kb1" / ingest.DOC_META_FILENAME
    meta = json.loads(meta_path.read_text())
    document_id = document_id_for_path(base / "kb1" / "metadata.json", "a.pdf")
    meta[document_id]["discipline"] = ""
    meta[document_id].pop("fine_discipline")
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    payload = json.loads(plan.read_text())
    payload["kbs"]["kb1"]["documents"][0]["discipline"] = ""
    payload["kbs"]["kb1"]["documents"][0].pop("fine_discipline")
    plan.write_text(json.dumps(payload), encoding="utf-8")
    retry = job_for(base, pdf, "a.pdf", fine_discipline="mechanics", kb_key="kb1")
    retry.discipline = "physics"
    ProductionSteps(plan_path=plan).write_doc_meta(retry)
    doc = json.loads(plan.read_text())["kbs"]["kb1"]["documents"][0]
    assert doc["discipline"] == "physics" and doc["fine_discipline"] == "mechanics"
