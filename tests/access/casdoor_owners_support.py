# MIT-licensed project file (not derived from DeepTutor sources).
"""Stored accounts with their own files, and MCP servers that answer over HTTP."""

import json
from pathlib import Path
import socket
import sqlite3

import httpx

from deeptutor.access.account import account_context
from deeptutor.access.casdoor_client import CasdoorClient, Config
from deeptutor.access.entry import ResourceType
from deeptutor.multi_user import identity
from deeptutor.services.mcp import manager as mcp_manager
from deeptutor.services.mcp.config import MCPConfig, MCPServerConfig, save_mcp_config
from deeptutor.services.mcp.manager import SHARED_OWNER
from deeptutor.services.mcp.user_config import save_user_server

MANIFESTS = {
    ResourceType.skill: ("skills", "SKILL.md"),
    ResourceType.persona: ("personas", "PERSONA.md"),
}


def write_libraries(root: Path, libraries: dict) -> None:
    for name in libraries:
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / "kb_config.json").write_text(json.dumps({"knowledge_bases": libraries}))


def write_manifest(root: Path, kind: ResourceType, name: str) -> Path:
    """Store one skill or persona below an account's folder."""
    folder, filename = MANIFESTS[kind]
    path = root / "user" / "workspace" / folder / name / filename
    path.parent.mkdir(parents=True)
    path.write_text(f"---\nname: {name}\n---\nBody")
    return path


def write_models(root: Path, profiles: list[dict], **active) -> Path:
    path = root / "user" / "settings" / "model_catalog.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"services": {"llm": {"profiles": profiles, **active}}}))
    return path


def model_profile(profile_id: str, binding: str) -> dict:
    return {"id": profile_id, "binding": binding, "models": [{"id": "m", "model": "llm"}]}


def build_owner_files(mu_isolated_root, make_user):
    """Two students with files of their own, an administrator, and two shared libraries."""
    root = mu_isolated_root / "data"
    make_user("a", username="operator", role="admin")
    for owner, username in (("d", "default"), ("p", "personal")):
        make_user(owner, username=username)
        base = root / "users" / owner
        write_libraries(base / "knowledge_bases", {"own": {"type": "book", "description": owner}})
        for kind in MANIFESTS:
            write_manifest(base, kind, "mine")
        with sqlite3.connect(base / "user" / "chat_history.db") as conn:
            conn.execute(
                "CREATE TABLE sessions (id TEXT,title TEXT,created_at REAL,updated_at REAL)"
            )
            conn.execute("INSERT INTO sessions VALUES ('same','Private title',0,0)")
    write_libraries(
        root / "knowledge_bases",
        {
            "visible": {"type": "book", "visible_to_students": True},
            "hidden": {"type": "book", "visible_to_students": False},
        },
    )
    # The first read of the store completes the records in it, which is a write.
    identity.load_users()
    return root


def audit_records(root: Path) -> list[dict]:
    path = root / "system" / "audit" / "usage.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class McpServers:
    """The MCP servers that accounts configured; each host answers with its tools."""

    def __init__(self, portal):
        self.portal = portal
        self.tools = {}
        self.asked = []

    @property
    def manager(self):
        return mcp_manager.get_mcp_manager()

    def configure(self, owner, **servers):
        """Save servers, by name with their tools, as the settings page does."""
        configs = {}
        for name, tools in servers.items():
            host = f"{name}.{owner.strip('_')}.test"
            self.tools[host] = tools
            configs[name] = MCPServerConfig(enabled=True, url=f"https://{host}/mcp")
        if owner == SHARED_OWNER:
            save_mcp_config(MCPConfig(servers=configs))
            return
        for name, config in configs.items():
            save_user_server(owner, name, config)

    def connect(self, *owners):
        """Connect the deployment's servers, then those of the accounts, as a turn does."""
        with account_context("a"):
            self.portal.call(self.manager.reload)
        for owner in owners:
            with account_context(owner):
                self.portal.call(self.manager.ensure_scope, owner)
        failed = [
            row["error"]
            for owner in (SHARED_OWNER, *owners)
            for row in self.manager.status(owner)
            if row["status"] != "connected"
        ]
        assert not failed

    def disconnect(self):
        with account_context("a"):
            self.portal.call(self.manager.shutdown)

    def __call__(self, request):
        self.asked.append(request.url.host)
        if request.method != "POST":
            return httpx.Response(405)
        message = json.loads(request.content)
        if "id" not in message:
            return httpx.Response(202)
        if message["method"] == "initialize":
            result = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": request.url.host, "version": "1"},
            }
        else:
            assert message["method"] == "tools/list"
            tools = self.tools[request.url.host]
            result = {"tools": [{"name": n, "inputSchema": {"type": "object"}} for n in tools]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})


