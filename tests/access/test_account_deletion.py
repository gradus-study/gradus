# MIT-licensed project file (not derived from DeepTutor sources).
"""Deleting an account takes its permissions with it, and nobody else's.

Casdoor names the subject of a permission by login name, so whatever a deleted account leaves
there belongs to the next account of that name.
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import sqlite3
import threading

import httpx
import pytest

from deeptutor.access import casdoor_grants, library, provisioning
from deeptutor.access.account import account_context
from deeptutor.access.provisioning import MigrationWriter, ProvisioningError
from deeptutor.multi_user import identity
from tests.access.test_casdoor_grants import grant, permission

FORBID = provisioning.forbid_account
CLEARING = casdoor_grants.clearing_account
WRITES = {"add-permission", "delete-permission", "update-permission", "update-role", "update-user"}


class Provider:
    """The parts of Casdoor that hold what an account may do."""

    def __init__(self) -> None:
        self.users: dict[str, dict] = {}
        self.permissions: list[dict] = []
        self.roles = [
            {"owner": "gradus", "name": name, "displayName": name, "users": [], "isEnabled": True}
            for name in ("admin", "user")
        ]
        self.writes: list[str] = []
        self.before_write = lambda operation: None
        self.ignores_groups = False
        # What to answer to an operation instead of carrying it out.
        self.answers: dict[str, object] = {}

    def add_user(self, user_id: str, name: str) -> None:
        self.users[user_id] = {
            "owner": "gradus",
            "id": user_id,
            "name": name,
            "groups": ["gradus/all-users", "gradus/default-standard"],
            "isForbidden": False,
            "isDeleted": False,
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        operation = request.url.path.removeprefix("/api/")
        params = request.url.params
        body = json.loads(request.content) if request.content else {}
        if operation in WRITES:
            self.before_write(operation)
            self.writes.append(operation)
        data, total = "Affected", None
        if operation in self.answers:
            data = self.answers[operation]
        elif operation == "get-user":
            data = self.users.get(params.get("userId")) or next(
                (u for u in self.users.values() if "gradus/" + u["name"] == params.get("id")), None
            )
        elif operation == "get-roles":
            data = self.roles
        elif operation == "get-permissions":
            wanted = params.get("value", "")
            data = [r for r in self.permissions if wanted in " ".join(r.get("users", []))]
            total = len(data)
        elif operation == "add-permission":
            self.permissions.append(body)
        elif operation == "delete-permission":
            kept = [row for row in self.permissions if row["name"] != body["name"]]
            data = "Affected" if len(kept) < len(self.permissions) else "Unaffected"
            self.permissions = kept
        elif operation in {"update-permission", "update-role"}:
            rows = self.permissions if operation == "update-permission" else self.roles
            # The real one writes every column, so what the request leaves out is lost.
            index = next(i for i, r in enumerate(rows) if "gradus/" + r["name"] == params["id"])
            rows[index] = body
        elif operation == "update-user":
            user = next(u for u in self.users.values() if "gradus/" + u["name"] == params["id"])
            column = {"is_forbidden": "isForbidden", "groups": "groups"}[params["columns"]]
            if not (column == "groups" and self.ignores_groups):
                user[column] = body[column]
        return httpx.Response(
            200, json={"status": "ok", "data": deepcopy(data), "data2": total}, request=request
        )

    def naming(self, subject: str) -> list[str]:
        """Everything that still gives this subject something or takes it away."""
        return [
            r["name"] for r in (*self.permissions, *self.roles) if subject in r.get("users", [])
        ]


@pytest.fixture
def provider(mu_isolated_root, monkeypatch):
    provider = Provider()
    for key, value in {
        "CASDOOR_INTERNAL_URL": "http://casdoor.invalid",
        "CASDOOR_ORGANIZATION": "gradus",
        "CASDOOR_PROVISION_APPLICATION": "writer",
        "CASDOOR_PROVISION_CLIENT_ID": "writer-id",
        "CASDOOR_PROVISION_CLIENT_SECRET": "credential",
        "CASDOOR_MODEL_ID": "gradus/model-gradus",
    }.items():
        monkeypatch.setenv(key, value)
    connect = MigrationWriter.__init__

    def init(self, config, *, transport=None):
        connect(self, config, transport=httpx.MockTransport(provider))

    monkeypatch.setattr(MigrationWriter, "__init__", init)
    monkeypatch.setattr(provisioning, "forbid_account", FORBID)
    monkeypatch.setattr(casdoor_grants, "clearing_account", CLEARING)
    monkeypatch.setattr("deeptutor.access.entry.require", lambda *args: None)
    monkeypatch.setattr(casdoor_grants, "_available", lambda *args: True)
    return provider


@pytest.fixture
def people(provider):
    """An administrator and two students, one with a name that begins like the other's."""
    ids = {}
    for name, role in (("boss", "admin"), ("alice", "user"), ("alice-b", "user")):
        ids[name] = identity.save_user(name, "hash", role=role)["id"]
        provider.add_user(ids[name], name)
    return ids


