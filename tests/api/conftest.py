"""Explicit stored account context for API unit tests that bypass route authentication."""

import pytest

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
    with user_context(user), workspace_context(
        WorkspaceScope("", user.scope.root, user.scope.root / "user" / "workspace")
    ):
        yield
