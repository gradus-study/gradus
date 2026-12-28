# Modified by the Gradus project, 2026.
"""
Root conftest — shared fixtures for the entire test suite.
"""

from __future__ import annotations

from copy import deepcopy
import logging
import os
from pathlib import Path
import re
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from deeptutor.core.capability_protocol import CapabilityManifest, TurnCapability
from deeptutor.core.context import Attachment, UnifiedContext
from deeptutor.runtime.stream_bus import StreamBus
from tests._support.ocr_incremental import reset_ocr_service as reset_ocr_service
from tests.multi_user.conftest import (
    make_user as make_user,
)
from tests.multi_user.conftest import (
    mu_isolated_root as mu_isolated_root,
)
from tests.multi_user.conftest import (
    seed_user as seed_user,
)

#: Operator overrides that runtime settings read from the process environment, the
#: tm-service connection, and provider keys, whose presence turns on outside calls
#: such as library query writing.
_RUNTIME_OVERRIDES = re.compile(
    r"DEEPTUTOR_(?!TEST_|CACHE_E2E$|PERF$).*|.*_API_KEY|TM_.*|AUTH_.*|CHAT_ATTACHMENT_.*"
    r"|CORS_ORIGINS?|IMA_CLIENT_ID|BACKEND_PORT|BACKEND_WORKERS|FRONTEND_PORT"
    r"|CHAT_PRIOR_IMAGE_REINJECT_MAX|DISABLE_SSL_VERIFY|PUBLIC_API_BASE"
    r"|NEXT_PUBLIC_API_BASE(_EXTERNAL)?"
)


def _drop_ambient_runtime_overrides() -> None:
    """Run every test as CI does, whatever the developer's shell exports.

    Tests that need a switch or a key set it themselves with ``monkeypatch.setenv``.
    Kept: ``DEEPTUTOR_TEST_*`` names the services a run may use, and
    ``DEEPTUTOR_CACHE_E2E`` and ``DEEPTUTOR_PERF`` opt in to slower test groups.
    """
    for name in [name for name in os.environ if _RUNTIME_OVERRIDES.fullmatch(name)]:
        del os.environ[name]


# Module level, so learning tests that import fixtures from here are covered too.
_drop_ambient_runtime_overrides()


@pytest.fixture(scope="session", autouse=True)
def _pdf_workers():
    from deeptutor.utils import pdf_backend

    yield
    pdf_backend.shutdown()


@pytest.fixture
def explicit_account(make_user, monkeypatch):
    """An explicit stored account for account-owned service and SDK tests."""
    from deeptutor.access.account import account_context

    user = make_user("test-admin", role="admin")
    monkeypatch.setenv("DEEPTUTOR_ACCOUNT_ID", user.id)
    with account_context(user.id):
        from deeptutor.multi_user.paths import get_account_path_service

        paths = get_account_path_service()
        paths.ensure_workspace_dir()
        yield user


@pytest.fixture
def casdoor_kbs(explicit_account, synthetic_casdoor):
    """Register only the synthetic libraries requested by a feature test."""
    from deeptutor.multi_user import paths
    from tests._support.libraries import create_library
    from tests.casdoor_fake import load_grant, save_grant

    def register(*names):
        root = paths.ADMIN_WORKSPACE_ROOT / "knowledge_bases"
        from deeptutor.knowledge.manager import KnowledgeBaseManager

        manager = KnowledgeBaseManager(base_dir=str(root))
        for name in names:
            create_library(manager, name)
        grant = load_grant(explicit_account.id)
        grant["knowledge_bases"] += [{"resource_id": f"admin:kb:{name}"} for name in names]
        save_grant(explicit_account.id, grant)

    return register


@pytest.fixture
def libraries(synthetic_casdoor, mu_isolated_root):
    """Real libraries, and grants of them to accounts that the test can take back."""
    from tests._support.libraries import Libraries

    return Libraries()


@pytest.fixture
def casdoor_models(synthetic_casdoor, mu_isolated_root):
    """Publish the model metadata a test explicitly authorizes through Casdoor."""
    import json

    from deeptutor.multi_user import paths

    def publish(catalog):
        path = paths.ADMIN_WORKSPACE_ROOT / "user" / "settings" / "model_catalog.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(catalog), encoding="utf-8")

    return publish


