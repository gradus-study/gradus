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
from tests.services.rag.test_cheap_first_pipeline import _build
from tests.services.rag.test_hybrid_kb import endpoint_settings

__all__ = ["endpoint_settings"]


class ConstantEmbed:
    async def embed(self, texts, **_kwargs):
        return np.ones((len(texts), dense.DIMENSIONS), dtype="float32")


def started(base):
    """Run ``preload.start`` as the app does, inside a running loop, and wait for it."""

    async def run():
        return await preload.start(base)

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
    """Every read of all passages; a slow one, so that two loads can overlap."""
    calls = []
    real = dense.fingerprint

    def counted(connection):
        calls.append(1)
        time.sleep(0.2)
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
    searched = []
    preloading = threading.Thread(target=preload.preload, args=(base,))
    preloading.start()
    deadline = time.monotonic() + 5
    while not reads and time.monotonic() < deadline:
        time.sleep(0.01)
    assert reads, "the preload never began to load the index"

    searched.append(dense.load_index(directory))
    preloading.join()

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

    def read_ahead(found):
        tried.append(found)
        if len(tried) == 1:
            raise OSError("synthetic unreadable disk")

    loaded = preload.preload(base, read_ahead=read_ahead)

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
