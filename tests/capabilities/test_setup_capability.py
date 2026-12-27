# Modified by the Gradus project, 2026.
"""Tests for the setup capability: what it may change, and what it must refuse.

Four properties are pinned here because each one fails silently if it breaks:

* **Probe before commit.** The chat model is one of the rows this capability
  writes. If a value were stored before being verified, a bad selection would
  leave the user in a conversation that can no longer answer — including the
  turn that would undo it. The test asserts the stored value is untouched after
  a failing probe, not merely that an error was returned.
* **Scope is enforced, not advertised.** Personal rows are per-user files;
  global rows are the shared deployment settings. A non-administrator writing a
  global row, or a partner writing anything, must be refused at the apply
  boundary rather than by prompt instruction.
* **Activation is objective.** An implicitly-mounted capability that fires on
  the model's sense of relevance shows up in unrelated conversations. The
  activation tests are the guard on that.
* **Coupled settings are reported.** ``interface.json`` inherits the reply
  language from the interface one, so changing the UI language moves a second
  setting. The apply result has to say so.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.agents._shared.tool_composition import ToolMountFlags, compose_enabled_tools
from deeptutor.capabilities import active_loop_capabilities, any_exclusive_capability_active
from deeptutor.capabilities.setup import SETUP_TOOL_NAMES, SetupCapability
from deeptutor.capabilities.setup.apply import apply_setting
from deeptutor.capabilities.setup.binding import message_signals_setup, setup_gaps
from deeptutor.capabilities.setup.jobs import run_job
from deeptutor.capabilities.setup.tools import (
    ApplySettingTool,
    InspectSetupTool,
    RequestCredentialTool,
    RunSetupJobTool,
)
from deeptutor.core.context import UnifiedContext
from deeptutor.runtime.registry.tool_registry import get_tool_registry
from deeptutor.services.config.settings_spec import setting_specs


@pytest.fixture
def isolated_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Route every settings read/write for this test into ``tmp_path``.

    Both roots are redirected because the two scopes genuinely live in
    different places: personal rows resolve through the path service, global
    rows through the runtime settings directory. A test that redirected only
    one would write the developer's real configuration.
    """
    from deeptutor.services.config import model_catalog, runtime_settings
    from deeptutor.services.path_service import PathService
    from deeptutor.services.settings import interface_settings
    from deeptutor.services.config.runtime_settings import RuntimeSettingsService

    user_root = tmp_path / "user"
    global_settings = tmp_path / "global" / "settings"
    global_settings.mkdir(parents=True, exist_ok=True)
    service = PathService(workspace_root=user_root)

    monkeypatch.setattr(interface_settings, "get_path_service", lambda: service)
    monkeypatch.setattr(model_catalog, "get_path_service", lambda: service)
    monkeypatch.setattr(
        runtime_settings,
        "get_runtime_settings_service",
        lambda: RuntimeSettingsService(global_settings, process_env={}),
    )
    return tmp_path


def _seed_catalog(tmp_path: Path, *, service: str, profile: str, model: str) -> None:
    """Write a catalog with one selectable model for ``service``."""
    from deeptutor.services.config.model_catalog import get_model_catalog_service

    catalog_service = get_model_catalog_service()
    catalog = catalog_service.load()
    catalog["services"][service] = {
        "active_profile_id": profile,
        "active_model_id": model,
        "profiles": [
            {
                "id": profile,
                "name": "Test profile",
                "binding": "openai",
                "base_url": "https://example.invalid/v1",
                "api_key": "sk-test",
                "models": [{"id": model, "name": model, "model": model}],
            }
        ],
    }
    catalog_service.save(catalog)


# ---------------------------------------------------------------------------
# Spec table
# ---------------------------------------------------------------------------


def test_every_spec_row_is_readable_and_offers_choices(isolated_settings: Path) -> None:
    specs = setting_specs()
    assert specs, "the spec table must not be empty"
    for key, spec in specs.items():
        assert spec.key == key
        assert spec.scope in {"personal", "global"}
        assert spec.effect in {"instant", "restart", "reindex"}
        assert spec.label and spec.summary
        spec.read()
        spec.choices()


