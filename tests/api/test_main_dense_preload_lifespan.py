# MIT-licensed project file (not derived from DeepTutor sources).
"""The app starts the dense index preload without waiting for it or failing with it."""

from __future__ import annotations

import asyncio
import threading

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI

from deeptutor.api import main as api_main
from deeptutor.services.rag.hybrid import preload
from tests.api.test_main_catalog_prebuild_lifespan import (
    FakeContainer,
    _patch_lifespan_dependencies,
    _reset_prebuild,
)

__all__ = ["_reset_prebuild"]


@pytest.fixture
def libraries(monkeypatch, tmp_path):
    _patch_lifespan_dependencies(monkeypatch)
    monkeypatch.setattr("deeptutor.access.knowledge.admin_kb_base_dir", lambda: tmp_path)
    return tmp_path


def test_the_app_is_ready_while_the_indexes_are_still_loading(libraries, monkeypatch):
    begun = threading.Event()
    release = threading.Event()
    asked = []

    def slow(kb_base_dir, _stop):
        begun.set()
        # Released only once the app is ready; a startup that waited would time out here.
        asked.append((kb_base_dir, release.wait(2)))
        return []

    monkeypatch.setattr(preload, "preload", slow)

    async def run() -> None:
        app = FastAPI()
        app.state.application_container = FakeContainer()
        async with api_main.lifespan(app):
            assert app.state.ready is True
            assert await asyncio.to_thread(begun.wait, 5)
            release.set()

    asyncio.run(run())
    assert asked == [(libraries, True)]


def test_a_preload_that_cannot_start_leaves_the_app_running(libraries, monkeypatch):
    def broken(_kb_base_dir):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(preload, "start", broken)

    async def run() -> bool:
        app = FastAPI()
        app.state.application_container = FakeContainer()
        async with api_main.lifespan(app):
            return app.state.ready

    assert asyncio.run(run()) is True


def test_closing_the_app_stops_the_preload_before_the_next_library(
    libraries, monkeypatch, tmp_path
):
    found = [(tmp_path / "first", 1), (tmp_path / "second", 1)]
    monkeypatch.setattr(preload, "indexes", lambda _base: found)
    tried, finished = [], []
    reading = threading.Event()

    def read_ahead(directory, stop):
        tried.append(directory)
        reading.set()
        stop.wait(5)
        finished.append(directory)
        return 0

    monkeypatch.setattr(preload, "_read_ahead", read_ahead)

    async def run() -> list:
        app = FastAPI()
        app.state.application_container = FakeContainer()
        async with api_main.lifespan(app):
            assert await asyncio.to_thread(reading.wait, 5)
        return list(finished)

    assert asyncio.run(run()) == [tmp_path / "first"]
    assert tried == [tmp_path / "first"]
