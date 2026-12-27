# MIT-licensed project file (not derived from DeepTutor sources).
"""A permission service for library publication, and what one student sees through it."""

import asyncio
import base64
from copy import deepcopy
import json
import threading

import httpx

from deeptutor.access import entry
from deeptutor.access.account import account_context, current_principal
from deeptutor.access.casdoor_translation import encode
from deeptutor.access.entry import Action, Forbidden, Resource, ResourceType
from deeptutor.access.knowledge import list_visible_knowledge_bases, resolve_kb
from deeptutor.core.errors import AccessError
from deeptutor.multi_user import identity
from tests.access.grant_casdoor import MODEL, GrantCasdoor, permission
from tests.access.test_casdoor import FakeCasdoor

STANDARD = "gradus/standard-users"
ADMINS = "gradus/admins"
BOOK = encode(ResourceType.knowledge_base, "admin:kb:book")
ENVIRONMENT = {
    "CASDOOR_INTERNAL_URL": "http://casdoor.test",
    "CASDOOR_ORGANIZATION": "gradus",
    "CASDOOR_APPLICATION": "app",
    "CASDOOR_CLIENT_ID": "reader",
    "CASDOOR_CLIENT_SECRET": "synthetic-reader",
    "CASDOOR_MODEL_ID": MODEL,
    "CASDOOR_PROVISION_APPLICATION": "provisioning",
    "CASDOOR_PROVISION_CLIENT_ID": "writer",
    "CASDOOR_PROVISION_CLIENT_SECRET": "synthetic-writer",
}


class PublicationServer(GrantCasdoor):
    """The stored accounts, their groups and the permissions, answered over HTTP."""

    def __init__(self):
        super().__init__(
            [
                permission("admin-manage", "system:*", groups=[ADMINS], actions=("manage",)),
                permission(
                    "admin-libraries",
                    "knowledge_base:*",
                    groups=[ADMINS],
                    actions=("read", "use", "write"),
                ),
            ]
        )
        self.policy = FakeCasdoor({"accounts": []})
        self.lock = threading.RLock()
        #: Groups of an account, where they differ from the ones its role gives.
        self.groups = {}
        #: Writes answered with an error, by operation.
        self.unavailable = set()
        #: Writes answered as done but not stored, by operation.
        self.forgotten = set()
        #: One write answered with an error: its operation, and whether it was stored first.
        self.uncertain = None
        #: Called with the permission before an operation is handled.
        self.before = {}

    @property
    def published(self):
        """The permissions that show a library to every student."""
        return [row for row in self.permissions if row["groups"] == [STANDARD]]

    def group_names(self, user_id, record):
        by_role = ADMINS if record["role"] == "admin" else STANDARD
        return self.groups.get(user_id, [by_role])

    def allows(self, request):
        self.policy.policies = {
            "permissions": self.permissions,
            "memberships": [
                ("gradus/" + name, "group:" + group)
                for name, record in identity.load_users().items()
                for group in self.group_names(record["id"], record)
            ],
        }
        return self.policy.enforce(request)

    def __call__(self, request):
        operation = request.url.path.removeprefix("/api/")
        reader = basic_credentials(
            ENVIRONMENT["CASDOOR_CLIENT_ID"], ENVIRONMENT["CASDOOR_CLIENT_SECRET"]
        )
        writer = basic_credentials(
            ENVIRONMENT["CASDOOR_PROVISION_CLIENT_ID"],
            ENVIRONMENT["CASDOOR_PROVISION_CLIENT_SECRET"],
        )
        credential = request.headers.get("authorization")
        if credential not in {reader, writer}:
            return httpx.Response(403)
        if operation in {"add-permission", "delete-permission"} and credential != writer:
            return httpx.Response(403)
        if operation in {"enforce", "batch-enforce"} and request.url.params.get("modelId") != MODEL:
            return httpx.Response(403)
        if operation in self.before:
            self.before[operation](json.loads(request.content))
        with self.lock:
            return self.answer(operation, request)

    def answer(self, operation, request):
        if operation == "get-user":
            return self.reply(self.account(request.url.params["userId"]))
        if operation == "enforce":
            return self.reply([self.allows(json.loads(request.content))])
        if operation == "batch-enforce":
            return self.reply([[self.allows(row) for row in json.loads(request.content)]])
        failure = httpx.Response(503, json={"status": "error", "msg": "synthetic-secret"})
        if operation in self.unavailable:
            return failure
        if operation in self.forgotten:
            return self.reply("Affected")
        if self.uncertain and self.uncertain[0] == operation:
            _, stored = self.uncertain
            self.uncertain = None
            if stored:
                super().__call__(request)
            return failure
        return super().__call__(request)

    @staticmethod
    def reply(data):
        return httpx.Response(200, json={"status": "ok", "data": deepcopy(data)})

    def account(self, user_id):
        name, record = identity.get_user_by_id(user_id)
        return {
            "id": user_id,
            "owner": "gradus",
            "name": name,
            "isForbidden": False,
            "isDeleted": False,
            "groups": self.group_names(user_id, record),
        }


def basic_credentials(client_id, client_secret):
    value = f"{client_id}:{client_secret}".encode("utf-8")
    return "Basic " + base64.b64encode(value).decode("ascii")


def serve(server, monkeypatch):
    """Answer every request that leaves the process, and configure both Casdoor clients."""
    network = httpx.MockTransport(server)

    async def handle_async_request(_, request):
        return await network.handle_async_request(request)

    monkeypatch.setattr(
        httpx.HTTPTransport, "handle_request", lambda _, request: network.handle_request(request)
    )
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    monkeypatch.delenv("CASDOOR_VERSION", raising=False)
    for name, value in ENVIRONMENT.items():
        monkeypatch.setenv(name, value)


async def _student_access_async(student, resource):
    checked = (await entry.acheck(student, Action.read, resource)).allowed
    shown = resource.id in await entry.alist_visible(student, resource.type)
    try:
        await entry.arequire(student, Action.use, resource)
    except Forbidden:
        return checked, False, shown
    return checked, True, shown


def student_access():
    """Whether Alice may read, use, open and find the library ``book``."""
    resource = Resource(ResourceType.knowledge_base, "admin:kb:book")
    with account_context("alice"):
        student = current_principal()
        read = entry.check(student, Action.read, resource).allowed
        use = entry.check(student, Action.use, resource).allowed
        try:
            opened = resolve_kb(resource.id).name == "book"
        except AccessError:
            opened = False
        listed = resource.id in entry.list_visible(student, resource.type)
        shelf = [row["name"] for row in list_visible_knowledge_bases()]
        assert ("book" in shelf) is listed
        assert asyncio.run(_student_access_async(student, resource)) == (read, use, listed)
    return read, use, opened, listed


class SlowValues(dict):
    """New values that are looked at while their save has read the catalog but not written it."""

    def __init__(self, values, on_look):
        super().__init__(values)
        self.on_look = on_look

    def __iter__(self):
        self.on_look()
        return super().__iter__()

    def keys(self):
        self.on_look()
        return super().keys()

    def get(self, *args):
        self.on_look()
        return super().get(*args)