@pytest.fixture(autouse=True)
def _fresh_stream_registry(monkeypatch):
    """Keep other requests' leases out of each test's cleanup assertions.

    Do not clear leases during a test: stream cleanup tests must still detect
    leases left behind by their own requests.
    """
    from deeptutor.access import streams

    registry = streams.StreamRegistry()
    monkeypatch.setattr(streams, "registry", registry)
    monkeypatch.setattr("deeptutor.api.stream_guard.registry", registry)


@pytest.fixture(autouse=True)
def _fresh_jev_cooldowns(monkeypatch):
    """The cooldown is shared by the process; one test's failing JEV must not silence the next."""
    from deeptutor.services.jev import cooldown

    monkeypatch.setattr(cooldown, "_SHARED", {})


@pytest.fixture(autouse=True)
def _fake_upload_clock(monkeypatch):
    from deeptutor.services.session import unsent_uploads

    clock = SimpleNamespace(now=1_700_000_000.0)
    monkeypatch.setattr(unsent_uploads, "time", SimpleNamespace(time=lambda: clock.now))
    return clock


@pytest.fixture(autouse=True)
def service_account_context(request):
    """Service tests use a stored account; identity suites manage their own contexts."""
    relative = Path(os.path.relpath(request.node.path, Path(__file__).parent))
    if relative.parts[0] in {"access", "multi_user", "api"} or request.node.get_closest_marker(
        "no_account"
    ):
        yield
        return
    request.getfixturevalue("explicit_account")
    yield


@pytest.fixture(autouse=True)
def synthetic_casdoor(request, monkeypatch):
    """Service callers use the Casdoor boundary with synthetic policy and transport."""
    relative = Path(os.path.relpath(request.node.path, Path(__file__).parent))
    if relative.parts[0] == "access" or relative.name in {
        "test_oidc.py",
        "test_account_reconciliation.py",
    }:
        yield
        return
    from tests.casdoor_fake import install

    client = install(monkeypatch)
    from contextlib import contextmanager

    from deeptutor.access import provisioning

    @contextmanager
    def synthetic_publication(*_args, **_kwargs):
        yield

    monkeypatch.setattr(provisioning, "library_publication", synthetic_publication)
    yield
    client.close()


# ---------------------------------------------------------------------------
# Multi-user legacy migration guard
# ---------------------------------------------------------------------------


def _tree_snapshot(root: Path) -> frozenset[str]:
    if not root.is_dir():
        return frozenset()
    return frozenset(str(path) for path in root.rglob("*") if path.is_file())


#: Captured at import time — before any test can monkeypatch the roots — so the
#: guard below always watches the developer's real tree, whatever a test does.
_REAL_OWNER_SECRET_TREES: tuple[Path, ...] = ()
try:  # pragma: no cover - import-time wiring
    from deeptutor.multi_user.paths import SYSTEM_ROOT as _REAL_SYSTEM_ROOT

    _REAL_OWNER_SECRET_TREES = (
        _REAL_SYSTEM_ROOT / "user-secrets",
        _REAL_SYSTEM_ROOT / "user-mcp",
    )
except Exception:  # pragma: no cover
    pass


@pytest.fixture
def http_log_levels():
    """Undo the quieter HTTP logging that a script's ``main`` sets for its process."""
    loggers = [logging.getLogger(name) for name in ("httpx", "httpcore")]
    levels = [logger.level for logger in loggers]
    yield
    for logger, level in zip(loggers, levels, strict=True):
        logger.setLevel(level)


@pytest.fixture(autouse=True)
def _guard_real_owner_secrets():
    """A test must never write into the real per-account state trees.

    These hold OAuth refresh tokens and MCP credentials.
    A test that redirects ``ADMIN_WORKSPACE_ROOT`` but forgets
    ``SYSTEM_ROOT`` — or that calls ``monkeypatch.undo()`` and so reverts a
    fixture's redirection — lands here, and without this guard the failure is
    silent: the test passes while the developer's tree quietly grows files named
    after fixture users.
    """
    before = {root: _tree_snapshot(root) for root in _REAL_OWNER_SECRET_TREES}
    yield
    for root, snapshot in before.items():
        added = _tree_snapshot(root) - snapshot
        if added:
            for path in added:
                Path(path).unlink(missing_ok=True)
            pytest.fail(
                "test wrote into the real per-account state tree "
                f"{root}: {sorted(added)}. Redirect paths.SYSTEM_ROOT and "
                "paths.ADMIN_WORKSPACE_ROOT (see "
                "tests/services/codex_auth/test_credential_location.py)."
            )


