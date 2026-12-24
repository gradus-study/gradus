# MIT-licensed project file (not derived from DeepTutor sources).
"""Which connected-library tools a real chat turn mounts, over the real access backend."""

import asyncio
import json

import httpx
import pytest
import pytest_asyncio

from deeptutor.access import casdoor_backend
from deeptutor.access.casdoor_client import Denied
from tests.access.test_casdoor import client as client
from tests.access.test_casdoor import server as server
from tests.access.test_casdoor_owners import owner_files as owner_files
from tests.access.test_casdoor_runtime import casdoor as casdoor

OUTSIDE = "/etc"


def _record(owner_files, uid, **entry):
    base = owner_files if uid == "a" else owner_files / "users" / uid
    config = base / "knowledge_bases" / "kb_config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    (base / "user" / "workspace").mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"knowledge_bases": {"mine": entry}}))


def _entry(kind, folder=OUTSIDE):
    if kind == "subagent":
        return {"type": "subagent", "agent_kind": "claude_code", "cwd": str(folder)}
    if kind == "obsidian":
        return {"type": "obsidian", "vault_path": str(folder)}
    if kind == "ima":
        return {"type": "ima", "knowledge_base_id": "library"}
    return {"type": "marginnote4"}


@pytest_asyncio.fixture
async def mounted(casdoor, client, owner_files, monkeypatch):
    """Run ``AgenticLoopPipeline.run`` as an account, up to the model loop."""
    from deeptutor.access.account import account_context
    from deeptutor.agents.loop import agent_loop, pipeline
    from deeptutor.core.context import UnifiedContext
    from deeptutor.services.llm.config import LLMConfig

    captured = {}

    class Loop:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        async def run(self):
            return {}

    monkeypatch.delenv("DEEPTUTOR_CHAT_ENGINE", raising=False)
    monkeypatch.setattr(
        pipeline,
        "get_llm_config",
        lambda: LLMConfig(
            model="gpt-4o", api_key="synthetic", base_url="http://model.test", binding="openai"
        ),
    )
    monkeypatch.setattr(pipeline.AgenticLoopPipeline, "_build_openai_client", lambda self: None)
    monkeypatch.setattr(agent_loop, "AgentLoop", Loop)

    async def run(uid):
        captured.clear()
        with account_context(uid):
            context = UnifiedContext(user_message="hello", knowledge_bases=["mine"])
            await pipeline.AgenticLoopPipeline(language="en").run(context, None)
        offered = {schema["function"]["name"] for schema in captured["tool_schemas"] or []}
        return offered | set(captured["enabled_tools"])

    yield run
    await client.aclose()


def _owned(kind, tools):
    prefix = {
        "subagent": "consult_subagent",
        "obsidian": "obsidian_",
        "marginnote4": "marginnote_",
        "ima": "ima_",
    }[kind]
    return {name for name in tools if name.startswith(prefix)}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["subagent", "obsidian"])
async def test_student_record_of_a_server_folder_mounts_nothing(mounted, owner_files, kind):
    """A student's own record must not open the server's folders or run its agents."""
    _record(owner_files, "d", **_entry(kind))
    tools = await mounted("d")
    assert tools
    assert not _owned(kind, tools)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["subagent", "obsidian"])
async def test_administrator_keeps_connected_libraries(mounted, owner_files, tmp_path, kind):
    _record(owner_files, "a", **_entry(kind, tmp_path))
    assert _owned(kind, await mounted("a"))


