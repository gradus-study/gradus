"""Startup contract-version verification for library_search_service."""

import json
import logging
from pathlib import Path

import httpx
import pytest

from deeptutor.api.main import _verify_library_search_compatibility
from deeptutor.services.rag.library_search_client import (
    LibrarySearchClient,
    LibrarySearchContractMismatchError,
)

ROOT = Path(__file__).parents[2]


def _status_example() -> dict:
    return json.loads(
        (ROOT / "contracts" / "examples" / "lib.status.v1" / "response.disabled.json").read_text(
            encoding="utf-8"
        )
    )


def _configure_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIBRARY_SEARCH_SERVICE_URL", "http://library-search.test")
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", "test-token")


@pytest.mark.asyncio
async def test_startup_check_skips_when_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LIBRARY_SEARCH_SERVICE_URL", raising=False)
    monkeypatch.delenv("LIBRARY_SEARCH_TOKEN", raising=False)

    def fail_if_called(**_kwargs):
        raise AssertionError("client must not be constructed when unconfigured")

    monkeypatch.setattr("deeptutor.services.rag.library_search_client.from_env", fail_if_called)
    await _verify_library_search_compatibility()


@pytest.mark.asyncio
async def test_startup_check_accepts_matching_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_env(monkeypatch)
    status_response = _status_example()

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=status_response)

    client = LibrarySearchClient(
        "http://library-search.test", "test-token", transport=httpx.MockTransport(respond)
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_client.from_env", lambda **_kwargs: client
    )
    await _verify_library_search_compatibility()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "body"),
    [
        (
            200,
            lambda s: {
                **s,
                "contract_versions": {**s["contract_versions"], "search": "lib.search.v1"},
            },
        ),
        (
            200,
            lambda s: {
                **s,
                "contract_versions": {
                    k: v for k, v in s["contract_versions"].items() if k != "read"
                },
            },
        ),
        (200, lambda _s: {"unexpected": True}),
        (
            400,
            lambda _s: {
                "error": {
                    "code": "unsupported_schema_version",
                    "message": "Unsupported version.",
                }
            },
        ),
    ],
)
async def test_startup_check_aborts_on_incompatible_or_malformed_status(
    monkeypatch: pytest.MonkeyPatch, status_code: int, body
) -> None:
    _configure_env(monkeypatch)
    payload = body(_status_example())

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=payload)

    client = LibrarySearchClient(
        "http://library-search.test", "test-token", transport=httpx.MockTransport(respond)
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_client.from_env", lambda **_kwargs: client
    )
    with pytest.raises(LibrarySearchContractMismatchError):
        await _verify_library_search_compatibility()


@pytest.mark.asyncio
@pytest.mark.parametrize("error_kind", ["http_503", "timeout", "os_error"])
async def test_startup_check_warns_and_continues_when_unavailable(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error_kind: str
) -> None:
    _configure_env(monkeypatch)

    if error_kind == "http_503":

        def respond(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                503, json={"error": {"code": "storage_unavailable", "message": "down"}}
            )

        client = LibrarySearchClient(
            "http://library-search.test", "test-token", transport=httpx.MockTransport(respond)
        )
        monkeypatch.setattr(
            "deeptutor.services.rag.library_search_client.from_env", lambda **_kwargs: client
        )
    else:

        class FailingClient:
            async def verify_service_compatibility(self) -> dict:
                if error_kind == "timeout":
                    raise TimeoutError("timed out")
                raise OSError("network unreachable")

        monkeypatch.setattr(
            "deeptutor.services.rag.library_search_client.from_env",
            lambda **_kwargs: FailingClient(),
        )
    with caplog.at_level(logging.WARNING, logger="deeptutor.api.main"):
        await _verify_library_search_compatibility()
    assert any("version check skipped" in record.message for record in caplog.records)


@pytest.mark.asyncio
async def test_startup_check_aborts_on_http_401(monkeypatch: pytest.MonkeyPatch) -> None:
    from deeptutor.services.rag.library_search_client import LibrarySearchServiceError

    _configure_env(monkeypatch)

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401, json={"error": {"code": "unauthorized", "message": "Invalid token."}}
        )

    client = LibrarySearchClient(
        "http://library-search.test", "bad-token", transport=httpx.MockTransport(respond)
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_client.from_env", lambda **_kwargs: client
    )
    with pytest.raises(LibrarySearchServiceError, match="status_http_401"):
        await _verify_library_search_compatibility()


@pytest.mark.asyncio
async def test_application_lifespan_aborts_on_contract_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import nullcontext
    from types import SimpleNamespace

    from deeptutor.api import main as api_main

    _configure_env(monkeypatch)
    status_response = _status_example()
    mismatched = {
        **status_response,
        "contract_versions": {**status_response["contract_versions"], "search": "lib.search.v1"},
    }

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=mismatched)

    client = LibrarySearchClient(
        "http://library-search.test", "test-token", transport=httpx.MockTransport(respond)
    )

    class StubContainer:
        async def start(self) -> None:
            return None

    fake_app = SimpleNamespace(state=SimpleNamespace(application_container=StubContainer()))

    monkeypatch.setattr(api_main, "validate_tool_consistency", lambda: None)
    monkeypatch.setattr(api_main, "module_enabled", lambda name: name == "knowledge")
    monkeypatch.setattr("deeptutor.plugins.registry.system_plugin_context", lambda: nullcontext())
    monkeypatch.setattr(
        "deeptutor.knowledge.progress_events.install_progress_ports", lambda **_kwargs: None
    )
    monkeypatch.setattr("deeptutor.api.routers.knowledge.library_copy_ports", lambda: None)
    monkeypatch.setattr("deeptutor.services.rag.install_library_ports", lambda _ports: None)
    monkeypatch.setattr("deeptutor.access.account.subscribe", lambda *_args: None)
    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_client.from_env", lambda **_kwargs: client
    )

    with pytest.raises(LibrarySearchContractMismatchError):
        async with api_main._application_lifespan(fake_app):
            raise AssertionError("lifespan must not yield when contract versions mismatch")
