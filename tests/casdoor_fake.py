"""In-memory Casdoor policy fixture for service and authorization callers."""

from copy import deepcopy
import json
from types import SimpleNamespace

import httpx

from deeptutor.access import casdoor_client
from deeptutor.access.casdoor_client import Deadline, Denied
from deeptutor.access.grants import normalize_grant, validate_grant

_grants = {}


def save_grant(user_id, payload):
    grant = normalize_grant(user_id, payload)
    validate_grant(grant)
    _grants[user_id] = deepcopy(grant)
    return grant


def load_grant(user_id):
    return deepcopy(_grants.get(user_id, normalize_grant(user_id, None)))


def _published_libraries(root):
    """The administrator's libraries, read without the server's own catalog checks.

    Casdoor keeps answering when a catalog holds an entry that the server refuses.
    """
    catalog = root / "kb_config.json"
    try:
        config = json.loads(catalog.read_text(encoding="utf-8")) if catalog.is_file() else {}
    except (OSError, ValueError):
        config = {}
    rows = {
        name: entry
        for name, entry in config.get("knowledge_bases", {}).items()
        if isinstance(entry, dict) and "/" not in name
    }
    for directory in root.iterdir() if root.is_dir() else ():
        if directory.is_dir() and not directory.name.startswith(("__", ".")):
            rows.setdefault(directory.name, {"path": directory.name})
    return rows.items()


class PatientDeadline(Deadline):
    """A deadline with a minute on top of the controlled limit."""

    def remaining(self, ceiling: float = 3) -> float:
        # Deadline.ends came from casdoor_client's clock, which install() or the test replaced.
        left = self.ends + 60 - casdoor_client.time.monotonic()
        if left <= 0:
            raise Denied("deadline")
        return min(ceiling + 60, left)


