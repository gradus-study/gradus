# MIT-licensed project file (not derived from DeepTutor sources).
"""An ordinary account cannot point the server at its own network."""

import asyncio
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import itertools
import json
import socket
import ssl
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import httpcore
import httpx
import pytest

from deeptutor.api.routers import space_mcp
from deeptutor.api.routers.auth import require_auth
from deeptutor.core.errors import AccessError
from tests._knowledge_router_import import import_knowledge_router
from tests._support.auth import signed_session_token

KB = "/api/knowledge-bases"
MCP = "/api/space/mcp"
PUBLIC = "93.184.216.34"
OTHER = "93.184.216.35"
PRIVATE = "10.0.0.5"
HOSTS = {
    "rag.example.com": PUBLIC,
    "db.internal": PRIVATE,
    "mapped.example.com": "::ffff:127.0.0.1",
    "nat64.example.com": "64:ff9b::a00:5",
    "cgnat.example.com": "100.64.0.1",
    "metadata.example.com": "169.254.169.254",
}
REFUSED = [
    "http://127.0.0.1:9621",
    "http://[::1]:9621",
    "http://169.254.169.254",
    "http://db.internal",
    "http://mapped.example.com",
    "http://nat64.example.com",
    "http://cgnat.example.com",
    "http://metadata.example.com",
    "http://nowhere.internal",
]


class _Service(BaseHTTPRequestHandler):
    """The one local HTTP server behind every address the tests dial."""

    def _answer(self):
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        self.server.sent.append((self.headers["host"], self.path))
        status, headers, content = self.server.respond(self.command, self.path, body)
        raw = content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response(status)
        for name, value in {
            "content-type": "application/json",
            "content-length": str(len(raw)),
            **headers,
        }.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = do_DELETE = _answer

    def log_message(self, *args):
        pass


def _library(method, path, body):
    if path == "/auth-status":
        return 200, {}, {"auth_configured": False, "core_version": "1"}
    return 200, {}, {"response": "CONTEXT", "references": []}


@pytest.fixture
def service():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Service)
    server.sent, server.respond = [], _library
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def network(service, monkeypatch):
    """Fake DNS, and sockets that reach ``service`` whatever address is dialled."""
    hosts = dict(HOSTS)
    state = SimpleNamespace(hosts=hosts, dialled=[], closed=set(), silent=set(), service=service)

    def addresses(host):
        value = hosts.get(host)
        if isinstance(value, list):
            return value
        if value is not None and not isinstance(value, str):  # changing answers
            return [next(value)]
        try:
            return [value or str(ipaddress.ip_address(host))]
        except ValueError:
            raise socket.gaierror("unknown host") from None

    def lookup(host, *args, **kwargs):
        host = host.decode() if isinstance(host, bytes) else host
        return [
            (
                socket.AF_INET6 if ":" in address else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (address, 0),
            )
            for address in addresses(host)
        ]

    connect = httpcore.AnyIOBackend.connect_tcp

    async def dial(self, host, port, timeout=None, **kwargs):
        address = addresses(host)[0]  # a name is resolved again, as the system would
        state.dialled.append(address)
        if address in state.closed:
            raise httpcore.ConnectError("All connection attempts failed")
        if address in state.silent:
            assert await asyncio.to_thread(threading.Event().wait, timeout) is False
            raise httpcore.ConnectTimeout
        return await connect(self, "127.0.0.1", service.server_port, timeout=timeout, **kwargs)

    # CI blocks real traffic with a proxy variable, which administrators' connections honour.
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", dial)
    return state


