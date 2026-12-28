# MIT-licensed project file (not derived from DeepTutor sources).
"""The dense indexes of the shared libraries are loaded before their first search."""

import asyncio
import json
import threading
import time

import numpy as np
import pytest

from deeptutor.services.rag.hybrid import index as dense
from deeptutor.services.rag.hybrid import preload
from tests.services.rag.test_hybrid_kb import endpoint_settings
from tests.services.rag.test_library_search_pipeline import _build

__all__ = ["endpoint_settings"]


class ConstantEmbed:
    async def embed(self, texts, **_kwargs):
        return np.ones((len(texts), dense.DIMENSIONS), dtype="float32")


def started(base):
    """Run ``preload.start`` as the app does, inside a running loop, and wait for it."""

    async def run():
        return await preload.start(base).task

    return asyncio.run(run())


def restart():
    """What a new process has in memory: nothing."""
    dense._load_numpy.cache_clear()
    dense._fingerprint.cache_clear()


@pytest.fixture
def library(tmp_path):
    """A shared textbook library with a dense index, its folder of libraries and its index."""
    _, kb, _ = _build(tmp_path, ["linear.pdf"])
    directory = kb / "version-1"
    asyncio.run(
        dense.build_index(
            directory, ConstantEmbed(), embed_url="http://embed.invalid/v1", key_env=""
        )
    )
    (kb.parent / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": {"books": {"purpose": "textbook"}}})
    )
    restart()
    yield kb.parent, directory.resolve()
    restart()


@pytest.fixture
def reads(monkeypatch):
    """Every read of all passages, with a gate for deterministic overlap tests."""
    class Calls(list):
        def __init__(self) -> None:
            super().__init__()
            self.hold = False
            self.entered = threading.Event()
            self.release = threading.Event()

    calls = Calls()
    real = dense.fingerprint

    def counted(connection):
        calls.append(1)
        if calls.hold:
            calls.entered.set()
            assert calls.release.wait(5), "the test did not release the controlled fingerprint"
        return real(connection)

    monkeypatch.setattr(dense, "fingerprint", counted)
    return calls


def test_after_the_preload_a_search_finds_the_index_loaded(library, reads):
    base, directory = library

    loaded = started(base)

    assert loaded == [directory]
    assert len(reads) == 1
    dense.load_index(directory)
    assert len(reads) == 1


def test_a_search_during_the_preload_waits_for_it_instead_of_reading_again(library, reads):
    base, directory = library
    reads.hold = True
    preloading = threading.Thread(target=preload.preload, args=(base, threading.Event()))
    preloading.start()
    assert reads.entered.wait(5), "the preload never began to load the index"
    searched = []
    searching = threading.Thread(target=lambda: searched.append(dense.load_index(directory)))
    searching.start()
    reads.release.set()
    searching.join(timeout=5)
    preloading.join()

    assert not searching.is_alive()
    assert len(reads) == 1
    assert searched[0] is dense.load_index(directory)


def test_a_library_that_fails_to_load_does_not_stop_the_others(library, tmp_path):
    base, _ = library
    (base / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": {"books": {"purpose": "textbook"}, "also": {}}})
    )
    _, also, _ = _build(tmp_path, ["guide.md"], kb_name="also")
    asyncio.run(
        dense.build_index(
            also / "version-1", ConstantEmbed(), embed_url="http://embed.invalid/v1", key_env=""
        )
    )
    tried = []

    def read_ahead(found, _stop):
        tried.append(found)
        if len(tried) == 1:
            raise OSError("synthetic unreadable disk")
        return 0

    loaded = preload.preload(base, threading.Event(), read_ahead=read_ahead)

    assert len(tried) == 2
    assert loaded == tried[1:]


@pytest.mark.parametrize("config", [None, "{not json", json.dumps({"knowledge_bases": []})])
def test_without_readable_libraries_nothing_is_preloaded(tmp_path, config):
    if config is not None:
        (tmp_path / "kb_config.json").write_text(config)

    assert started(tmp_path) == []


