"""Student runtime paths under the Casdoor backend, over the offline HTTP fake."""

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from deeptutor.access import entry
from deeptutor.access.account import account_context
from deeptutor.access.casdoor_backend import CasdoorBackend
from deeptutor.access.casdoor_translation import Permission, encode
from deeptutor.access.entry import ResourceType
from deeptutor.core.errors import AccessError
from tests.access.test_casdoor import client as client
from tests.access.test_casdoor import server as server
from tests.access.test_casdoor_owners import owner_files as owner_files

CATALOG = {
    "services": {
        "llm": {
            "profiles": [
                {
                    "id": "team",
                    "binding": "custom",
                    "api_key": "synthetic-key",
                    "models": [{"id": "m", "name": "Model", "model": "llm"}],
                }
            ],
            "active_profile_id": "team",
            "active_model_id": "m",
        }
    }
}


@pytest.fixture
def casdoor(owner_files, client, monkeypatch):
    selected = CasdoorBackend(
        client,
        account_reader=lambda p: {"d": "default", "a": "operator", "p": "personal"}[p.user_id],
    )
    monkeypatch.setattr(entry, "_CASDOOR_BACKEND", selected)
    return selected


@pytest.fixture
def shared_model(owner_files, server, monkeypatch):
    directory = owner_files / "user" / "settings"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "model_catalog.json").write_text(json.dumps(CATALOG))
    server.policies["permissions"].append(
        Permission(
            "gradus/default", encode(ResourceType.model, "admin:model:team/m"), ("use",)
        ).object()
    )
    monkeypatch.setattr(
        "deeptutor.services.config.get_model_catalog_service",
        lambda: SimpleNamespace(load=lambda: CATALOG),
    )


async def _start_student_turn(tmp_path, monkeypatch, payload):
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore
    from deeptutor.services.session.turn_runtime import TurnRuntimeManager

    store = SQLiteSessionStore(tmp_path / "turns.db")
    runtime = TurnRuntimeManager(store)
    captured = []

    async def capture(execution):
        captured.append(execution.payload)
        await store.transition_turn(execution.turn_id, "completed")

    monkeypatch.setattr(runtime, "_run_turn", capture)
    _, turn = await runtime.start_turn({"content": "Explain this", "language": "en", **payload})
    await runtime._executions[turn["id"]].task
    return captured[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True])
async def test_student_turn_awaits_model_and_tool_checks(
    casdoor, shared_model, client, server, tmp_path, monkeypatch, explicit
):
    payload = {"llm_selection": {"profile_id": "team", "model_id": "m"}} if explicit else {}
    try:
        with account_context("d"):
            started = await _start_student_turn(tmp_path, monkeypatch, payload)
    finally:
        await client.aclose()
    assert started["llm_selection"] == {"profile_id": "team", "model_id": "m"}
    # The default tools grant every toggleable tool, so the saved preference survives.
    from deeptutor.services.settings.interface_settings import sanitize_enabled_tools

    assert started["tools"] == sanitize_enabled_tools(None)
    assert any(operation == "batch-enforce" for operation, _ in server.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("en", "You do not have any available models yet. Please contact an administrator."),
        ("zh", "你还没有可用的模型，请联系管理员。"),
        ("ja", "利用できるモデルがまだありません。管理者に連絡してください。"),
    ],
)
async def test_student_turn_without_assigned_model_is_refused(
    casdoor, client, tmp_path, monkeypatch, language, expected
):
    try:
        monkeypatch.setattr(
            "deeptutor.services.settings.interface_settings.get_turn_response_language",
            lambda: language,
        )
        with account_context("d"), pytest.raises(RuntimeError) as refused:
            await _start_student_turn(tmp_path, monkeypatch, {"language": language})
        assert str(refused.value) == expected
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_awaitable_projections_run_on_the_event_loop(casdoor, client, caplog):
    from deeptutor.access import knowledge, models, tools

    caplog.set_level(logging.INFO, logger="deeptutor.access.casdoor_backend")
    try:
        with account_context("d"):
            for sync, awaited in (
                (tools.allowed_optional_tools, tools.aallowed_optional_tools),
                (tools.allowed_mcp_tools, tools.aallowed_mcp_tools),
                (tools.exec_override, tools.aexec_override),
                (models.redacted_model_access, models.aredacted_model_access),
                (models.allowed_llm_options, models.aallowed_llm_options),
            ):
                assert await awaited() == await asyncio.to_thread(sync)
            assert (await knowledge.aresolve_kb("visible")).id == "admin:kb:visible"
            with pytest.raises(AccessError):
                await knowledge.aresolve_kb("hidden")
            assert "sync_on_event_loop" not in caplog.text
            # The synchronous interface still refuses to block the loop.
            assert tools.exec_override() is False
    finally:
        await client.aclose()
    assert "category=sync_on_event_loop" in caplog.text


def _listing_view(rows):
    return sorted(
        (row["id"], row["name"], row["source"], row["assigned"], row["read_only"]) for row in rows
    )


@pytest.mark.parametrize("user_id", ["d", "a"])
def test_casdoor_knowledge_listing_matches_legacy(casdoor, monkeypatch, user_id):
    from deeptutor.access import knowledge

    with account_context(user_id):
        casdoor_rows = knowledge.list_visible_knowledge_bases()
        casdoor_names = knowledge.assigned_admin_names()
        legacy_rows = knowledge.list_visible_knowledge_bases()
        legacy_names = knowledge.assigned_admin_names()
    assert _listing_view(casdoor_rows) == _listing_view(legacy_rows)
    assert casdoor_names == legacy_names
    if user_id == "d":
        # Own storage plus exactly the shared library Casdoor lets students read.
        assert _listing_view(casdoor_rows) == [
            ("admin:kb:visible", "visible", "admin", True, True),
            ("user:kb:own", "own", "user", False, False),
        ]
        assert casdoor_names == {"visible"}


def test_casdoor_knowledge_listing_omits_a_refused_shared_library(casdoor, server):
    from deeptutor.access import knowledge
    from deeptutor.access.casdoor_translation import Permission, encode
    from deeptutor.access.entry import ResourceType

    server.policies["permissions"] = [
        row
        for row in server.policies["permissions"]
        if not (
            encode(ResourceType.knowledge_base, "admin:kb:visible") in row.get("resources", [])
            and row.get("effect") == "Allow"
        )
    ]
    server.policies["permissions"].append(
        Permission(
            "gradus/learner",
            encode(ResourceType.knowledge_base, "admin:kb:visible"),
            ("read",),
            effect="Deny",
        ).object()
    )

    with account_context("d"):
        rows = knowledge.list_visible_knowledge_bases()

    assert {row["id"] for row in rows} == {"user:kb:own"}


@pytest.mark.asyncio
async def test_casdoor_knowledge_listing_awaits_on_the_loop(casdoor, client):
    from deeptutor.access import knowledge

    try:
        with account_context("d"):
            rows = await knowledge.alist_visible_knowledge_bases()
    finally:
        await client.aclose()
    assert {row["id"] for row in rows} == {"user:kb:own", "admin:kb:visible"}


def test_casdoor_knowledge_listing_failure_is_empty_not_partial(casdoor, server):
    from deeptutor.access import knowledge
    from deeptutor.services.workspace.knowledge import knowledge_catalog

    server.reply = {"status": "error", "data": []}
    with account_context("d"):
        assert knowledge.list_visible_knowledge_bases() == []
        assert knowledge.assigned_admin_names() == set()
        with pytest.raises(AccessError) as exc:
            knowledge_catalog()
    assert exc.value.status_code == 503
