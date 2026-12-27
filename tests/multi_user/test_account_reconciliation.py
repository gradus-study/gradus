"""Account lifecycle order and leader-owned reconciliation with synthetic providers."""

import asyncio
import base64
from contextlib import nullcontext
from contextvars import ContextVar
import json
from types import SimpleNamespace

import httpx
import pytest

from deeptutor.access import account_reconciliation as poll
from deeptutor.access import casdoor_grants, provisioning, streams
from deeptutor.access.account import account_context, get_current_user_or_none
from deeptutor.access.casdoor_client import Denied
from deeptutor.multi_user import application_sessions as sessions
from deeptutor.multi_user import identity
from deeptutor.services import auth


@pytest.mark.parametrize("failure", [False, True])
def test_enable_provider_precedes_local_and_never_restores_sessions(accounts, monkeypatch, failure):
    admin, user = accounts
    token = auth.issue_session(user.id)
    identity.set_disabled(user.id, True, sync_provider=False)

    def enable(user_id, *, actor):
        assert actor == admin.id and user_id == user.id
        assert identity.get_user_by_id(user.id)[1]["disabled"]
        if failure:
            raise provisioning.ProvisioningError("synthetic enable failure")

    monkeypatch.setattr(provisioning, "enable_account", enable)
    with account_context(admin.id):
        if failure:
            with pytest.raises(provisioning.ProvisioningError):
                identity.set_disabled(user.id, False)
        else:
            assert identity.set_disabled(user.id, False)
    assert identity.get_user_by_id(user.id)[1]["disabled"] is failure
    assert auth.decode_token(token) is None


@pytest.mark.parametrize(
    "failure", [None, "timeout", "verification", "missing", "deleted", "renamed"]
)
def test_enable_uses_writer_verifies_identity_and_audits(accounts, monkeypatch, caplog, failure):
    monkeypatch.setattr("deeptutor.access.entry.require", lambda *args: None)
    admin, user = accounts
    identity.set_disabled(user.id, True, sync_provider=False)
    for key, value in {
        "CASDOOR_INTERNAL_URL": "http://casdoor.invalid",
        "CASDOOR_ORGANIZATION": "gradus",
        "CASDOOR_PROVISION_APPLICATION": "writer",
        "CASDOOR_PROVISION_CLIENT_ID": "writer-id",
        "CASDOOR_PROVISION_CLIENT_SECRET": "synthetic-secret",
        "CASDOOR_MODEL_ID": "gradus/model-gradus",
    }.items():
        monkeypatch.setenv(key, value)
    state = {"owner": "gradus", "id": user.id, "name": "alice", "isForbidden": True}
    if failure == "deleted":
        state["isDeleted"] = True
    if failure == "renamed":
        state["name"] = "renamed"
    writes = []

    def request(req):
        if req.method == "POST":
            assert identity.get_user_by_id(user.id)[1]["disabled"]
            assert req.url.params["columns"] == "is_forbidden"
            assert json.loads(req.content)["isForbidden"] is False
            writes.append(req)
            if failure == "timeout":
                raise httpx.ReadTimeout("synthetic-secret")
            if failure != "verification":
                state["isForbidden"] = False
            return httpx.Response(200, json={"status": "ok", "data": "Affected"})
        return httpx.Response(
            200, json={"status": "ok", "data": None if failure == "missing" else state.copy()}
        )

    writer_class = provisioning.MigrationWriter
    monkeypatch.setattr(
        provisioning,
        "MigrationWriter",
        lambda config: writer_class(config, transport=httpx.MockTransport(request)),
    )
    with caplog.at_level("INFO"), account_context(admin.id):
        if failure:
            with pytest.raises(provisioning.ProvisioningError, match="retry"):
                identity.set_disabled(user.id, False)
        else:
            assert identity.set_disabled(user.id, False)
            assert identity.set_disabled(user.id, False)
    assert identity.get_user_by_id(user.id)[1]["disabled"] is bool(failure)
    assert len(writes) == (0 if failure in {"missing", "deleted", "renamed"} else 1)
    assert "enable-user" in caplog.text and "operator" in caplog.text
    assert "synthetic-secret" not in caplog.text