def delete(people, name="alice"):
    with account_context(people["boss"]):
        return identity.delete_user(name)


def test_the_next_account_of_the_name_starts_without_the_old_permissions(provider, people):
    provider.permissions = [
        permission("default", "tool:brainstorm", groups=["gradus/default-standard"]),
        permission("others", "tool:reason", users=["gradus/alice-b"]),
    ]
    casdoor_grants.save_grant(
        people["alice"], grant(enabled_tools=["web_search"], exec_enabled=True), actor="boss"
    )
    provider.roles[0]["users"] = ["gradus/boss", "gradus/alice"]
    admins = deepcopy(provider.roles[0])
    assert len(provider.naming("gradus/alice")) > 3

    assert delete(people)

    assert provider.naming("gradus/alice") == []
    assert [row["name"] for row in provider.permissions] == ["default", "others"]
    assert provider.roles[0] == admins | {"users": ["gradus/boss"]}
    old = provider.users.pop(people["alice"])
    assert (old["isForbidden"], old["groups"]) == (True, [])

    again = identity.save_user("alice", "hash")["id"]
    provider.add_user(again, "alice")
    assert not casdoor_grants.has_individual_grant(again)
    assert casdoor_grants.load_grant(again)["enabled_tools"] == ["brainstorm"]


def test_an_account_whose_name_casdoor_cannot_hold_is_cleared_too(provider, people):
    user_id = identity.save_user("学生", "hash")["id"]
    name = "u-" + hashlib.sha256(user_id.encode()).hexdigest()[:24]
    provider.add_user(user_id, name)
    casdoor_grants.save_grant(user_id, grant(enabled_tools=["web_search"]), actor="boss")
    assert provider.naming("gradus/" + name)
    assert delete(people, "学生")
    assert provider.naming("gradus/" + name) == []


def test_the_default_permissions_can_be_edited_after_a_deletion(provider, people):
    casdoor_grants.save_grant(people["alice"], grant(enabled_tools=["reason"]), actor="boss")
    assert delete(people)
    casdoor_grants.save_default_grant(grant(enabled_tools=["web_search"]), actor="boss")
    tools = [row for row in provider.permissions if row["resources"] == ["tool:web_search"]]
    assert [row["groups"] for row in tools] == [["gradus/default-standard"]]


@pytest.mark.parametrize("effect", ["Allow", "Deny"])
def test_a_permission_for_several_accounts_stays_for_the_others(provider, people, effect):
    shared = permission(
        "shared", "knowledge_base:x", users=["gradus/alice", "gradus/alice-b"], effect=effect
    )
    provider.permissions = [
        shared,
        permission("grouped", "tool:x", users=["gradus/alice"], groups=["gradus/class"]),
        permission("other app", "tool:x", users=["gradus/alice"], model="gradus/other"),
    ]
    assert delete(people)
    rows = {row["name"]: row for row in provider.permissions}
    assert rows["shared"] == shared | {"users": ["gradus/alice-b"]}
    assert (rows["grouped"]["users"], rows["grouped"]["groups"]) == ([], ["gradus/class"])
    assert rows["other app"]["users"] == ["gradus/alice"]


