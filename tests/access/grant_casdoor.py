# MIT-licensed project file (not derived from DeepTutor sources).
"""A Casdoor that keeps permissions in memory, and the rows and grants written to it."""

from copy import deepcopy
import json

import httpx

from deeptutor.access.casdoor_client import Config
from deeptutor.access.provisioning import MigrationWriter

MODEL = "gradus/model-gradus"
SUBJECT = "gradus/alice"


def permission(name, resource, *, users=(), groups=(), actions=("use",), **extra):
    return {
        "owner": "gradus",
        "name": name,
        "model": MODEL,
        "resources": [resource],
        "actions": list(actions),
        "users": list(users),
        "groups": list(groups),
        "effect": "Allow",
        "isEnabled": True,
        **extra,
    }


class GrantCasdoor:
    def __init__(self, permissions=()):
        self.user = {
            "owner": "gradus",
            "id": "alice-id",
            "name": "alice",
            "groups": ["gradus/all-users", "gradus/default-standard"],
        }
        self.permissions = [deepcopy(row) for row in permissions]
        self.calls = []
        self.fail_reads = False

    def __call__(self, request):
        operation = request.url.path.removeprefix("/api/")
        self.calls.append((operation, dict(request.url.params)))
        if self.fail_reads:
            return httpx.Response(503, json={"status": "error"})
        if operation == "get-user":
            return httpx.Response(200, json={"status": "ok", "data": deepcopy(self.user)})
        if operation == "get-permissions":
            params = request.url.params
            rows = self.permissions
            if params.get("field") == "users":
                value = params.get("value", "")
                rows = [row for row in rows if any(value in user for user in row.get("users", []))]
            page = int(params.get("p", "1"))
            page_size = int(params.get("pageSize", "100"))
            start = (page - 1) * page_size
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": deepcopy(rows[start : start + page_size]),
                    "data2": len(rows),
                },
            )
        if operation == "add-permission":
            self.permissions.append(json.loads(request.content))
            return httpx.Response(200, json={"status": "ok", "data": "Affected"})
        if operation == "delete-permission":
            target = json.loads(request.content)
            self.permissions = [row for row in self.permissions if row["name"] != target["name"]]
            return httpx.Response(200, json={"status": "ok", "data": "Affected"})
        if operation == "update-user":
            self.user["groups"] = json.loads(request.content)["groups"]
            return httpx.Response(200, json={"status": "ok", "data": "Affected"})
        raise AssertionError(operation)


def writer(server):
    config = Config(
        "http://casdoor.invalid",
        "gradus",
        "provisioning",
        "writer-id",
        "credential",
        MODEL,
    )
    return MigrationWriter(config, transport=httpx.MockTransport(server))


def grant(**overrides):
    value = {
        "version": 2,
        "user_id": "alice-id",
        "models": {"llm": []},
        "knowledge_bases": [],
        "skills": [],
        "enabled_tools": [],
        "mcp_tools": [],
        "exec_enabled": None,
    }
    value.update(overrides)
    return value
