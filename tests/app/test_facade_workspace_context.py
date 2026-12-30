# Modified by the Gradus project, 2026.
from contextlib import contextmanager

import pytest

from deeptutor.app.facade import _in_app_workspace


def test_workspace_decorator_binds_sync_calls_and_restores_context() -> None:
    state = []

    class Facade:
        @contextmanager
        def _workspace_context(self):
            state.append("entered")
            try:
                yield
            finally:
                state.append("exited")

        @_in_app_workspace
        def current(self, value):
            state.append(value)
            return value.upper()

    assert Facade().current("ready") == "READY"
    assert state == ["entered", "ready", "exited"]


@pytest.mark.asyncio
async def test_workspace_decorator_binds_async_calls_and_restores_context() -> None:
    state = []

    class Facade:
        @contextmanager
        def _workspace_context(self):
            state.append("entered")
            try:
                yield
            finally:
                state.append("exited")

        @_in_app_workspace
        async def current(self, value):
            state.append(value)
            return value.upper()

    assert await Facade().current("ready") == "READY"
    assert state == ["entered", "ready", "exited"]