def test_libraries_shared_with_others_and_their_permissions_stay(provider, people):
    mine = "knowledge_base:account%3A" + people["alice"] + "%3Akb%3Anotes"
    row = permission("lent-library-access", mine, users=["gradus/alice-b"], actions=["read"])
    provider.permissions = [deepcopy(row)]
    folder = identity.AUTH_DIR.parents[1] / "users" / people["alice"] / "knowledge_bases"
    folder.mkdir(parents=True)
    (folder / "notes.txt").write_text("notes")
    assert delete(people)
    assert provider.permissions == [row]
    assert (folder / "notes.txt").read_text() == "notes"


@pytest.mark.parametrize(
    "operation,message",
    [
        ("update-user", "Local account remains disabled"),
        ("update-role", "keeps its permissions; delete it again"),
        ("update-permission", "keeps its permissions; delete it again"),
        ("delete-permission", "keeps its permissions; delete it again"),
    ],
)
def test_a_deletion_cut_short_is_finished_by_repeating_it(provider, people, operation, message):
    provider.permissions = [
        permission("one", "tool:one", users=["gradus/alice"]),
        permission("two", "tool:two", users=["gradus/alice", "gradus/alice-b"]),
    ]
    provider.roles[0]["users"] = ["gradus/boss", "gradus/alice"]

    def fail(current):
        if current == operation:
            raise httpx.ConnectError("synthetic outage")

    provider.before_write = fail
    with pytest.raises(ProvisioningError) as caught:
        delete(people)
    assert caught.value.category == "retry_required"
    assert message in str(caught.value)
    # Still there to delete again, and shut out meanwhile.
    assert identity.get_user("alice")["disabled"] is True

    provider.before_write = lambda current: None
    assert delete(people)
    assert identity.get_user("alice") is None
    assert provider.naming("gradus/alice") == []
    assert provider.naming("gradus/alice-b") == ["two"]
    writes = len(provider.writes)
    assert delete(people) is False
    assert len(provider.writes) == writes


def test_a_deletion_cut_short_never_leaves_more_allowed_than_before(provider, people):
    """The administrator may enable the account again instead of deleting it."""
    provider.permissions = [
        permission("denied", "tool:web_search", users=["gradus/alice"], effect="Deny"),
        permission("allowed", "tool:*", users=["gradus/alice"]),
    ]

    def fail_second(operation):
        if operation == "delete-permission" and operation in provider.writes:
            raise httpx.ConnectError("synthetic outage")

    provider.before_write = fail_second
    with pytest.raises(ProvisioningError, match="keeps its permissions"):
        delete(people)
    assert provider.naming("gradus/alice") == ["denied"]


def test_a_denial_stays_while_the_default_groups_do(provider, people):
    provider.permissions = [
        permission("default", "tool:*", groups=["gradus/default-standard"]),
        permission("denied", "tool:web_search", users=["gradus/alice"], effect="Deny"),
    ]

    def fail_second(operation):
        # The first one shuts the account out.
        if operation == "update-user" and operation in provider.writes:
            raise httpx.ConnectError("synthetic outage")

    provider.before_write = fail_second
    with pytest.raises(ProvisioningError, match="keeps its permissions"):
        delete(people)
    groups = provider.users[people["alice"]]["groups"]
    assert groups == ["gradus/all-users", "gradus/default-standard"]
    assert provider.naming("gradus/alice") == ["denied"]

    provider.before_write = lambda operation: None
    assert delete(people)
    assert provider.users[people["alice"]]["groups"] == []
    assert provider.naming("gradus/alice") == []