@pytest.mark.asyncio
async def test_admin_enable_route_and_student_denial(accounts, monkeypatch):
    from fastapi import FastAPI

    from deeptutor.access.account import reset_current_user, set_current_user
    from deeptutor.api.routers import multi_user as router
    from deeptutor.api.routers.auth import require_auth
    from deeptutor.services.auth import TokenPayload

    admin, user = accounts
    identity.set_disabled(user.id, True, sync_provider=False)
    calls = []

    def enable(user_id, *, actor):
        assert identity.get_user_by_id(user_id)[1]["disabled"]
        calls.append((user_id, actor))

    monkeypatch.setattr(provisioning, "enable_account", enable)
    app = FastAPI()
    app.include_router(router.router, prefix="/api")
    selected = admin

    async def auth_dependency():
        token = set_current_user(selected)
        try:
            yield TokenPayload(username=selected.username, role=selected.role, user_id=selected.id)
        finally:
            reset_current_user(token)

    app.dependency_overrides[require_auth] = auth_dependency
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        response = await client.post(f"/api/users/{user.id}/enable")
        assert response.status_code == 200 and response.json() == {"enabled": True}
        assert calls == [(user.id, admin.id)]
        assert not identity.get_user_by_id(user.id)[1]["disabled"]
        selected = user
        response = await client.post(f"/api/users/{admin.id}/enable")
        assert response.status_code == 403


@pytest.fixture
def accounts(make_user, monkeypatch):

    async def inline_thread(function, *args, **kwargs):
        return function(*args, **kwargs)

    # This sandbox cannot wake asyncio from executor threads.
    monkeypatch.setattr(asyncio, "to_thread", inline_thread)
    monkeypatch.setattr(casdoor_grants, "clearing_account", lambda *a, **kw: nullcontext())
    admin = make_user("operator", role="admin")
    user = make_user("target", username="alice")
    return admin, user


@pytest.mark.parametrize("operation", ["disable", "delete"])
@pytest.mark.parametrize("failure", [False, True])
def test_ordered_lifecycle_retains_deny_and_closes(accounts, monkeypatch, operation, failure):
    admin, user = accounts
    token = auth.issue_session(user.id)
    events = []

    def forbid(user_id, *, actor):
        assert actor == admin.id and user_id == user.id
        assert identity.get_user_by_id(user.id)[1]["disabled"] is True
        assert auth.decode_token(token) is None
        assert sessions.active_session(sessions.token_digest(token)) is None
        events.append("provider")
        if failure:
            raise provisioning.ProvisioningError(
                "Local account remains disabled; retry the Casdoor forbid",
                category="retry_required",
            )

    monkeypatch.setattr(provisioning, "forbid_account", forbid)
    monkeypatch.setattr(
        streams.registry, "revoke", lambda **kwargs: events.append(("close", kwargs))
    )

    def perform():
        with account_context(admin.id):
            return (
                identity.set_disabled(user.id, True)
                if operation == "disable"
                else identity.delete_user("alice")
            )

    if failure:
        with pytest.raises(provisioning.ProvisioningError, match="retry"):
            perform()
        assert identity.get_user_by_id(user.id)[1]["disabled"] is True
    else:
        assert perform()
        assert (identity.get_user_by_id(user.id) is None) == (operation == "delete")
    assert events == ["provider", ("close", {"user_id": user.id})]
    # Retry uses the same immutable id, including after a failed delete.
    if failure:
        monkeypatch.setattr(provisioning, "forbid_account", lambda *_args, **_kwargs: None)
        assert perform()





def test_authority_failure_does_not_prevent_local_deny(accounts, monkeypatch):
    from deeptutor.access import entry

    admin, user = accounts
    token = auth.issue_session(user.id)
    closed = []
    monkeypatch.setattr(streams.registry, "revoke", lambda **kw: closed.append(kw))

    def unavailable(*args, **kwargs):
        raise Denied("synthetic_authority_unavailable")

    monkeypatch.setattr(entry, "require", unavailable)
    with account_context(admin.id), pytest.raises(provisioning.ProvisioningError, match="retry"):
        identity.set_disabled(user.id, True)
    assert identity.get_user_by_id(user.id)[1]["disabled"]
    assert sessions.active_session(sessions.token_digest(token)) is None
    assert closed == [{"user_id": user.id}]


