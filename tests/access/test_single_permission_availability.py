"""Single permission checks with a synthetic library catalog and offline Casdoor."""

import cProfile
from pathlib import Path
import pstats
import time
from types import SimpleNamespace

import pytest

from deeptutor.access import casdoor_backend, entry
from deeptutor.access.account import Principal, account_context
from tests.access.casdoor_owners_support import write_libraries
from tests.access.test_casdoor import client as client
from tests.access.test_casdoor import server as server
from tests.access.test_casdoor_owners import owner_files as owner_files
from tests.access.test_casdoor_runtime import casdoor as casdoor
from tests.access.test_raw_file_event_loop import http as http
from tests.access.test_undecided_lists import outage as outage


@pytest.mark.parametrize("count", [1, 50])
def test_measure_single_library_check(casdoor, owner_files, monkeypatch, count):
    root = owner_files / "users" / "d" / "knowledge_bases"
    write_libraries(root, {f"library-{i}": {"type": "book"} for i in range(count)})
    with account_context("d"):
        entry.check(
            Principal("d", ""),
            entry.Action.read,
            entry.Resource(entry.ResourceType.knowledge_base, "account:kb:library-0"),
        )
    steps = []
    real_request = casdoor._client()._sync.request
    real_local = casdoor_backend.LOCAL_READS.run

    def request(method, path, **kwargs):
        started = time.perf_counter()
        try:
            return real_request(method, path, **kwargs)
        finally:
            steps.append((path, (time.perf_counter() - started) * 1000))

    def local(deadline, function, *args):
        started = time.perf_counter()
        try:
            return real_local(deadline, function, *args)
        finally:
            steps.append((function.__name__, (time.perf_counter() - started) * 1000))

    monkeypatch.setattr(casdoor._client()._sync, "request", request)
    monkeypatch.setattr(casdoor_backend.LOCAL_READS, "run", local)
    profile = cProfile.Profile()
    with account_context("d"):
        start = time.perf_counter()
        profile.enable()
        result = entry.check(
            Principal("d", ""),
            entry.Action.read,
            entry.Resource(entry.ResourceType.knowledge_base, "account:kb:library-0"),
        )
        profile.disable()
        elapsed = time.perf_counter() - start
    print(f"\nlibraries={count} total_ms={elapsed * 1000:.3f} steps={steps}")
    pstats.Stats(profile).sort_stats("cumulative").print_stats(25)
    assert result.allowed


def test_default_library_alias_uses_the_only_available_library(casdoor, owner_files):
    with account_context("d"):
        decision = entry.check(
            Principal("d", ""),
            entry.Action.read,
            entry.Resource(entry.ResourceType.knowledge_base, "default"),
        )
    assert decision.allowed


def test_fifty_libraries_allow_one_check_within_the_deadline(casdoor, owner_files, monkeypatch):
    root = owner_files / "users" / "d" / "knowledge_bases"
    write_libraries(root, {f"library-{i}": {"type": "book"} for i in range(50)})
    clock = [100.0]
    original = Path.resolve

    def disk_read(path, *args, **kwargs):
        # Charge a slow filesystem read to the operation, without real waiting.
        if path.parent == root and path.name.startswith("library-"):
            clock[0] += 0.07
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", disk_read)
    from deeptutor.access import casdoor_backend, casdoor_client

    fake_clock = SimpleNamespace(monotonic=lambda: clock[0])
    monkeypatch.setattr(casdoor_backend, "time", fake_clock)
    monkeypatch.setattr(casdoor_client, "time", fake_clock)
    with account_context("d"):
        result = entry.check(
            Principal("d", ""),
            entry.Action.read,
            entry.Resource(entry.ResourceType.knowledge_base, "account:kb:library-0"),
        )
    assert result.allowed, (
        "Checking one library exhausted the deadline scanning unrelated libraries"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["get-user", "enforce"])
@pytest.mark.parametrize(
    "failure", ["timeout", "refused", "502"], ids=["timeout", "refused", "http-502"]
)
@pytest.mark.parametrize(
    "language,message",
    [
        ("zh", "暂时连不上，请稍后再试"),
        ("en", "Can't connect right now. Please try again in a moment."),
        ("ja", "一時的に接続できません。少し待ってからもう一度お試しください。"),
    ],
    ids=["zh", "en", "ja"],
)
async def test_create_library_without_an_answer_is_retryable(
    http, outage, operation, failure, language, message
):
    import httpx

    outage[operation] = {
        "timeout": httpx.ReadTimeout("offline timeout"),
        "refused": httpx.ConnectError("offline refusal"),
        "502": 502,
    }[failure]
    reply = await http.post(
        "/api/knowledge-bases",
        data={"name": "new-library"},
        headers={"Accept-Language": language},
    )
    assert (reply.status_code, reply.json()) == (503, {"detail": message})
    assert reply.headers["retry-after"] == "1"


@pytest.mark.asyncio
async def test_create_library_with_a_real_denial_stays_forbidden(http, server):
    from deeptutor.access.casdoor_translation import Permission, encode

    server.policies["permissions"].append(
        Permission(
            "gradus/default",
            encode(entry.ResourceType.system, "create-knowledge-base"),
            ("use",),
            effect="Deny",
        ).object()
    )
    reply = await http.post("/api/knowledge-bases", data={"name": "new-library"})
    assert (reply.status_code, reply.json()) == (
        403,
        {"detail": "Library creation is not permitted"},
    )