@pytest.fixture(autouse=True)
def _isolate_codebuddy_login(monkeypatch):
    """Hide the developer's real CodeBuddy session from every test.

    The CodeBuddy provider reads the OAuth session the IDE plugin / CLI stores
    outside the repo, so without this a developer who is signed in gets
    different results than CI. Tests that exercise the signed-in path point the
    override at a fixture file.
    """
    from deeptutor.services import codebuddy_credentials

    monkeypatch.setenv(
        "DEEPTUTOR_CODEBUDDY_AUTH_FILE", str(Path("/nonexistent/codebuddy-auth.info"))
    )
    monkeypatch.setattr(
        codebuddy_credentials,
        "_local_storage_dir",
        lambda: Path("/nonexistent/codebuddy-local-storage"),
    )
    monkeypatch.delenv("CODEBUDDY_API_KEY", raising=False)
    monkeypatch.delenv("CODEBUDDY_BASE_URL", raising=False)
    monkeypatch.delenv("CODEBUDDY_INTERNET_ENVIRONMENT", raising=False)
    monkeypatch.delenv("DEEPTUTOR_CODEBUDDY_BACKEND", raising=False)
    yield


# ---------------------------------------------------------------------------
# StreamBus
# ---------------------------------------------------------------------------


@pytest.fixture
def stream_bus() -> StreamBus:
    """Fresh StreamBus for one test."""
    return StreamBus()


# ---------------------------------------------------------------------------
# UnifiedContext
# ---------------------------------------------------------------------------


@pytest.fixture
def minimal_context() -> UnifiedContext:
    """Context with just a user message."""
    return UnifiedContext(
        session_id="test-session",
        user_message="Hello",
        language="en",
    )


@pytest.fixture
def rich_context() -> UnifiedContext:
    """Context with attachments, tools, KB, and metadata."""
    return UnifiedContext(
        session_id="test-session",
        user_message="Explain RAG",
        conversation_history=[
            {"role": "user", "content": "What is AI?"},
            {"role": "assistant", "content": "AI is..."},
        ],
        enabled_tools=["rag", "web_search"],
        active_capability="chat",
        knowledge_bases=["my-kb"],
        attachments=[Attachment(type="image", url="https://img.png")],
        config_overrides={"temperature": 0.7},
        language="en",
        metadata={"turn_id": "t-1"},
    )


# ---------------------------------------------------------------------------
# SQLiteSessionStore (in-memory / tmp)
# ---------------------------------------------------------------------------


@pytest.fixture
def tmp_db_path(tmp_path: Path) -> Path:
    """Temporary database file path."""
    return tmp_path / "test_chat.db"


@pytest.fixture
def sqlite_store(tmp_db_path: Path):
    """SQLiteSessionStore backed by a temp file."""
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    return SQLiteSessionStore(db_path=tmp_db_path)


# ---------------------------------------------------------------------------
# Fake / stub capability
# ---------------------------------------------------------------------------


class _StubCapability(TurnCapability):
    """Capability that emits one content event and returns."""

    manifest = CapabilityManifest(
        name="stub",
        description="Stub for testing.",
        stages=["responding"],
    )

    async def run(self, context: UnifiedContext, stream: StreamBus) -> None:
        await stream.content("stub response", source=self.name)


@pytest.fixture
def stub_capability() -> _StubCapability:
    return _StubCapability()


# ---------------------------------------------------------------------------
# Fake LLM helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_llm_config() -> MagicMock:
    """MagicMock mimicking LLMConfig with common defaults."""
    cfg = MagicMock()
    cfg.model = "gpt-4o-mini"
    cfg.max_tokens = 4096
    cfg.temperature = 0.7
    cfg.api_key = "sk-test"
    cfg.api_base = "https://api.openai.com/v1"
    return cfg