@pytest.mark.parametrize("failure", [False, True])
def test_provisioning_forbid_uses_writer_and_audits(accounts, monkeypatch, caplog, failure):
    monkeypatch.setattr("deeptutor.access.entry.require", lambda *args: None)
    admin, user = accounts
    values = {
        "CASDOOR_INTERNAL_URL": "https://provider.example",
        "CASDOOR_ORGANIZATION": "gradus",
        "CASDOOR_PROVISION_APPLICATION": "writer",
        "CASDOOR_PROVISION_CLIENT_ID": "synthetic-writer-id",
        "CASDOOR_PROVISION_CLIENT_SECRET": "synthetic-writer-credential",
        "CASDOOR_MODEL_ID": "gradus/model-gradus",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    state = {"id": user.id, "owner": "gradus", "name": "alice", "isForbidden": False}
    writes = []

    def request(req):
        expected = base64.b64encode(b"synthetic-writer-id:synthetic-writer-credential").decode()
        assert req.headers["authorization"] == "Basic " + expected
        if req.method == "POST":
            writes.append(req)
            assert req.url.params["columns"] == "is_forbidden"
            if failure:
                return httpx.Response(500, json={"status": "error"})
            state["isForbidden"] = True
            return httpx.Response(200, json={"status": "ok", "data": "Affected"})
        assert req.url.params["userId"] == user.id
        return httpx.Response(200, json={"status": "ok", "data": state.copy()})

    writer_class = provisioning.MigrationWriter
    monkeypatch.setattr(
        provisioning,
        "MigrationWriter",
        lambda config: writer_class(config, transport=httpx.MockTransport(request)),
    )
    with caplog.at_level("INFO"), account_context(admin.id):
        if failure:
            with pytest.raises(provisioning.ProvisioningError, match="retry"):
                provisioning.forbid_account(user.id, actor="operator")
        else:
            provisioning.forbid_account(user.id, actor="operator")
            provisioning.forbid_account(user.id, actor="operator")
    assert len(writes) == 1
    assert (
        "actor=operator" in caplog.text
        and "target=target" in caplog.text
        and "time=" in caplog.text
    )
    assert "synthetic-writer-credential" not in caplog.text
    assert ("outcome=retry_required" if failure else "outcome=verified") in caplog.text


class Provider:
    config = SimpleNamespace(organization="gradus")

    def __init__(self, states):
        self.states = states
        self.calls = []

    async def acall(self, operation, user_id, _deadline):
        assert operation == "get-user"
        assert get_current_user_or_none() is None
        self.calls.append(user_id)
        value = self.states[user_id]
        if isinstance(value, Exception):
            raise value
        return value


@pytest.mark.asyncio
async def test_poll_paged_ids_disabled_deleted_missing_never_reenabled(
    accounts, make_user, monkeypatch
):
    _, user = accounts
    deleted, missing, enabled, denied = [
        make_user(uid) for uid in ("deleted", "missing", "enabled", "already-denied")
    ]
    identity.set_disabled(denied.id, True, sync_provider=False)
    tokens = {item.id: auth.issue_session(item.id) for item in (user, deleted, missing, enabled)}
    states = {
        item.id: {"owner": "gradus", "id": item.id, "isForbidden": False}
        for item in (accounts[0], user, deleted, enabled, denied)
    }
    states[user.id]["isForbidden"] = True
    states[deleted.id]["isDeleted"] = True
    states[missing.id] = None
    provider = Provider(states)
    monkeypatch.setattr(poll, "PAGE_SIZE", 2)

    def no_write(*_args, **_kwargs):
        pytest.fail("reconciliation must not write to Casdoor")

    monkeypatch.setattr(provisioning, "forbid_account", no_write)
    await poll.reconcile_once(provider)
    for item in (user, deleted, missing):
        assert identity.get_user_by_id(item.id)[1]["disabled"] is True
        assert auth.decode_token(tokens[item.id]) is None
    assert auth.decode_token(tokens[enabled.id]) is not None
    assert denied.id not in provider.calls
    for item in (user, deleted, missing):
        states[item.id] = {"owner": "gradus", "id": item.id, "isForbidden": False}
    await poll.reconcile_once(provider)
    assert all(
        identity.get_user_by_id(item.id)[1]["disabled"] for item in (user, deleted, missing, denied)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state", [Denied("dependency"), {}, {"owner": "wrong", "id": "target", "isForbidden": True}]
)
async def test_poll_failure_does_not_claim_account_deleted(accounts, monkeypatch, state):
    admin, user = accounts
    await poll.reconcile_once(Provider({admin.id: Denied("dependency"), user.id: state}))
    assert identity.get_user_by_id(user.id)[1]["disabled"] is False





@pytest.mark.asyncio
async def test_scheduler_clears_context_starts_once_and_stops(accounts, monkeypatch):
    admin, _ = accounts
    marker = ContextVar("request-marker", default=None)
    marker.set("inherited")
    ran = asyncio.Event()
    service = poll.AccountReconciliation()

    async def run():
        assert get_current_user_or_none() is None and marker.get() is None
        ran.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(service, "_run", run)
    with account_context(admin.id):
        await service.start()
        task = service._task
        await service.start()
        assert service._task is task
    await asyncio.wait_for(ran.wait(), 3)
    await service.stop()
    assert task.done() and service._task is None