def test_a_failing_preload_ends_quietly(monkeypatch, tmp_path):
    def broken(*_args, **_kwargs):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(preload, "preload", broken)

    assert started(tmp_path) == []


def test_libraries_without_an_index_or_a_folder_are_left_out(library, tmp_path, monkeypatch):
    base, directory = library
    _build(tmp_path, ["guide.md"], kb_name="plain")
    (base / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": {"lost": {}, "plain": {}, "books": {"purpose": "textbook"}}})
    )
    real = preload.resolve_kb_dir

    def resolve(kb_base_dir, name):
        if name == "lost":
            raise PermissionError("synthetic folder outside the allowed roots")
        return real(kb_base_dir, name)

    monkeypatch.setattr(preload, "resolve_kb_dir", resolve)

    assert [found for found, _ in preload.indexes(base)] == [directory]


def _two_libraries(monkeypatch, tmp_path):
    """Two libraries to preload; only their order matters here."""
    found = [(tmp_path / "first", 1), (tmp_path / "second", 1)]
    monkeypatch.setattr(preload, "indexes", lambda _base: found)
    return [directory for directory, _ in found]


@pytest.mark.wall_clock
def test_stopping_waits_for_the_library_being_read_and_skips_the_rest(monkeypatch, tmp_path):
    first, second = _two_libraries(monkeypatch, tmp_path)
    tried, finished = [], []
    reading = threading.Event()

    def read_ahead(directory, stop):
        tried.append(directory)
        reading.set()
        stop.wait(5)
        finished.append(directory)
        return 0

    monkeypatch.setattr(preload, "_read_ahead", read_ahead)

    async def run():
        running = preload.start(tmp_path)
        assert await asyncio.to_thread(reading.wait, 5)
        began = time.monotonic()  # noqa: TID251 -- verifies the actual stop deadline
        await running.stop()
        return time.monotonic() - began, list(finished), running.task.done()  # noqa: TID251 -- verifies the actual stop deadline

    waited, finished_at_stop, done = asyncio.run(run())

    assert tried == [first]
    assert finished_at_stop == [first]
    assert done is True
    assert waited < preload.STOP_SECONDS


@pytest.mark.wall_clock
def test_a_preload_that_will_not_stop_is_given_up_after_the_limit(monkeypatch, tmp_path, caplog):
    _two_libraries(monkeypatch, tmp_path)
    reading, release = threading.Event(), threading.Event()

    def read_ahead(_directory, _stop):
        reading.set()
        release.wait(5)
        return 0

    monkeypatch.setattr(preload, "_read_ahead", read_ahead)

    async def run():
        running = preload.start(tmp_path)
        assert await asyncio.to_thread(reading.wait, 5)
        began = time.monotonic()  # noqa: TID251 -- verifies the actual stop timeout
        await running.stop(timeout=0.2)
        waited = time.monotonic() - began  # noqa: TID251 -- verifies the actual stop timeout
        release.set()
        return waited

    waited = asyncio.run(run())

    assert waited < 2
    assert "dense_preload_still_running" in caplog.text


def test_the_reported_size_counts_only_the_vectors_read(library, reads, caplog):
    base, directory = library
    caplog.set_level("INFO", logger=preload.__name__)
    codes = json.loads((directory / dense.NUMPY_MANIFEST).read_text())["codes"]

    preload.preload(base, threading.Event(), read_ahead=lambda *_: 3 * 1024 * 1024)

    assert "dense_preload_done indexes=1 mib=3" in caplog.text
    assert (directory / codes).stat().st_size < 3 * 1024 * 1024


def test_a_stop_ends_the_reading_of_the_vectors(library):
    _, directory = library
    stop = threading.Event()
    stop.set()

    assert preload._read_ahead(directory, stop) == 0
    assert preload._read_ahead(directory, threading.Event()) > 0
