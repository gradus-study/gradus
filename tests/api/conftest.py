"""Explicit stored account context for API unit tests that bypass route authentication."""

import pytest
import pytest_asyncio

from tests.multi_user.conftest import (
    make_user as make_user,
)
from tests.multi_user.conftest import (
    mu_isolated_root as mu_isolated_root,
)
from tests.multi_user.conftest import (
    seed_user as seed_user,
)


@pytest.fixture(autouse=True)
def api_account_context(request, make_user):
    if request.node.path.name == "test_no_principal.py" or request.node.get_closest_marker(
        "no_account"
    ):
        yield
        return
    from deeptutor.multi_user.paths import user_context
    from deeptutor.services.workspace.context import WorkspaceScope, workspace_context

    user = make_user("test-admin", username="test-admin", role="admin")
    with (
        user_context(user),
        workspace_context(
            WorkspaceScope("", user.scope.root, user.scope.root / "user" / "workspace")
        ),
    ):
        yield


@pytest_asyncio.fixture
async def open_chat(monkeypatch, tmp_path, casdoor_models):
    """Opens conversations of the signed-in account through /ws; see ``tests/_support/chat.py``."""
    from deeptutor.services.auth import issue_session
    from deeptutor.services.llm.config import clear_llm_config_cache
    from deeptutor.services.storage.attachment_store import reset_attachment_store
    from tests._support.chat import Chat, model_catalog
    from tests._support.model_server import serve_models
    from tests.services.session.runtime_test_helpers import new_store

    casdoor_models(model_catalog())
    model, titles = serve_models(monkeypatch)
    # Looking for plugins among all packages of this machine takes longer than a turn.
    monkeypatch.setattr("deeptutor.plugins.registry.distributions", lambda: ())
    clear_llm_config_cache()
    reset_attachment_store()
    chats = []

    def open_one(*, tutor=None, store=None, account="test-admin", **options):
        store = store or new_store(tmp_path / "chat.db")
        chats.append(Chat(store, issue_session(account), model, titles, tutor, **options))
        return chats[-1]

    yield open_one
    model.may_finish.set()
    titles.may_finish.set()
    for chat in chats:
        await chat.close()
    clear_llm_config_cache()
    reset_attachment_store()
    assert model.unserved + titles.unserved == []


@pytest.fixture
def chat(open_chat):
    """A conversation with the product's own chat tutor."""
    return open_chat()


@pytest.fixture
def add_library():
    """Creates an empty library that the signed-in account can choose."""

    def add(name: str) -> None:
        from deeptutor.access.knowledge import current_kb_manager

        manager = current_kb_manager()
        (manager.base_dir / name).mkdir(parents=True)
        manager.register_knowledge_base(name)

    return add
