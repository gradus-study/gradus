from datetime import datetime

import pytest

from deeptutor.access import account
from deeptutor.access.account import AccountEvent, Principal
from deeptutor.multi_user import identity


def test_principal_lookup_uses_display_name_then_username(mu_isolated_root, seed_user):
    record = seed_user("stored-user")
    identity.set_display_name("stored-user", "Stored Name")

    assert account.principal_by_id(record["id"]) == Principal(record["id"], "Stored Name")
    assert account.principal_by_id("missing-account") is None

    fallback = seed_user("fallback-user")
    assert account.principal_by_id(fallback["id"]) == Principal(fallback["id"], "fallback-user")


def test_current_principal_wraps_request_user(as_user, seed_user):
    record = seed_user("request-user")
    with as_user(record["id"], username="request-user"):
        assert account.current_principal() == Principal(record["id"], "request-user")


def test_current_principal_denies_missing_identity(mu_isolated_root):
    with pytest.raises(account.Unauthenticated):
        account.current_principal()


def test_current_principal_denies_unknown_identity(mu_isolated_root):
    from deeptutor.multi_user.models import LOCAL_ADMIN_ID, CurrentUser
    from deeptutor.multi_user.paths import admin_scope, user_context

    unknown = CurrentUser(
        id=LOCAL_ADMIN_ID,
        username="local",
        role="admin",
        scope=admin_scope(),
    )
    with user_context(unknown):
        with pytest.raises(account.Unauthenticated):
            account.current_principal()


def test_identity_emits_created_and_deleted_once(mu_isolated_root):
    received: list[tuple[AccountEvent, str, str]] = []
    for event in AccountEvent:
        account.subscribe(
            event,
            lambda user_id, occurred_at, event=event: received.append(
                (event, user_id, occurred_at)
            ),
        )

    record = identity.save_user("event-user", "hash")
    identity.save_user("event-user", "updated-hash")
    assert identity.delete_user("event-user") is True
    assert identity.delete_user("event-user") is False

    assert [(event, user_id) for event, user_id, _ in received] == [
        (AccountEvent.created, record["id"]),
        (AccountEvent.deleted, record["id"]),
    ]
    assert all(
        datetime.fromisoformat(occurred_at).tzinfo is not None for _, _, occurred_at in received
    )





@pytest.mark.parametrize("event", [AccountEvent.created, AccountEvent.deleted])
def test_failing_event_handler_does_not_break_identity_write(event, mu_isolated_root, caplog):
    def broken_handler(*_):
        raise RuntimeError("boom")

    if event is AccountEvent.deleted:
        record = identity.save_user("handler-failure", "hash")
    account.subscribe(event, broken_handler)
    received = []
    account.subscribe(event, lambda *payload: received.append(payload))

    if event is AccountEvent.created:
        record = identity.save_user("handler-failure", "hash")
        assert identity.get_user_by_id(record["id"]) is not None
    else:
        assert identity.delete_user("handler-failure") is True
        assert identity.get_user_by_id(record["id"]) is None

    assert len(received) == 1
    assert received[0][0] == record["id"]
    assert f"Account event handler failed for {event.value}" in caplog.text