def test_groups_that_casdoor_did_not_clear_keep_the_account(provider, people):
    provider.ignores_groups = True
    with pytest.raises(ProvisioningError, match="keeps its permissions"):
        delete(people)
    assert identity.get_user("alice")["disabled"] is True


@pytest.mark.parametrize("operation", ["delete-permission", "update-permission", "update-role"])
def test_a_removal_that_casdoor_only_claims_keeps_the_account(provider, people, operation):
    row = {
        "delete-permission": permission("one", "tool:one", users=["gradus/alice"]),
        "update-permission": permission("two", "tool:two", users=["gradus/alice", "gradus/bob"]),
    }.get(operation)
    if row:
        provider.permissions = [row]
    else:
        provider.roles[0]["users"] = ["gradus/boss", "gradus/alice"]
    left = provider.naming("gradus/alice")
    assert len(left) == 1
    provider.answers[operation] = "Affected"
    with pytest.raises(ProvisioningError, match="keeps its permissions") as caught:
        delete(people)
    assert caught.value.category == "retry_required"
    assert identity.get_user("alice")["disabled"] is True
    assert provider.naming("gradus/alice") == left

    provider.answers.clear()
    assert delete(people)
    assert provider.naming("gradus/alice") == []


def test_groups_given_back_during_the_deletion_keep_the_account(provider, people):
    provider.permissions = [permission("denied", "tool:x", users=["gradus/alice"], effect="Deny")]

    def give_back(operation):
        if operation == "delete-permission":
            provider.users[people["alice"]]["groups"] = ["gradus/default-standard"]

    provider.before_write = give_back
    with pytest.raises(ProvisioningError, match="keeps its permissions"):
        delete(people)
    assert identity.get_user("alice")["disabled"] is True


def test_a_denial_stays_if_casdoor_does_not_confirm_the_removal_before_it(provider, people):
    provider.permissions = [
        permission("denied", "tool:web_search", users=["gradus/alice"], effect="Deny"),
        permission("allowed", "tool:*", users=["gradus/alice", "gradus/alice-b"]),
    ]
    provider.answers["update-permission"] = "Unaffected"
    with pytest.raises(ProvisioningError, match="keeps its permissions"):
        delete(people)
    assert identity.get_user("alice")["disabled"] is True
    assert provider.naming("gradus/alice") == ["denied", "allowed"]


@pytest.mark.parametrize("roles", [{}, [{"users": []}]], ids=["no list", "a role without a name"])
def test_an_unreadable_list_of_roles_keeps_the_account(provider, people, roles):
    provider.permissions = [permission("one", "tool:one", users=["gradus/alice"])]
    provider.answers["get-roles"] = roles
    with pytest.raises(ProvisioningError, match="keeps its permissions"):
        delete(people)
    assert identity.get_user("alice")["disabled"] is True
    assert provider.naming("gradus/alice") == ["one"]


@pytest.mark.parametrize("field", ["id", "owner"])
def test_an_answer_about_somebody_else_does_not_confirm_the_deletion(provider, people, field):
    """Of the same name, so only the id or the organization tells them apart."""
    provider.permissions = [permission("one", "tool:one", users=["gradus/alice"])]

    def replace(operation):
        if operation == "delete-permission":
            provider.users[people["alice"]] |= {field: "other", "groups": []}

    provider.before_write = replace
    with pytest.raises(ProvisioningError, match="keeps its permissions"):
        delete(people)
    assert identity.get_user("alice")["disabled"] is True


def test_the_slower_of_two_deletions_finds_no_account(provider, people):
    from deeptutor.api.routers.auth import _delete_admin_user

    provider.permissions = [permission("one", "tool:one", users=["gradus/alice"])]
    faster = []

    def overtake(operation):
        provider.before_write = lambda current: None
        faster.append(_delete_admin_user("alice", None))

    provider.before_write = overtake
    with account_context(people["boss"]):
        assert _delete_admin_user("alice", None) == (404, "User not found")
    assert faster == [(200, "")]
    assert identity.get_user("alice") is None
    assert provider.permissions == []


