"""Service imports and startup must preserve free-threaded execution."""

from __future__ import annotations

import asyncio
import importlib
import logging
import sys
import sysconfig
from unittest.mock import Mock

import pytest


@pytest.mark.skipif(
    not sysconfig.get_config_var("Py_GIL_DISABLED"),
    reason="requires a free-threaded interpreter",
)
def test_service_import_keeps_gil_disabled() -> None:
    importlib.import_module("service.tm_service.app")
    assert not sys._is_gil_enabled()


@pytest.mark.parametrize(
    ("free_threaded", "gil_enabled", "warns"),
    [(False, True, False), (True, False, False), (True, True, True)],
)
def test_startup_warns_only_when_free_threaded_gil_is_enabled(
    monkeypatch, caplog, free_threaded, gil_enabled, warns,
) -> None:
    service_app = importlib.import_module("service.tm_service.app")
    from service.tm_service.config import ServiceConfig

    config = ServiceConfig.from_env({"TM_SERVICE_TOKEN": "synthetic-gil-test-token"})
    application = service_app.create_app(config)
    get_config_var = sysconfig.get_config_var

    def config_value(name):
        if name == "Py_GIL_DISABLED":
            return int(free_threaded)
        return get_config_var(name)

    gil_check = Mock(return_value=gil_enabled)
    monkeypatch.setattr(sysconfig, "get_config_var", config_value)
    monkeypatch.setattr(sys, "_is_gil_enabled", gil_check, raising=False)

    async def start_and_stop():
        async with application.router.lifespan_context(application):
            pass

    with caplog.at_level(logging.WARNING, logger="tm_service"):
        asyncio.run(start_and_stop())
    assert gil_check.call_count == int(free_threaded)
    warnings = [record.message for record in caplog.records if record.name == "tm_service"]
    assert warnings == (
        ["tm-service: the GIL was re-enabled on a free-threaded interpreter"] if warns else []
    )