def _busy_reads(monkeypatch, category, times):
    """Refuse the first *times* access lookups the way a full or slow queue does."""
    real, left = casdoor_backend.LOCAL_READS.run, [times]

    def run(deadline, function, *args):
        if left[0]:
            left[0] -= 1
            raise Denied(category)
        return real(deadline, function, *args)

    monkeypatch.setattr(casdoor_backend.LOCAL_READS, "run", run)
    return left


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["saturated", "deadline"])
@pytest.mark.parametrize("kind", ["subagent", "obsidian", "marginnote4", "ima"])
async def test_busy_check_is_retried_before_tools_are_fixed(
    casdoor, owner_files, tmp_path, monkeypatch, kind, category
):
    """Nothing is granted while busy, and "busy" is not remembered as "not connected"."""
    from deeptutor.access.account import account_context
    from deeptutor.capabilities.registry import active_loop_capabilities
    from deeptutor.core.context import UnifiedContext

    _record(owner_files, "a", **_entry(kind, tmp_path))
    left = _busy_reads(monkeypatch, category, 10_000)
    context = UnifiedContext(user_message="hello", knowledge_bases=["mine"])

    def active():
        with account_context("a"):
            return {capability.name for capability in active_loop_capabilities(context)}


    assert kind not in await asyncio.to_thread(active)
    # The event loop refuses checks; that refusal must not become the answer.
    assert kind not in active()
    left[0] = 0
    assert kind in await asyncio.to_thread(active)
    assert kind in active()


@pytest.mark.asyncio
async def test_turn_recovers_a_library_whose_first_checks_were_busy(
    mounted, owner_files, tmp_path, monkeypatch
):
    from deeptutor.agents.loop.pipeline import AgenticLoopPipeline

    _record(owner_files, "a", **_entry("obsidian", tmp_path))
    left = _busy_reads(monkeypatch, "saturated", 10_000)
    prepare = AgenticLoopPipeline._prepare_kb_manifests

    async def then_free(self, context):
        await prepare(self, context)
        left[0] = 0

    monkeypatch.setattr(AgenticLoopPipeline, "_prepare_kb_manifests", then_free)
    assert _owned("obsidian", await mounted("a"))


@pytest.mark.asyncio
async def test_a_library_denied_for_good_is_asked_once(casdoor, owner_files, monkeypatch):

    from deeptutor.access.account import account_context
    from deeptutor.capabilities.registry import active_loop_capabilities
    from deeptutor.core.context import UnifiedContext

    context = UnifiedContext(user_message="hello", knowledge_bases=["admin:kb:hidden"])
    asked, resolve = [], casdoor.resolve

    def counting(*args, **kwargs):
        asked.append(args)
        return resolve(*args, **kwargs)

    monkeypatch.setattr(casdoor, "resolve", counting)

    def look():
        with account_context("d"):
            active_loop_capabilities(context)

    await asyncio.to_thread(look)
    await asyncio.to_thread(look)
    look()
    assert len(asked) == 1


@pytest.mark.asyncio
async def test_marginnote_chat_pairing_and_sync_open_one_store(
    casdoor, client, owner_files, tmp_path, monkeypatch
):
    """A recorded ``db_path`` moves none of them, so a paired device can sync."""

    from deeptutor.access.account import account_context
    from deeptutor.api.main import app
    from deeptutor.capabilities.marginnote4.binding import marginnote_binding
    from deeptutor.capabilities.marginnote4.store import MarginNoteStore
    from deeptutor.core.context import UnifiedContext
    from deeptutor.services.path_service import PathService
    from tests.account_fixtures import auth_headers

    monkeypatch.setattr(PathService, "_instance", PathService(workspace_root=owner_files))
    pinned = tmp_path / "elsewhere.db"
    _record(owner_files, "a", type="marginnote4", db_path=str(pinned))
    with account_context("a"):
        session = auth_headers()
    library = {"X-MN4-KB": "account:kb:mine"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=library
    ) as http:
        paired = await http.post("/api/marginnote4/pair", json={}, headers=session)
        assert paired.status_code == 200, paired.text
        device = paired.json()
        synced = await http.post(
            "/api/marginnote4/sync",
            json={"objects": [{"object_id": "o1", "object_type": "note", "title": "T"}]},
            headers={"Authorization": f"MarginNote {device['device_id']}:{device['token']}"},
        )
        assert synced.status_code == 200, synced.text

    context = UnifiedContext(user_message="hello", knowledge_bases=["account:kb:mine"])

    def bound():
        with account_context("a"):
            return marginnote_binding(context)

    binding = await asyncio.to_thread(bound)
    assert MarginNoteStore(binding["db_path"]).count() == 1
    assert not pinned.exists()
    await client.aclose()