@pytest.mark.parametrize("lock", ["system:default-editor", "user:alice"])
def test_a_deletion_that_waits_too_long_for_an_edit_can_be_repeated(
    provider, people, monkeypatch, lock
):
    """The next account of a batch is still deleted."""
    from deeptutor.api.routers.auth import _delete_admin_user

    scope, name = lock.split(":")
    connect = sqlite3.connect
    monkeypatch.setattr(
        casdoor_grants.sqlite3, "connect", lambda path, timeout: connect(path, timeout=0.05)
    )
    provider.permissions = [permission("one", "tool:one", users=["gradus/alice"])]
    with casdoor_grants._save_lock(people.get(name, name), scope=scope):
        with account_context(people["boss"]):
            assert _delete_admin_user("alice", None) == (
                503,
                "The account is disabled but keeps its permissions; delete it again",
            )
    assert identity.get_user("alice")["disabled"] is True
    assert provider.naming("gradus/alice") == ["one"]
    with account_context(people["boss"]):
        assert _delete_admin_user("alice", None) == (200, "")
    assert provider.permissions == []


def test_an_account_renamed_in_casdoor_is_not_reported_as_cleared(provider, people):
    provider.permissions = [permission("one", "tool:one", users=["gradus/renamed"])]
    provider.users[people["alice"]]["name"] = "renamed"
    with pytest.raises(ProvisioningError, match="another name") as caught:
        delete(people)
    assert caught.value.category == "retry_required"
    assert identity.get_user("alice")["disabled"] is True
    assert provider.naming("gradus/renamed") == ["one"]

    provider.users[people["alice"]]["name"] = "alice"
    provider.permissions[0]["users"] = ["gradus/alice"]
    assert delete(people)
    assert (identity.get_user("alice"), provider.permissions) == (None, [])


def test_an_account_casdoor_no_longer_has_is_cleared(provider, people):
    provider.permissions = [permission("one", "tool:one", users=["gradus/alice"])]
    del provider.users[people["alice"]]
    assert delete(people)
    assert provider.permissions == []


def test_the_account_is_shut_out_before_its_permissions_go(provider, people):
    provider.permissions = [permission("denied", "tool:x", users=["gradus/alice"], effect="Deny")]
    seen = []
    provider.before_write = lambda operation: seen.append(
        (operation, identity.get_user("alice")["disabled"])
    )
    assert delete(people)
    assert seen[0] == ("update-user", True)
    assert ("delete-permission", True) in seen


@pytest.mark.parametrize("change", ["grant", "library"])
def test_nothing_is_granted_to_an_account_while_it_is_deleted(
    provider, people, monkeypatch, change
):
    """A grant that starts during the deletion waits for it and finds no account."""
    provider.permissions = [permission("one", "tool:one", users=["gradus/alice"])]
    writer = casdoor_grants._writer
    monkeypatch.setattr(library, "_writer", writer)
    monkeypatch.setattr(
        library, "_authorized", lambda ref: (ref, type("Actor", (), {"user_id": "boss"}))
    )
    outcome = []

    def give():
        try:
            if change == "grant":
                casdoor_grants.save_grant(
                    people["alice"], grant(enabled_tools=["reason"]), actor="boss"
                )
            else:
                library.grant_access(
                    "account:x:kb:notes", kind="user", subject=people["alice"], access="read"
                )
        except ProvisioningError as exc:
            outcome.append(str(exc))

    thread = threading.Thread(target=give)

    def during(operation):
        if operation == "delete-permission":
            provider.before_write = lambda current: None
            thread.start()
            thread.join(0.3)

    provider.before_write = during
    assert delete(people)
    thread.join(30)
    assert outcome == ["unknown account"]
    assert provider.naming("gradus/alice") == []