def answer_mcp_requests(servers: McpServers, monkeypatch) -> None:
    """Resolve every host name to a public address, and answer in this process."""
    network = httpx.MockTransport(servers)

    async def handle_async_request(_, request):
        return await network.handle_async_request(request)

    def resolve(host, port, *_args, **_kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port or 0))]

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    # One manager lives as long as the process; its connections belong to one event loop.
    monkeypatch.setattr(mcp_manager, "_manager", None)


def store_private_and_shared(root: Path, servers: McpServers, kind: ResourceType):
    """Give student ``d`` one item of a kind, and the administrator another.

    Returns the two listed names, and the name of the shared one in the permission service.
    """
    student = root / "users" / "d"
    if kind is ResourceType.knowledge_base:
        write_libraries(student / "knowledge_bases", {"private-item": {"type": "book"}})
        write_libraries(root / "knowledge_bases", {"shared-item": {"type": "book"}})
        return "account:kb:private-item", "admin:kb:shared-item", "admin:kb:shared-item"
    if kind is ResourceType.model:
        write_models(student, [model_profile("private-item", "custom") | {"owner_bound": True}])
        write_models(root, [model_profile("shared-item", "custom")])
        return "llm", "llm", "admin:model:shared-item/m"
    if kind is ResourceType.mcp_tool:
        servers.configure("d", private=["item"])
        servers.configure(SHARED_OWNER, shared=["item"])
        servers.connect("d")
        return "d:mcp_private_item", "_shared:mcp_shared_item", "_shared:mcp_shared_item"
    write_manifest(root, kind, "shared-item")
    return "mine", "shared-item", f"admin:{kind.value}:shared-item"


def break_catalog(root: Path, servers: McpServers, kind: ResourceType, monkeypatch) -> None:
    """Make the list of one kind unreadable."""
    if kind is ResourceType.knowledge_base:
        (root / "knowledge_bases" / "kb_config.json").write_text("{invalid")
    elif kind is ResourceType.model:
        write_models(root, []).write_text("{invalid")
    elif kind is ResourceType.session:
        (root / "users" / "d" / "user" / "chat_history.db").write_bytes(b"invalid database")
    elif kind is ResourceType.mcp_tool:

        def fail(_owner):
            raise OSError("catalog unavailable")

        # The list of connected tools is kept in memory, so no input makes it unreadable.
        monkeypatch.setattr(servers.manager, "tool_metadata_candidates", fail)
    else:
        folder, filename = MANIFESTS[kind]
        manifest = root / "users" / "d" / "user" / "workspace" / folder / "mine" / filename
        manifest.write_bytes(b"\xff\xfe\xff")


def client_with_wrong_batches(server, answer):
    """A client whose permission service answers every batch question with ``answer``."""

    def respond(request):
        if request.url.path.endswith("/batch-enforce"):
            return httpx.Response(200, json={"status": "ok", "data": answer})
        return server.transport.handle_request(request)

    transport = httpx.MockTransport(respond)
    return CasdoorClient(
        Config(server.url, "gradus", "app", "test-id", "test-secret", "gradus/model-gradus"),
        transport=transport,
        async_transport=transport,
    )