@pytest.fixture
def site(make_user, network, mu_isolated_root):
    knowledge = import_knowledge_router()
    users = {
        name: make_user(name, role="admin" if name == "operator" else "user")
        for name in ("alice", "operator")
    }
    app = FastAPI()
    app.include_router(knowledge.router, prefix="/api", dependencies=[Depends(require_auth)])
    app.include_router(space_mcp.router, prefix=MCP, dependencies=[Depends(require_auth)])

    @app.exception_handler(AccessError)
    async def denied(request: Request, exc: AccessError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    clients = {
        name: TestClient(app, headers={"Authorization": f"Bearer {token}"})
        for name, user in users.items()
        for token in [signed_session_token(user.id)]
    }
    return SimpleNamespace(
        clients=clients,
        users=users,
        hosts=network.hosts,
        dialled=network.dialled,
        sent=network.service.sent,
        network=network,
        service=network.service,
    )


def _probe(client, url):
    return client.post(f"{KB}/probe-lightrag-server", json={"server_url": url}).json()


def _connect(client, url, name="lib"):
    return client.post(f"{KB}/connect-lightrag-server", json={"name": name, "server_url": url})


@pytest.mark.parametrize("url", REFUSED)
def test_a_student_cannot_probe_or_connect_an_internal_server(site, url):
    assert _probe(site.clients["alice"], url)["ok"] is False
    assert _connect(site.clients["alice"], url).status_code == 400
    assert site.dialled == []


def test_the_probe_does_not_tell_internal_services_apart(site):
    verdicts = set()
    for url in REFUSED:
        verdict = _probe(site.clients["alice"], url)
        verdict.pop("base_url")
        verdicts.add(json.dumps(verdict, sort_keys=True))
    site.service.respond = lambda *request: (200, {}, {"hello": "world"})
    verdict = _probe(site.clients["alice"], "http://rag.example.com")
    verdict.pop("base_url")
    verdicts.add(json.dumps(verdict, sort_keys=True))
    assert len(verdicts) == 1


def test_a_student_still_connects_a_public_server_at_the_checked_address(site):
    response = _connect(site.clients["alice"], "http://rag.example.com:9621")
    assert response.status_code == 200, response.text
    assert site.sent == [("rag.example.com:9621", "/auth-status")]
    assert site.dialled == [PUBLIC]


def test_a_student_is_not_redirected_inward(site):
    site.service.respond = lambda *request: (
        302,
        {"location": "http://db.internal/auth-status"},
        {},
    )
    assert _probe(site.clients["alice"], "http://rag.example.com")["ok"] is False
    assert set(site.dialled) == {PUBLIC}


def test_an_administrator_still_uses_internal_servers(site):
    assert _probe(site.clients["operator"], "http://db.internal")["ok"] is True
    assert _connect(site.clients["operator"], "http://db.internal").status_code == 200
    assert {host for host, _ in site.sent} == {"db.internal"}


def _record(site, name, entry):
    from deeptutor.access.account import account_context
    from deeptutor.access.knowledge import current_kb_manager

    with account_context(site.users[name].id):
        manager = current_kb_manager()
        (manager.base_dir / "old").mkdir(parents=True, exist_ok=True)
        manager.config = manager._load_config()
        manager.config.setdefault("knowledge_bases", {})["old"] = entry
        manager._save_config()
        return manager.base_dir


RECORDS = {
    "lightrag-server": {"type": "lightrag_server", "server_url": "http://db.internal"},
    "weknora": {
        "type": "weknora",
        "server_url": "http://db.internal",
        "api_key": "k",
        "knowledge_base_id": "1",
    },
    "kiwix": {"type": "kiwix", "server_url": "http://db.internal", "zim_name": "wiki"},
}


def _search(site, reader, base_dir, provider):
    from deeptutor.access.account import account_context
    from deeptutor.services.rag.factory import get_pipeline

    async def run():
        pipeline = get_pipeline(provider, kb_base_dir=str(base_dir))
        return await pipeline.search("q", "old")

    with account_context(site.users[reader].id):
        return asyncio.run(run())


@pytest.mark.parametrize("provider", RECORDS)
@pytest.mark.parametrize("reader", ["alice", "operator"])
def test_retrieval_refuses_a_saved_internal_address(site, provider, reader):
    base_dir = _record(site, "alice", {**RECORDS[provider], "rag_provider": provider})
    result = _search(site, reader, base_dir, provider)
    assert result["content"] == ""
    assert "public internet" in result["answer"]
    assert site.dialled == []


@pytest.mark.parametrize("provider", RECORDS)
def test_students_still_search_a_shared_internal_library(site, provider):
    base_dir = _record(site, "operator", {**RECORDS[provider], "rag_provider": provider})
    _search(site, "alice", base_dir, provider)
    assert {host for host, _ in site.sent} == {"db.internal"}


def test_retrieval_checks_the_address_again_after_connecting(site):
    assert _connect(site.clients["alice"], "http://rag.example.com", "old").status_code == 200
    base_dir = _record(
        site, "alice", {**RECORDS["lightrag-server"], "server_url": "http://rag.example.com"}
    )
    assert _search(site, "alice", base_dir, "lightrag-server")["content"] == "CONTEXT"
    site.dialled.clear()
    site.hosts["rag.example.com"] = "10.0.0.5"
    assert _search(site, "alice", base_dir, "lightrag-server")["content"] == ""
    assert site.dialled == []


@pytest.mark.parametrize("provider", RECORDS)
def test_retrieval_cannot_change_its_address_after_the_check(site, provider):
    url = "http://flip.example.com"
    record = {**RECORDS[provider], "rag_provider": provider, "server_url": url}
    base_dir = _record(site, "alice", record)
    for checks in (1, 2):
        site.hosts["flip.example.com"] = itertools.chain(
            [PUBLIC] * checks, itertools.repeat(PRIVATE)
        )
        _search(site, "alice", base_dir, provider)
    assert PRIVATE not in site.dialled


def test_a_user_mcp_server_error_does_not_reveal_internal_names(site):
    messages = set()
    for host in ("db.internal", "nowhere.internal", "nat64.example.com"):
        response = site.clients["alice"].put(
            f"{MCP}/servers/mine",
            json={"config": {"type": "streamableHttp", "url": f"http://{host}/mcp"}},
        )
        assert response.status_code == 400, response.text
        messages.add(response.json()["detail"]["message"])
    assert len(messages) == 1


def _changing():
    """DNS that answers a check with a public address and the next query with a private one."""
    return itertools.chain([PUBLIC], itertools.repeat(PRIVATE))


def _mcp(method, path, body):
    call = json.loads(body or b"{}")
    if method != "POST":
        return 405, {}, {}
    if "id" not in call:
        return 202, {}, b""
    result = {
        "initialize": {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake", "version": "1"},
        },
        "tools/list": {"tools": [{"name": "look", "inputSchema": {"type": "object"}}]},
    }[call["method"]]
    return 200, {}, {"jsonrpc": "2.0", "id": call["id"], "result": result}


def _test_mcp(site, url, kind="streamableHttp", **config):
    response = site.clients["alice"].post(
        f"{MCP}/servers/mine/test", json={"config": {"type": kind, "url": url, **config}}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _status(status):
    return lambda *request: (status, {}, {"secret": "internal"})


def test_a_public_mcp_server_connects_at_the_checked_address(site):
    site.service.respond = _mcp
    result = _test_mcp(site, "http://rag.example.com/mcp")
    assert [tool["name"] for tool in result["tools"]] == ["look"], result
    assert set(site.dialled) == {PUBLIC}
    assert {host for host, _ in site.sent} == {"rag.example.com"}


@pytest.mark.parametrize("kind", ["streamableHttp", "sse"])
@pytest.mark.parametrize("checks", [1, 2, 3])
def test_an_mcp_server_cannot_change_its_address_after_the_check(site, kind, checks):
    site.service.respond = _mcp
    site.hosts["flip.example.com"] = itertools.chain([PUBLIC] * checks, itertools.repeat(PRIVATE))
    result = _test_mcp(site, "http://flip.example.com/mcp", kind)
    assert result["ok"] is False
    assert PRIVATE not in site.dialled


def test_an_established_mcp_connection_cannot_move_inward(site):
    def respond(method, path, body):
        site.hosts["rag.example.com"] = _changing()
        return _mcp(method, path, body)

    site.service.respond = respond
    assert _test_mcp(site, "http://rag.example.com/mcp")["ok"] is False
    assert site.sent and set(site.dialled) == {PUBLIC}


def test_the_mcp_test_does_not_tell_internal_services_apart(site):
    errors = set()
    for status in (200, 401, 403, 404, 500):
        site.service.respond = _status(status)
        site.hosts["flip.example.com"] = itertools.chain([PUBLIC] * 2, itertools.repeat(PRIVATE))
        errors.add(_test_mcp(site, "http://flip.example.com/mcp")["error"])
    for state in (site.network.closed, site.network.silent):
        state.add(PRIVATE)
        site.hosts["flip.example.com"] = itertools.chain([PUBLIC] * 2, itertools.repeat(PRIVATE))
        errors.add(_test_mcp(site, "http://flip.example.com/mcp")["error"])
        state.clear()
    errors |= {_test_mcp(site, url)["error"] for url in REFUSED}
    assert len(errors) == 1, errors


def test_the_mcp_test_still_explains_a_public_failure(site):
    for status in (401, 403, 500):
        site.service.respond = _status(status)
        assert str(status) in _test_mcp(site, "http://rag.example.com/mcp")["error"]
    site.network.closed.add(PUBLIC)
    assert "connection attempts failed" in _test_mcp(site, "http://rag.example.com/mcp")["error"]


@pytest.fixture
def approved(site, monkeypatch):
    from deeptutor.services.mcp.config import MCPConfig, MCPServerConfig

    url = "http://db.internal/mcp"
    config = MCPConfig(
        servers={"reviewed": MCPServerConfig(url=url, allow_private_network=True, enabled=False)}
    )
    monkeypatch.setattr("deeptutor.services.mcp.config.load_mcp_config", lambda: config)
    return url


def test_an_approved_private_mcp_server_still_connects(site, approved):
    site.service.respond = _mcp
    assert _test_mcp(site, approved, allow_private_network=True)["ok"] is True
    assert set(site.dialled) == {PRIVATE}


@pytest.mark.parametrize("address", ["127.0.0.1", "169.254.169.254"])
def test_an_approved_private_mcp_server_cannot_move_to_a_blocked_range(site, approved, address):
    site.service.respond = _mcp
    site.hosts["db.internal"] = itertools.chain([PRIVATE] * 2, itertools.repeat(address))
    assert _test_mcp(site, approved, allow_private_network=True)["ok"] is False
    assert site.dialled == []


BASE = "http://rag.example.com"
OAUTH_STEPS = {
    "/mcp": (
        401,
        {"www-authenticate": f'Bearer resource_metadata="{BASE}/resource"'},
        {},
    ),
    "/resource": (200, {}, {"resource": f"{BASE}/mcp", "authorization_servers": [BASE]}),
    "/.well-known/oauth-authorization-server": (
        200,
        {},
        {
            "issuer": BASE,
            "authorization_endpoint": f"{BASE}/authorize",
            "token_endpoint": f"{BASE}/token",
            "registration_endpoint": f"{BASE}/register",
            "response_types_supported": ["code"],
            "code_challenge_methods_supported": ["S256"],
        },
    ),
    "/register": (
        201,
        {},
        {"client_id": "c", "redirect_uris": ["http://localhost/callback"]},
    ),
    "/token": (200, {}, {"access_token": "t", "token_type": "Bearer", "expires_in": 3600}),
}


def _authorize(site, before=lambda path: None, steps=OAUTH_STEPS):
    """Run one consent to its end; return the error that stopped it, or ``None``."""
    from deeptutor.access.account import account_context
    from deeptutor.services.mcp import oauth

    def respond(method, path, body):
        before(path)
        return steps.get(path, (404, {}, {}))

    site.service.respond = respond

    async def run():
        try:
            url = await oauth.begin_authorization(
                server_url=f"{BASE}/mcp",
                server_name="mine",
                owner_id=site.users["alice"].id,
                redirect_uri="http://localhost/callback",
            )
        except Exception as exc:  # noqa: BLE001 - the refusal is the result
            return exc
        state = parse_qs(urlparse(url).query)["state"][0]
        task = oauth._PENDING[state].task
        assert oauth.complete_authorization(state, "code")
        await task
        return None

    with account_context(site.users["alice"].id):
        return asyncio.run(run())


def test_an_oauth_consent_completes_at_the_checked_address(site):
    assert _authorize(site) is None
    paths = [path for _, path in site.sent]
    # The first request is sent again with the token once the consent is given.
    assert paths[0] == paths[-1] == "/mcp" and "/token" in paths
    assert set(site.dialled) == {PUBLIC}
    assert {host for host, _ in site.sent} == {"rag.example.com"}


@pytest.mark.parametrize("step", ["start", *OAUTH_STEPS])
def test_an_oauth_consent_cannot_move_inward(site, step):
    """The address changes right after ``step``; the request that follows must not reach it."""

    def move(path):
        if path == step:
            site.hosts["rag.example.com"] = _changing()

    move("start")
    _authorize(site, before=move)
    paths = [path for _, path in site.sent]
    assert paths[-1:] == ([] if step == "start" else [step])
    assert PRIVATE not in site.dialled


def test_oauth_discovery_cannot_name_an_internal_server(site):
    steps = {
        **OAUTH_STEPS,
        "/mcp": (401, {"www-authenticate": 'Bearer resource_metadata="http://db.internal/m"'}, {}),
    }
    assert "public internet" in str(_authorize(site, steps=steps))
    assert site.sent == [("rag.example.com", "/mcp")]


@pytest.mark.parametrize("state", ["closed", "silent"])
def test_the_next_public_address_is_tried(network, state):
    from deeptutor.services.rag.pipelines.lightrag_server.client import LightRagServerClient
    from deeptutor.services.rag.pipelines.lightrag_server.config import LightRagServerConfig

    getattr(network, state).add(OTHER)
    network.hosts["two.example.com"] = [OTHER, PUBLIC]
    client = LightRagServerClient(
        LightRagServerConfig("http://two.example.com", ""), public_only=True, timeout=1
    )
    assert asyncio.run(client.auth_status())["auth_configured"] is False
    assert network.dialled == [OTHER, PUBLIC]
    network.closed.add(PUBLIC)
    with pytest.raises(httpx.ConnectError):
        asyncio.run(client.auth_status())


def test_a_stalled_name_lookup_ends_with_the_connect_timeout(network, monkeypatch):
    from deeptutor.services.mcp.network import checked_transport

    release = threading.Event()
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: release.wait(30) and [])

    async def request():
        transport = checked_transport("http://rag.example.com")
        async with httpx.AsyncClient(transport=transport, timeout=0.05) as client:
            try:
                await client.get("http://rag.example.com")
            finally:
                release.set()

    with pytest.raises(httpx.ConnectTimeout):
        asyncio.run(request())
    assert network.dialled == []


def test_an_httpx_without_the_expected_pool_is_refused(monkeypatch):
    from deeptutor.services.mcp import network as module

    monkeypatch.setattr(module.httpx, "AsyncHTTPTransport", lambda **kwargs: SimpleNamespace())
    with pytest.raises(RuntimeError):
        module.checked_transport("http://rag.example.com")


def test_one_internal_address_refuses_the_whole_host(site):
    site.hosts["mixed.example.com"] = [PUBLIC, PRIVATE]
    assert _probe(site.clients["alice"], "http://mixed.example.com")["ok"] is False
    assert "public internet" in _test_mcp(site, "http://mixed.example.com/mcp")["error"]
    assert site.dialled == []


@pytest.fixture
def certificate(tmp_path, service, monkeypatch):
    """Serve ``service`` over TLS with a trusted certificate for rag.example.com."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "rag.example.com")])
    # TLS checks the real clock, so a fixed date needs a window wide enough to hold "now".
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(datetime(2000, 1, 1, tzinfo=UTC))
        .not_valid_after(datetime(2100, 1, 1, tzinfo=UTC))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("rag.example.com")]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    path = tmp_path / "server.pem"
    path.write_bytes(
        cert.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(path)
    service.socket = context.wrap_socket(service.socket, server_side=True)
    service.handle_error = lambda *args: None  # refused handshakes
    monkeypatch.setenv("SSL_CERT_FILE", str(path))


@pytest.mark.parametrize("proxy", [None, "HTTPS_PROXY", "ALL_PROXY"])
def test_tls_checks_the_host_name_and_ignores_an_environment_proxy(
    site, certificate, monkeypatch, proxy
):
    if proxy:
        monkeypatch.setenv(proxy, "http://proxy.internal:3128")
        site.hosts["proxy.internal"] = "10.0.0.9"
    site.hosts["evil.example.com"] = PUBLIC
    assert _probe(site.clients["alice"], "https://rag.example.com")["ok"] is True
    assert _probe(site.clients["alice"], "https://evil.example.com")["ok"] is False
    site.service.respond = _mcp
    assert _test_mcp(site, "https://rag.example.com/mcp")["ok"] is True
    assert "certificate" in _test_mcp(site, "https://evil.example.com/mcp")["error"]
    assert set(site.dialled) == {PUBLIC}
    assert {host for host, _ in site.sent} == {"rag.example.com"}