@pytest.fixture(autouse=True)
def _isolate_llm_config(request, monkeypatch):
    """Give every test the same resolved LLM config, and no cache to inherit.

    ``get_llm_config`` memoises into a module-level ``_LLM_CONFIG_CACHE``, so
    whichever test resolved first decided what every later test saw. Anything
    constructed at import-or-init time off that config — ``QuestionPipeline``
    is one — therefore passed only when some earlier test had already filled
    the cache: run the suite in a different order and it raised
    ``LLMConfigError`` instead. It also meant a developer with a model
    configured and CI without one were running different tests.

    Resolve to a fixed fake and clear the cache on both sides. Tests that
    exercise resolution itself patch ``resolve_llm_runtime_config`` again,
    which wins over this one.
    """
    from deeptutor.services.config.provider_runtime import ResolvedLLMConfig
    from deeptutor.services.llm import config as llm_config_module

    if "real_llm_resolver" in request.keywords:
        # Resolution is what this test is checking. Still clear the cache on
        # both sides so it neither inherits nor leaves one.
        llm_config_module._LLM_CONFIG_CACHE = None
        yield
        llm_config_module._LLM_CONFIG_CACHE = None
        return

    def _resolve(*_args, **_kwargs) -> ResolvedLLMConfig:
        return ResolvedLLMConfig(
            model="gpt-4o-mini",
            provider_name="openai",
            provider_mode="direct",
            binding="openai",
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
            effective_url="https://api.openai.com/v1",
            context_window=128000,
        )

    monkeypatch.setattr(llm_config_module, "resolve_llm_runtime_config", _resolve)
    monkeypatch.setattr(llm_config_module, "_LLM_CONFIG_CACHE", None)
    yield
    llm_config_module._LLM_CONFIG_CACHE = None


@pytest.fixture(autouse=True)
def _isolate_application_container():
    """No test inherits the process-wide container another test built.

    ``get_application_container`` lazily builds once and keeps the result in a
    module global, so the first test to reach it chose the coordinator backend
    for every test after it. A run where that first test had redis settings in
    scope left every later ``start()`` raising "Turn coordination backend is
    unavailable" — including tests asserting on an entirely different error.
    """
    from deeptutor.app import container as container_module

    container_module._default_container = None
    yield
    container_module._default_container = None


@pytest.fixture(autouse=True)
def _restore_catalog_capability_overrides():
    """Catalog resolution must not leave model declarations for the next test."""
    from deeptutor.services.llm import capabilities

    with capabilities._catalog_overrides_lock:
        before = deepcopy(capabilities._CATALOG_OVERRIDES)
    yield
    with capabilities._catalog_overrides_lock:
        capabilities._CATALOG_OVERRIDES.clear()
        capabilities._CATALOG_OVERRIDES.update(before)


@pytest.fixture(autouse=True)
def _restore_process_env():
    """Undo environment a test left behind outside monkeypatch's reach.

    ``monkeypatch.setenv`` is restored for you; a production code path that
    assigns ``os.environ`` directly is not. Deployment scripts may export
    ``DEEPTUTOR_HOME`` that way to hand the runtime home to its children, so
    every launcher test left the variable pointing at its own ``tmp_path``.
    The directory is deleted at teardown but the variable is not, and each of
    the eight tests that shell out to ``sys.executable`` then ran against a
    home that no longer exists — creating default settings, and logging that
    it did onto the stdout the parent was trying to parse.
    """
    before = dict(os.environ)
    yield
    if os.environ != before:
        os.environ.clear()
        os.environ.update(before)


@pytest.fixture(autouse=True)
def _isolate_usage_ledger(monkeypatch, tmp_path):
    """Mocked model calls must never enter the developer's real usage totals."""
    from deeptutor.services.llm import usage_ledger

    monkeypatch.setattr(usage_ledger, "ledger_path", lambda: tmp_path / "usage.sqlite3")


@pytest.fixture(autouse=True)
def _isolate_web_search_quota(monkeypatch, tmp_path):
    """No test may spend the developer's search quota, count into it, or inherit a pause."""
    from deeptutor.services.search import quota

    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setattr(quota, "usage_file", lambda: tmp_path / "search_usage.json")
    monkeypatch.setattr(quota, "PAUSES", quota.Pauses())
    yield
    # A search that was given up is counted when it ends: before the next test, in this file.
    for thread in threading.enumerate():
        if thread.name == "web-search":
            thread.join(timeout=10)


@pytest.fixture(autouse=True)
def _isolate_ocr_secret_store(monkeypatch, tmp_path):
    """A test must never read (or write) the developer's stored OCR cloud keys.

    The cloud engines resolve ``MINERU_API_KEY`` / ``PADDLE_OCR_TOKEN`` from
    ``ocr_secrets.json`` before the environment, so a file left by a local admin
    session would make env-only tests call a real vendor with a real key.
    """
    monkeypatch.setenv("DEEPTUTOR_OCR_SECRETS_FILE", str(tmp_path / "ocr_secrets.json"))
