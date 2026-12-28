"""Account identity must survive each private thread and executor boundary."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deeptutor.access.account import get_current_user


@pytest.fixture
def probe(explicit_account):
    request_id = ContextVar("request_id", default=None)
    token = request_id.set("request-one")
    caller_thread = get_ident()

    def capture():
        return get_current_user(), request_id.get(), get_ident() != caller_thread

    yield capture, (explicit_account, "request-one", True)
    request_id.reset(token)


def test_source_filter_web_risk_worker_keeps_context(monkeypatch, probe):
    from deeptutor.services.search import source_filter

    capture, expected = probe
    seen = []
    monkeypatch.setattr(source_filter, "_web_risk_cache", {})
    monkeypatch.setattr(source_filter, "_web_risk_inflight", {})

    def request(_url, **_kwargs):
        seen.append(capture())
        return True

    with ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(source_filter, "_web_risk_executor", pool)
        assert source_filter._web_risk_rejections(
            ["https://example.test/context"], api_key="synthetic", request_web_risk=request
        ) == {"https://example.test/context"}
    assert seen == [expected]


def test_figure_ref_prewarm_thread_keeps_context(tmp_path, monkeypatch, probe):
    from deeptutor.services.rag import library_search_readers

    capture, expected = probe
    seen = []

    class Client:
        async def read(self, _payload):
            seen.append(capture())
            return {"source_digest": "", "passages": [], "truncated": False}

    monkeypatch.setattr(library_search_readers, "from_env", lambda: Client())
    monkeypatch.setattr(library_search_readers, "_library_id", lambda _path: "library")
    context = copy_context()
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(
            context.run,
            library_search_readers.read_document_passages,
            tmp_path,
            "document",
        ).result(timeout=5) == []
    assert seen == [expected]


def _runner(tmp_path):
    from deeptutor.services.ocr_incremental.runner import IncrementalBatchRunner

    return IncrementalBatchRunner(
        [],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=SimpleNamespace(),
        discipline_labeler=object(),
    )


def test_ocr_discipline_label_pool_keeps_context(tmp_path, monkeypatch, probe):
    capture, expected = probe
    runner = _runner(tmp_path)
    monkeypatch.setattr(runner, "_target", lambda _file: ("kb", tmp_path))
    seen = []

    def label(*_args):
        seen.append(capture())
        return "math", ""

    monkeypatch.setattr(runner, "_label", label)
    file = SimpleNamespace(file_id="file", name="book.pdf")
    with ThreadPoolExecutor(max_workers=1) as pool:
        futures = runner._label_futures({"sha": [file]}, {}, {"sha": tmp_path}, {}, pool)
        assert futures["file"].result(timeout=5) == ("math", "")
    assert seen == [expected]


def test_ocr_ahead_pool_keeps_context(tmp_path, monkeypatch, probe):
    capture, expected = probe
    runner = _runner(tmp_path)
    files = []
    for index in range(2):
        source = tmp_path / f"{index}.pdf"
        source.touch()
        files.append(SimpleNamespace(file_id=str(index), sha256=str(index), staged_path=source))
    monkeypatch.setattr(runner, "_decide", lambda *_args: {})
    monkeypatch.setattr(runner, "_pass_duplicates", lambda *_args: None)
    monkeypatch.setattr(runner, "_restore_book", lambda *_args: None)
    monkeypatch.setattr(runner, "_adopt_orphans", lambda *_args: None)
    monkeypatch.setattr(runner, "_shared_first_engine", lambda *_args: {})
    monkeypatch.setattr(runner, "cached_document", lambda *_args: None)
    monkeypatch.setattr(runner, "_label_futures", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(runner, "_ingest", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(runner, "_resolve_deferred", lambda *_args: None)
    seen = {}

    def ocr(sha, *_args):
        seen[sha] = capture()
        return None

    monkeypatch.setattr(runner, "_ocr", ocr)
    assert runner._run_batch(files) == {"0": None, "1": None}
    assert seen["1"] == expected