def install(monkeypatch):
    from deeptutor.access import (
        casdoor_backend,
        casdoor_client,
        casdoor_grants,
        entry,
        provisioning,
    )
    from deeptutor.access.casdoor_backend import CasdoorBackend, Local
    from deeptutor.access.casdoor_client import CasdoorClient, Config
    from deeptutor.access.casdoor_translation import casdoor_name
    from deeptutor.multi_user import identity
    from tests.access.casdoor_fixtures import policy_set
    from tests.access.test_casdoor import FakeCasdoor

    _grants.clear()
    runtime_rows = {}
    deleted_rows = set()
    user_groups = {}

    class InMemoryCasdoorBackend(CasdoorBackend):
        """Drive mock policy calls inline, including synchronous feature callers.

        All steps use local fixtures or MockTransport. Production's event-loop
        guard remains covered by the access tests using the real backend.
        """

        def _run(self, generator, operation, resource, fallback, *, raise_busy=False, seconds=None):
            deadline = Deadline()
            try:
                result = None
                while True:
                    finished, step = self._finish(generator, result)
                    if finished:
                        return step
                    if isinstance(step, Local):
                        result = step.function(*step.args)
                    else:
                        mock_client = self._client()
                        method, path, kwargs = mock_client._arguments(step.operation, step.value)
                        result = mock_client._decode(
                            mock_client._sync.request(method, path, **kwargs),
                            permissions=step.operation == "get-permissions",
                        )
            except Exception as exc:
                self._log(operation, resource, exc, deadline)
                return fallback
            finally:
                generator.close()

    def respond(request):
        accounts = [
            {**row, "username": username + "-fixture" if username in {"admin", "user"} else username}
            for username, row in identity.load_users().items()
        ]
        remote = FakeCasdoor.__new__(FakeCasdoor)
        from deeptutor.knowledge.kb_types import is_connected_kb, is_default_shared_library
        from deeptutor.multi_user import paths

        libraries = [
            {
                "id": "admin:kb:" + name,
                "visible": is_default_shared_library(row),
                "connected": is_connected_kb(row),
                "type": row.get("type") or "book",
            }
            for name, row in _published_libraries(paths.ADMIN_WORKSPACE_ROOT / "knowledge_bases")
        ]
        references = {"knowledge_base": {}, "model": {}, "skill": {}, "mcp_tool": {}}
        references["knowledge_base"].update({row["id"]: row["id"] for row in libraries})
        for grant in _grants.values():
            for row in grant["knowledge_bases"]:
                rid = row.get("resource_id", "")
                references["knowledge_base"][rid] = rid
            for row in grant["models"]["llm"]:
                for mid in row.get("model_ids", []):
                    rid = row["profile_id"] + "/" + mid
                    references["model"][rid] = "admin:model:" + rid
            for name in grant.get("mcp_tools") or []:
                references["mcp_tool"][name] = "_shared:" + name
            for row in grant["skills"]:
                rid = row.get("skill_id", "")
                references["skill"][rid] = "admin:skill:" + rid
        remote.policies = policy_set({
            "accounts": accounts,
            "personal_grants": {
                row["id"]: _grants[row["id"]] for row in accounts if row["id"] in _grants
            },
            "default_grant": {
                "knowledge_bases": [],
                "enabled_tools": None,
                "mcp_tools": None,
                "exec_enabled": None,
            },
            "libraries": libraries, "references": references,
        })
        remote.policies["permissions"] = [
            row for row in remote.policies["permissions"]
            if row["name"] not in deleted_rows and row["name"] not in runtime_rows
        ] + list(runtime_rows.values())
        operation = request.url.path.removeprefix("/api/")
        if operation in {"add-permission", "delete-permission"}:
            row = json.loads(request.content)
            if operation == "add-permission":
                runtime_rows[row["name"]] = row
                deleted_rows.discard(row["name"])
            else:
                runtime_rows.pop(row["name"], None)
                deleted_rows.add(row["name"])
            data = "Affected"
        elif operation == "get-user":
            uid = request.url.params["userId"]
            row = next((r for r in accounts if r["id"] == uid), None)
            data = None if row is None else {
                "id": uid, "owner": "gradus", "name": casdoor_name(uid, row["username"]),
                "isForbidden": row.get("disabled", False), "isDeleted": False,
                "groups": user_groups.get(uid, [
                    group.removeprefix("group:")
                    for subject, group in remote.policies["memberships"]
                    if subject == "gradus/" + casdoor_name(uid, row["username"])
                ]),
            }
        elif operation == "get-roles":
            data = []
        elif operation == "update-user":
            assert request.url.params["columns"] == "groups"
            uid = next(
                row["id"]
                for row in accounts
                if "gradus/" + casdoor_name(row["id"], row["username"]) == request.url.params["id"]
            )
            user_groups[uid] = json.loads(request.content)["groups"]
            data = "Affected"
        elif operation == "get-permissions":
            # Casdoor filters with a substring match on the stored field.
            field, value = (request.url.params.get(key, "") for key in ("field", "value"))
            rows = [
                row for row in remote.policies["permissions"]
                if not field or any(value in item for item in row.get(field) or [])
            ]
            page = int(request.url.params.get("p", 1))
            return httpx.Response(200, json={
                "status": "ok", "data": rows[(page - 1) * 100:page * 100], "data2": len(rows)
            })
        else:
            body = json.loads(request.content)
            data = (
                [remote.enforce(body, request.url.params.get("modelId", ""))]
                if operation == "enforce"
                else [[remote.enforce(row, request.url.params.get("modelId", "")) for row in body]]
            )
        return httpx.Response(200, json={"status": "ok", "data": data})

    transport = httpx.MockTransport(respond)
    config = Config("http://casdoor.test", "gradus", "app", "id", "secret", "gradus/model-gradus")
    original_init = CasdoorClient.__init__

    def synthetic_init(self, config, **kwargs):
        kwargs.setdefault("transport", transport)
        kwargs.setdefault("async_transport", transport)
        original_init(self, config, **kwargs)

    # Stream leases construct independent clients, so isolate their transport too.
    monkeypatch.setattr(CasdoorClient, "__init__", synthetic_init)
    monkeypatch.setattr(Config, "from_env", classmethod(lambda cls: config))
    # The stand-in answers from memory. On a busy machine the real limits of a few seconds would
    # fail tests that are about something else; tests of the limits set their own.
    clock = SimpleNamespace(now=0.0)
    fake_time = SimpleNamespace(monotonic=lambda: clock.now)
    monkeypatch.setattr(casdoor_client, "time", fake_time)
    monkeypatch.setattr(casdoor_backend, "time", fake_time)
    monkeypatch.setattr(casdoor_client, "Deadline", PatientDeadline)
    monkeypatch.setattr(casdoor_backend, "Deadline", PatientDeadline)
    client = CasdoorClient(
        config,
        transport=transport, async_transport=transport,
    )
    async def local_read(deadline, function, *args):
        deadline.remaining()
        return function(*args)

    monkeypatch.setattr("deeptutor.access.casdoor_backend.LOCAL_READS.arun", local_read)
    def account_reader(principal):
        stored = identity.get_user_by_id(principal.user_id)
        if stored is None or stored[1].get("disabled"):
            raise Denied("account_unknown")
        username = stored[0]
        if username in {"admin", "user"}:
            username += "-fixture"
        return casdoor_name(principal.user_id, username)

    monkeypatch.setattr(
        entry, "_CASDOOR_BACKEND", InMemoryCasdoorBackend(client, account_reader=account_reader)
    )
    monkeypatch.setattr(casdoor_grants, "load_grant", load_grant)
    monkeypatch.setattr(casdoor_grants, "has_individual_grant", lambda uid: uid in _grants)
    monkeypatch.setattr(provisioning, "forbid_account", lambda *a, **kw: None)
    monkeypatch.setattr(
        casdoor_grants,
        "_writer",
        lambda: provisioning.MigrationWriter(config, transport=transport),
    )
    monkeypatch.setattr(provisioning, "enable_account", lambda *a, **kw: None)
    return client


def lose_connection(monkeypatch):
    """Casdoor stops answering. The product's own backend tells that apart from a refusal."""
    from deeptutor.access import entry
    from deeptutor.access.casdoor_backend import CasdoorBackend
    from deeptutor.access.casdoor_client import CasdoorClient, Config

    def refuse(request):
        raise httpx.ConnectError("synthetic outage", request=request)

    dead = httpx.MockTransport(refuse)
    client = CasdoorClient(Config.from_env(), transport=dead, async_transport=dead)
    reader = entry._CASDOOR_BACKEND.account_reader
    monkeypatch.setattr(entry, "_CASDOOR_BACKEND", CasdoorBackend(client, account_reader=reader))
