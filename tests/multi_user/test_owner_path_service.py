# Modified by the Gradus project, 2026.
"""Owner resolution for scopes that are not people.

A partner runs as a synthetic user: it owns a workspace but never an account.
Assets keyed to an account — OAuth credentials above all — must therefore
resolve to the human who owns the partner (#711), while workspace-keyed assets
(rag, skills, notebooks) stay with the partner itself.
"""

from __future__ import annotations

import pytest

from deeptutor.access import Unauthenticated
from deeptutor.multi_user.paths import (
    current_owner_id,
    get_current_path_service,
    get_owner_path_service,
    get_owner_secrets_dir,
)


def test_a_person_owns_themselves(mu_isolated_root, as_user) -> None:
    with as_user("u_alice"):
        assert get_owner_path_service().get_user_root() == (
            get_current_path_service().get_user_root()
        )


def test_no_active_scope_is_denied(mu_isolated_root) -> None:
    with pytest.raises(Unauthenticated):
        get_owner_path_service()


def test_verified_admin_keeps_the_shared_owner_storage_key(mu_isolated_root, make_user) -> None:
    from deeptutor.access.account import account_context
    from deeptutor.multi_user.models import LOCAL_ADMIN_ID

    admin = make_user("stored-admin", role="admin")
    with account_context(admin.id):
        assert current_owner_id() == LOCAL_ADMIN_ID
        assert get_owner_secrets_dir().name == LOCAL_ADMIN_ID


def test_missing_identity_cannot_resolve_shared_owner_storage(mu_isolated_root) -> None:
    with pytest.raises(Unauthenticated):
        current_owner_id()


def test_verified_admin_reads_existing_shared_secrets_and_personal_mcp(
    mu_isolated_root, make_user
) -> None:
    from deeptutor.access.account import account_context
    from deeptutor.services.mcp.secrets import resolve_references, secret_reference, store_secrets
    from deeptutor.services.mcp.user_config import load_user_mcp_config, user_mcp_path

    admin = make_user("actual-admin", role="admin")
    other_admin = make_user("another-admin", role="admin")
    with account_context(admin.id):
        store_secrets(current_owner_id(), "fixture", {"key": "synthetic-existing-secret"})
        config = user_mcp_path(current_owner_id())
        config.write_text(
            '{"servers":{"existing":{"transport":"sse","url":"https://mcp.example.test/sse"}}}'
        )
    with account_context(other_admin.id):
        assert resolve_references(current_owner_id(), secret_reference("fixture", "key")) == (
            "synthetic-existing-secret"
        )
        loaded = load_user_mcp_config(current_owner_id())
        assert "existing" in loaded.config.servers
        assert loaded.rejected == []
        assert loaded.settings_notice is None