@pytest.mark.asyncio
async def test_no_row_accepts_a_free_form_value(isolated_settings: Path) -> None:
    """Every row is an enumeration, which is what keeps secrets off this surface.

    ``request_credential`` exists because a key must never enter the model's
    context. That guarantee rests on the apply path refusing anything that is
    not one of the row's offered choices — if any row accepted arbitrary text,
    the model could be talked into writing a credential into it. Asserted per
    row rather than by naming suspicious keys, so a row added later is covered
    automatically.
    """
    for key in setting_specs():
        outcome = await apply_setting(key, "sk-arbitrary-free-form-value")
        assert not outcome.ok, f"{key} accepted a value it never offered"


# ---------------------------------------------------------------------------
# Apply: validation, scope, probe, rollback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_apply_personal_setting_persists(isolated_settings: Path) -> None:
    from deeptutor.services.settings.interface_settings import get_ui_settings

    outcome = await apply_setting("interface.theme", "dark")

    assert outcome.ok
    assert outcome.value == "dark"
    assert outcome.previous == "system"
    assert get_ui_settings()["theme"] == "dark"


@pytest.mark.asyncio
async def test_setup_can_select_malay_reply_language(isolated_settings: Path) -> None:
    from deeptutor.services.settings.interface_settings import get_ui_settings

    choices = setting_specs()["interface.response_language"].choices()
    assert "ms" in {choice.value for choice in choices}

    outcome = await apply_setting("interface.response_language", "ms")

    assert outcome.ok
    assert get_ui_settings()["response_language"] == "ms"


@pytest.mark.asyncio
async def test_apply_reports_a_coupled_setting(isolated_settings: Path) -> None:
    outcome = await apply_setting("interface.language", "zh")

    assert outcome.ok
    coupled = {effect.key for effect in outcome.side_effects}
    assert "interface.response_language" in coupled, (
        "changing the interface language also switches replies on a file that "
        "predates the split; the user has to be told"
    )


@pytest.mark.asyncio
async def test_apply_can_be_reverted_with_the_returned_previous(
    isolated_settings: Path,
) -> None:
    from deeptutor.services.settings.interface_settings import get_ui_settings

    forward = await apply_setting("interface.theme", "glass")
    back = await apply_setting("interface.theme", forward.previous)

    assert back.ok
    assert get_ui_settings()["theme"] == "system"


@pytest.mark.asyncio
async def test_apply_rejects_a_value_outside_the_offered_choices(
    isolated_settings: Path,
) -> None:
    from deeptutor.services.settings.interface_settings import get_ui_settings

    outcome = await apply_setting("interface.language", "klingon")

    assert not outcome.ok
    assert "not one of the available options" in outcome.error
    assert get_ui_settings()["language"] == "en"


@pytest.mark.asyncio
async def test_apply_rejects_an_unknown_key(isolated_settings: Path) -> None:
    outcome = await apply_setting("nope.nope", "x")

    assert not outcome.ok
    assert "Unknown setting" in outcome.error


@pytest.mark.asyncio
async def test_apply_rejects_a_removed_engine(
    isolated_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Removed engines cannot be selected through setup."""
    from deeptutor.services.config.runtime_settings import get_runtime_settings_service
    from deeptutor.services.parsing.engines import factory

    monkeypatch.setattr(factory, "is_engine_available", lambda name: name == "text_only")

    outcome = await apply_setting("document_parsing.engine", "docling")

    assert not outcome.ok
    stored = get_runtime_settings_service().load_document_parsing()
    assert stored["engine"] == "text_only"


@pytest.mark.asyncio
async def test_a_failing_probe_leaves_the_stored_value_untouched(
    isolated_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The self-lockout guard: an unreachable model is never committed."""
    _seed_catalog(isolated_settings, service="llm", profile="p1", model="m1")

    from deeptutor.services.config.model_catalog import get_model_catalog_service

    catalog_service = get_model_catalog_service()
    catalog = catalog_service.load()
    catalog["services"]["llm"]["profiles"][0]["models"].append(
        {"id": "m2", "name": "m2", "model": "m2"}
    )
    catalog_service.save(catalog)

    from deeptutor.services import llm as llm_service

    async def _reject_candidate(**_kwargs: Any) -> str:
        import httpx

        raise httpx.ConnectError(
            "connection refused", request=httpx.Request("POST", "https://model.test")
        )

    monkeypatch.setattr(llm_service, "complete", _reject_candidate)

    outcome = await apply_setting("catalog.llm", "p1::m2")

    assert not outcome.ok
    assert outcome.probe is not None and not outcome.probe.ok
    assert "connection" in outcome.error.lower()
    assert "Something went wrong" not in outcome.error
    stored = get_model_catalog_service().load()["services"]["llm"]
    assert stored["active_model_id"] == "m1", "a failed probe must not move the selection"


@pytest.mark.asyncio
async def test_a_passing_probe_commits(
    isolated_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_catalog(isolated_settings, service="llm", profile="p1", model="m1")

    from deeptutor.services.config.model_catalog import get_model_catalog_service

    catalog_service = get_model_catalog_service()
    catalog = catalog_service.load()
    catalog["services"]["llm"]["profiles"][0]["models"].append(
        {"id": "m2", "name": "m2", "model": "m2"}
    )
    catalog_service.save(catalog)

    probed: list[tuple[str, str]] = []

    from deeptutor.services import llm as llm_service

    async def _accept_candidate(**kwargs: Any) -> str:
        probed.append((kwargs["binding"], kwargs["model"]))
        return "OK"

    monkeypatch.setattr(llm_service, "complete", _accept_candidate)

    outcome = await apply_setting("catalog.llm", "p1::m2")

    assert outcome.ok, outcome.error
    assert probed == [("openai", "m2")], "the selected provider and model must both be probed"
    stored = get_model_catalog_service().load()["services"]["llm"]
    assert stored["active_model_id"] == "m2"


# ---------------------------------------------------------------------------
# Scope enforcement
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_non_admin_cannot_write_a_global_row(
    isolated_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.access import account

    monkeypatch.setattr(account, "get_current_user", lambda: SimpleNamespace(is_admin=False))

    outcome = await apply_setting("document_parsing.engine", "markitdown")

    assert not outcome.ok
    assert "administrator" in outcome.error


@pytest.mark.asyncio
async def test_a_non_admin_can_still_write_a_personal_row(
    isolated_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.access import account

    monkeypatch.setattr(account, "get_current_user", lambda: SimpleNamespace(is_admin=False))

    outcome = await apply_setting("interface.theme", "dark")

    assert outcome.ok


@pytest.mark.asyncio
async def test_run_setup_job_is_refused_for_a_non_admin(
    isolated_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Installing software changes the machine for every account on it."""
    from deeptutor.access import account

    monkeypatch.setattr(account, "get_current_user", lambda: SimpleNamespace(is_admin=False))

    result = await RunSetupJobTool().execute(action="install_engine", engine="docling")

    assert not result.success
    assert "administrator" in result.content


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_job_refuses_an_unknown_action(isolated_settings: Path) -> None:
    outcome = await run_job("rm_rf", "docling")

    assert not outcome.ok
    assert "Unknown setup job" in outcome.message


@pytest.mark.asyncio
async def test_run_job_refuses_an_engine_outside_the_install_allow_list(
    isolated_settings: Path,
) -> None:
    """The model names an engine id, never a package — the allow-list decides."""
    outcome = await run_job("install_engine", "requests")

    assert not outcome.ok
    assert "no one-step install" in outcome.message


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_inspect_reports_rows_gaps_and_jobs(isolated_settings: Path) -> None:
    result = await InspectSetupTool().execute()

    payload = json.loads(result.content)
    assert result.success
    assert {"settings", "gaps", "jobs_available"} <= set(payload)
    keys = {row["key"] for row in payload["settings"]}
    assert "interface.language" in keys
    assert "document_parsing.engine" in keys
    for row in payload["settings"]:
        assert "effect" in row and "scope" in row and "options" in row


@pytest.mark.asyncio
async def test_inspect_filters_by_area(isolated_settings: Path) -> None:
    result = await InspectSetupTool().execute(area="interface")

    payload = json.loads(result.content)
    assert {row["area"] for row in payload["settings"]} == {"interface"}


@pytest.mark.asyncio
async def test_apply_tool_marks_the_ui_slice_stale(isolated_settings: Path) -> None:
    """The frontend caches UI preferences; the result has to invalidate them."""
    result = await ApplySettingTool().execute(key="interface.theme", value="dark")

    assert result.success
    assert result.metadata.get("setup_applied") == {"key": "interface.theme"}


@pytest.mark.asyncio
async def test_credential_tool_hands_off_without_touching_the_secret(
    isolated_settings: Path,
) -> None:
    result = await RequestCredentialTool().execute(service="llm", reason="需要密钥")

    payload: dict[str, Any] = result.metadata["setup_credential"]
    assert result.success
    assert payload["settings_path"] == "/settings/llm"
    assert "api_key" not in result.content
    assert payload["reason"] == "需要密钥"


@pytest.mark.asyncio
async def test_credential_tool_rejects_an_unknown_service(isolated_settings: Path) -> None:
    result = await RequestCredentialTool().execute(service="mainframe")

    assert not result.success


# ---------------------------------------------------------------------------
# Activation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "把界面语言切成中文",
        "界面换成英文吧",
        "帮我配置一下 DeepTutor",
        "能不能换个解析引擎",
        "我想改用别的嵌入模型",
        "switch the chat model to something faster",
        "install a better pdf parser",
        "set up web search for me",
    ],
)
def test_activates_on_a_configuration_request(message: str) -> None:
    assert message_signals_setup(message)


@pytest.mark.parametrize(
    "message",
    [
        "这个配置文件太大了打不开",
        "change the subject please",
        "帮我总结这篇论文",
        "用中文回答我",
        "模型是怎么训练的？",
        "下载这篇论文的 PDF",
        "这个引擎的原理是什么",
        "search for papers about transformers",
        "解释一下 embedding 的原理",
        "",
    ],
)
def test_stays_out_of_unrelated_turns(message: str) -> None:
    assert not message_signals_setup(message)


def test_explicit_selection_activates_without_an_intent_match(
    isolated_settings: Path,
) -> None:
    context = UnifiedContext(
        user_message="hello",
        active_capability="setup",
        conversation_history=[{"role": "user", "content": "hi"}],
    )

    assert SetupCapability().is_active(context)


def test_capability_is_additive_not_exclusive() -> None:
    """A configuration request often arrives mid-task; the turn keeps its tools."""
    assert not getattr(SetupCapability(), "exclusive_tools", False)


def test_setup_tools_reach_the_turns_tool_surface(isolated_settings: Path) -> None:
    """The wiring test: registry → active capability → composed tool list.

    Registering the capability and registering its tools are two separate
    steps, and getting either wrong leaves the model with a prompt telling it
    to call tools it cannot see.
    """
    context = UnifiedContext(
        user_message="把界面语言切成中文",
        conversation_history=[{"role": "user", "content": "hi"}],
    )
    active = active_loop_capabilities(context)
    assert any(cap.name == "setup" for cap in active)

    composed = compose_enabled_tools(
        registry=get_tool_registry(),
        requested_tools=["web_search"],
        optional_whitelist=["web_search"],
        mount_flags=ToolMountFlags(),
        capability_owned=tuple(name for cap in active for name in cap.owned_tools),
        exclusive=any_exclusive_capability_active(context),
    )

    assert set(SETUP_TOOL_NAMES).issubset(composed)
    assert "web_search" in composed, "additive: the turn keeps its normal surface"


def test_setup_tools_stay_off_an_unrelated_turn(isolated_settings: Path) -> None:
    context = UnifiedContext(
        user_message="帮我总结这篇论文",
        conversation_history=[{"role": "user", "content": "hi"}],
    )
    active = active_loop_capabilities(context)

    assert not any(cap.name == "setup" for cap in active)
    composed = compose_enabled_tools(
        registry=get_tool_registry(),
        requested_tools=["web_search"],
        optional_whitelist=["web_search"],
        mount_flags=ToolMountFlags(),
        capability_owned=tuple(name for cap in active for name in cap.owned_tools),
        exclusive=any_exclusive_capability_active(context),
    )
    assert not set(SETUP_TOOL_NAMES) & set(composed)


def test_owned_tools_match_the_registered_names() -> None:
    assert SetupCapability().owned_tools == SETUP_TOOL_NAMES


# ---------------------------------------------------------------------------
# Robustness regressions — each of these was a real defect
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_hung_endpoint_cannot_hang_the_turn(
    isolated_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A probe is bounded by its own deadline, not the runtime's retry policy.

    The LLM runtime defaults to 8 retries with a 120s transport timeout each, so
    an endpoint that accepts the connection and then goes quiet would have kept
    a live chat turn waiting roughly a quarter of an hour before reporting a
    failure. The probe therefore sets its own deadline and disables retries.
    """
    import asyncio

    from deeptutor.services.config.settings_spec import get_setting_spec

    _seed_catalog(isolated_settings, service="llm", profile="p1", model="m1")
    seen: dict[str, Any] = {}

    async def _never_answers(*args: Any, **kwargs: Any) -> str:
        seen.update(kwargs)
        await asyncio.sleep(3600)
        return "unreachable"

    import deeptutor.services.llm as llm_module

    monkeypatch.setattr(llm_module, "complete", _never_answers)
    real_wait_for = asyncio.wait_for
    deadlines: list[float] = []

    async def short_probe_deadline(awaitable, timeout, *args, **kwargs):
        if timeout > 2:
            deadlines.append(timeout)
            timeout = 0.01
        return await real_wait_for(awaitable, timeout, *args, **kwargs)

    monkeypatch.setattr(asyncio, "wait_for", short_probe_deadline)
    spec = get_setting_spec("catalog.llm")
    assert spec is not None and spec.probe is not None
    result = await real_wait_for(spec.probe("p1::m1"), timeout=2)

    assert not result.ok
    assert "No response within" in result.detail
    assert seen.get("max_retries") == 0, "a probe must not inherit the runtime's 8 retries"
    assert len(deadlines) == 1
    assert deadlines[0] <= 60, "the probe must finish inside the turn's patience"


def test_the_first_run_offer_is_not_spent_by_an_ordinary_request(
    isolated_settings: Path,
) -> None:
    """Only an ``intro`` activation may consume the once-ever proactive offer.

    Marking it from every setup turn meant the first time a user asked for
    anything at all ("change the theme") the offer was silently used up, and an
    install that genuinely needed help was never offered any.
    """
    from deeptutor.capabilities.setup.binding import setup_activation

    capability = SetupCapability()
    asked = UnifiedContext(
        user_message="把界面主题换成暗色",
        conversation_history=[{"role": "user", "content": "hi"}],
    )
    assert setup_activation(asked) == "intent"
    capability.system_block(asked, language="zh", prompts={})

    fresh = UnifiedContext(user_message="你好", conversation_history=[])
    assert setup_activation(fresh) == "intro", "the first-run offer must still be available"


def test_the_first_run_offer_is_spent_once(isolated_settings: Path) -> None:
    from deeptutor.capabilities.setup.binding import setup_activation

    capability = SetupCapability()
    first = UnifiedContext(user_message="你好", conversation_history=[])
    assert setup_activation(first) == "intro"
    block = capability.system_block(first, language="en", prompts={})
    assert block is not None
    assert "first conversation" in block.content

    second = UnifiedContext(user_message="你好", conversation_history=[])
    assert setup_activation(second) == "", "the offer must not repeat every new chat"


def test_concurrent_preference_writes_do_not_lose_updates(isolated_settings: Path) -> None:
    """``interface.json`` is a read-modify-write on a shared document.

    Unlocked, twelve concurrent writers left two of their fields on disk — the
    rest were overwritten by whichever writer had read an older snapshot.
    """
    from concurrent.futures import ThreadPoolExecutor

    from deeptutor.services.settings.interface_settings import get_ui_settings, set_ui_setting

    def writer(index: int) -> None:
        for _ in range(20):
            set_ui_setting(f"probe_{index}", index)

    with ThreadPoolExecutor(max_workers=12) as executor:
        list(executor.map(writer, range(12)))

    settings = get_ui_settings()
    assert {f"probe_{i}" for i in range(12)} <= set(settings)
    assert all(settings[f"probe_{i}"] == i for i in range(12))


@pytest.mark.asyncio
async def test_unresolvable_identity_refuses_global_writes(
    isolated_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failing to resolve who is asking must not grant administrator rights."""
    from deeptutor.access import account

    def _explode() -> Any:
        raise RuntimeError("identity backend down")

    monkeypatch.setattr(account, "get_current_user", _explode)

    outcome = await apply_setting("document_parsing.engine", "markitdown")
    assert not outcome.ok
    assert "administrator" in outcome.error
    personal = await apply_setting("interface.theme", "dark")
    assert personal.ok, "personal rows stay reachable"


def test_setup_jobs_are_never_listed_twice(isolated_settings: Path) -> None:
    from deeptutor.capabilities.setup.jobs import available_jobs

    jobs = [(job["action"], job["engine"]) for job in available_jobs()]
    assert len(jobs) == len(set(jobs))


def test_system_block_names_the_installs_gaps(isolated_settings: Path) -> None:
    context = UnifiedContext(user_message="帮我配置一下 DeepTutor")

    block = SetupCapability().system_block(context, language="zh", prompts={})

    assert block is not None
    assert "missing" in block.content
    assert setup_gaps(), "a fresh install has gaps, so the block should list them"
