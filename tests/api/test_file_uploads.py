# MIT-licensed project file (not derived from DeepTutor sources).
"""Files uploaded before they are sent."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Header
import httpx
import pytest

from deeptutor.access.account import account_context, resolve_user, set_current_user
from deeptutor.api.routers import uploads
from deeptutor.services.session import unsent_uploads
from deeptutor.services.session.unsent_uploads import MB, UnsentUploads, UploadRefused
from deeptutor.utils.file_types import FileTypeRouter

NOW = 1_700_000_000.0


def _fake_upload_clock(monkeypatch, *, timeout: bool = False):
    clock = SimpleNamespace(now=0.0)

    class TestTimeout:
        async def __aenter__(self):
            if timeout:
                raise TimeoutError
            return self

        async def __aexit__(self, *_args):
            return False

    monkeypatch.setattr(
        unsent_uploads,
        "asyncio",
        SimpleNamespace(
            **{
                **vars(asyncio),
                "get_running_loop": lambda: SimpleNamespace(time=lambda: clock.now),
                "timeout": lambda _seconds: TestTimeout(),
            }
        ),
    )
    return clock


@pytest.fixture(autouse=True)
def _accounts(make_user):
    for name in ("student", "other"):
        make_user(name)
    for name in ("admin-a", "admin-b"):
        make_user(name, role="admin")


@pytest.fixture
def client():
    """The routes, with the account named in a header instead of a login."""

    async def bind(x_account: str = Header()):
        set_current_user(resolve_user(x_account))  # Ends with the task of the request.

    app = FastAPI()
    app.include_router(uploads.router, prefix="/files/uploads", dependencies=[Depends(bind)])
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app),
        base_url="http://testserver",
        headers={"x-account": "student", "accept-language": "zh"},
    )


def _directory(account: str = "student"):
    with account_context(account):
        return UnsentUploads.of_account()._directory


def _left(account: str = "student") -> list[str]:
    directory = _directory(account)
    if not directory.exists():
        return []
    return sorted(p.name for p in directory.iterdir() if p.suffix != ".lock")


async def _pieces(*pieces: bytes):
    for piece in pieces:
        yield piece


async def _receive(uploads_: UnsentUploads, *pieces: bytes, name="a.pdf", announced=None):
    return await uploads_.receive(_pieces(*pieces), filename=name, announced_bytes=announced)


@pytest.mark.asyncio
async def test_a_file_comes_back_as_it_was_sent_until_it_is_removed(client, monkeypatch):
    monkeypatch.setattr(unsent_uploads, "time", SimpleNamespace(time=lambda: NOW))
    body = os.urandom(3 * MB + 17)
    answer = await client.post(
        "/files/uploads",
        params={"filename": "C:\\讲义\\第 1 章.pdf"},
        content=body,
        headers={"content-type": "application/pdf"},
    )
    assert answer.status_code == 201
    upload = answer.json()
    assert (upload["filename"], upload["mime_type"], upload["size_bytes"]) == (
        "第 1 章.pdf",
        "application/pdf",
        len(body),
    )
    assert upload["expires_at"] == NOW + 24 * 3600

    url = f"/files/uploads/{upload['upload_id']}"
    assert (await client.get(url)).json() == upload
    content = await client.get(f"{url}/content")
    assert content.content == body
    assert content.headers["cache-control"] == "private, no-store"
    assert content.headers["x-content-type-options"] == "nosniff"
    with account_context("student"):
        stored, _path = UnsentUploads.of_account().get(upload["upload_id"])
    assert stored.sha256 == hashlib.sha256(body).hexdigest()

    assert (await client.delete(url)).status_code == 204
    assert (await client.delete(url)).status_code == 204
    assert (await client.get(url)).status_code == 404
    assert _left() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("owner, stranger", [("student", "other"), ("admin-a", "admin-b")])
async def test_an_upload_of_somebody_else_looks_like_one_that_never_was(client, owner, stranger):
    upload = (
        await client.post(
            "/files/uploads?filename=a.txt", content=b"x", headers={"x-account": owner}
        )
    ).json()
    as_stranger = {"x-account": stranger}
    for suffix in ("", "/content"):
        foreign = await client.get(
            f"/files/uploads/{upload['upload_id']}{suffix}", headers=as_stranger
        )
        unknown = await client.get(f"/files/uploads/{'0' * 32}{suffix}", headers=as_stranger)
        assert (foreign.status_code, foreign.content) == (404, unknown.content)
    gone = await client.delete(f"/files/uploads/{upload['upload_id']}", headers=as_stranger)
    assert gone.status_code == 204
    kept = await client.get(f"/files/uploads/{upload['upload_id']}", headers={"x-account": owner})
    assert kept.status_code == 200


@pytest.mark.asyncio
async def test_an_id_cannot_name_another_file(client):
    await client.post("/files/uploads?filename=a.txt", content=b"x")
    for upload_id in ("..", "%2e%2e%2fchat_history.db", "reservations.lock", "A" * 32):
        assert (await client.get(f"/files/uploads/{upload_id}/content")).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name, sent, shown",
    [
        ("a.png", "image/png", "image/png"),
        ("a.svg", "image/svg+xml", "image/svg+xml"),
        ("a.pdf", "application/pdf", "application/pdf"),
        ("a.txt", "text/plain", "text/plain; charset=utf-8"),
        ("a.html", "text/html", None),
        ("a.xhtml", "application/xhtml+xml", None),
        ("a.mht", "multipart/x-mixed-replace", None),
    ],
)
async def test_only_plain_formats_are_shown_as_what_they_are(client, name, sent, shown):
    upload = (
        await client.post(
            f"/files/uploads?filename={name}", content=b"<b>", headers={"content-type": sent}
        )
    ).json()
    headers = (await client.get(f"/files/uploads/{upload['upload_id']}/content")).headers
    assert headers["content-type"] == (shown or "application/octet-stream")
    assert headers["content-disposition"].startswith("inline" if shown else "attachment")
    if name == "a.svg":  # A picture that can carry scripts.
        assert headers["content-security-policy"].startswith("sandbox;")


@pytest.mark.asyncio
async def test_a_name_that_is_only_an_extension_keeps_its_type(client):
    upload = (await client.post("/files/uploads?filename=.pdf", content=b"x")).json()
    assert (upload["filename"], upload["mime_type"]) == ("file.pdf", "application/pdf")


@pytest.mark.asyncio
async def test_a_file_deleted_during_the_answer_is_not_found(client, monkeypatch):
    upload = (await client.post("/files/uploads?filename=a.txt", content=b"x")).json()
    find = uploads._find

    async def find_then_lose(upload_id):
        found = await find(upload_id)
        found[1].unlink()
        return found

    monkeypatch.setattr(uploads, "_find", find_then_lose)
    answer = await client.get(f"/files/uploads/{upload['upload_id']}/content")
    assert (answer.status_code, answer.json()) == (404, {"detail": "Upload not found"})


@pytest.mark.asyncio
async def test_an_upload_does_not_hold_the_workspace(monkeypatch):
    from types import SimpleNamespace

    closed = []
    lease = SimpleNamespace(close=lambda: closed.append(True))

    async def body():
        assert closed and request.state.workspace_activity is None
        yield b"x"

    request = SimpleNamespace(
        state=SimpleNamespace(workspace_activity=lease), headers={}, stream=body
    )
    with account_context("student"):
        assert (await uploads.upload_file(request, "a.txt")).size_bytes == 1


@pytest.mark.asyncio
async def test_refusals_carry_a_code_and_a_sentence(client):
    empty = await client.post("/files/uploads?filename=a.txt", content=b"")
    nameless = await client.post("/files/uploads?filename=..", content=b"x")
    for answer in (empty, nameless):
        assert answer.status_code == 400
        assert answer.json()["detail"]["error_code"] == "upload_invalid"
        assert answer.json()["detail"]["message"]
    large = await client.post(
        "/files/uploads?filename=a.mp4",
        content=b"x",
        headers={"content-length": str(81 * MB)},
    )
    assert large.status_code == 413
    assert large.json()["detail"]["error_code"] == "upload_too_large"
    assert large.json()["detail"]["limit_bytes"] == 80 * MB
    assert "80 MB" in large.json()["detail"]["message"]
    assert _left() == []


@pytest.mark.parametrize(
    "name, limit",
    [("a.pdf", 200), ("a.PPTX", 200), ("a.md", 200), ("a.mp4", 80), ("a", 80), ("a.png", 80)],
)
def test_the_limit_depends_on_whether_the_library_takes_the_format(name, limit):
    assert unsent_uploads.size_limit(name) == limit * MB


@pytest.mark.asyncio
async def test_a_body_larger_than_announced_is_stopped(client, monkeypatch):
    monkeypatch.setattr(unsent_uploads, "size_limit", lambda _name: 2 * MB)
    seen = 0

    async def endless():
        nonlocal seen
        while True:
            seen += 1
            yield bytes(MB)

    answer = await client.post("/files/uploads?filename=a.pdf", content=endless())
    assert answer.status_code == 413
    assert seen <= 4
    assert _left() == []


@pytest.mark.asyncio
async def test_a_broken_upload_leaves_nothing(monkeypatch):
    with account_context("student"):
        store = UnsentUploads.of_account()

    with pytest.raises(UploadRefused, match=".") as short:
        await _receive(store, b"half", announced=8)
    assert short.value.code == "upload_invalid"

    async def disconnects():
        yield bytes(2 * MB)
        raise ConnectionError

    with pytest.raises(ConnectionError):
        await store.receive(disconnects(), filename="a.pdf")

    async def stalls():
        yield bytes(2 * MB)
        await asyncio.Event().wait()

    _fake_upload_clock(monkeypatch, timeout=True)
    with pytest.raises(UploadRefused) as idle:
        await store.receive(stalls(), filename="a.pdf")
    assert idle.value.code == "upload_invalid"

    clock = _fake_upload_clock(monkeypatch)

    async def crawls():
        yield b"x"
        clock.now = unsent_uploads.SLOW_WINDOW_SECONDS
        yield b"x"

    with pytest.raises(UploadRefused) as slow:
        await store.receive(crawls(), filename="a.pdf")
    assert slow.value.code == "upload_invalid"

    running = asyncio.create_task(store.receive(stalls(), filename="a.pdf"))
    while not any(name.endswith(".part") for name in _left()):
        await asyncio.sleep(0)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert _left() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("announce", [True, False])
async def test_uploads_at_the_same_time_share_one_quota(monkeypatch, announce):
    monkeypatch.setattr(unsent_uploads, "MAX_UNSENT_BYTES", 10 * MB)
    monkeypatch.setattr(unsent_uploads, "_RESERVE_STEP", 0)
    with account_context("student"):
        store = UnsentUploads.of_account()
    everyone = asyncio.Barrier(8)

    async def body():
        await everyone.wait()
        for _ in range(3):
            yield bytes(MB)

    async def upload():
        try:
            return await store.receive(
                body(), filename="a.pdf", announced_bytes=3 * MB if announce else None
            )
        except UploadRefused as refused:
            # A refused upload must not leave the others waiting at the barrier.
            if announce:
                await everyone.wait()
            return refused.code

    results = await asyncio.gather(*(upload() for _ in range(8)))
    kept = [r for r in results if not isinstance(r, str)]
    assert {r for r in results if isinstance(r, str)} == {"upload_quota_exceeded"}
    assert sum(r.size_bytes for r in kept) <= 10 * MB
    if announce:
        assert len(kept) == 3
    assert len(_left()) == 2 * len(kept)

    # A refused upload gives its room back, and accounts do not share it.
    for upload_ in kept:
        store.remove(upload_.upload_id)
    assert (await _receive(store, bytes(9 * MB))).size_bytes == 9 * MB
    with account_context("other"):
        assert await _receive(UnsentUploads.of_account(), bytes(9 * MB))


@pytest.mark.asyncio
async def test_the_number_of_unsent_files_is_limited(monkeypatch):
    monkeypatch.setattr(unsent_uploads, "MAX_UNSENT_FILES", 2)
    with account_context("student"):
        store = UnsentUploads.of_account()
    await _receive(store, b"1")
    await _receive(store, b"2")
    with pytest.raises(UploadRefused) as refused:
        await _receive(store, b"3")
    assert refused.value.code == "upload_quota_exceeded"


@pytest.mark.asyncio
async def test_a_full_disk_is_a_refusal_and_leaves_nothing(client, monkeypatch):
    free = unsent_uploads.DISK_RESERVE_BYTES + 2 * MB
    usage = type("Usage", (), {"free": free})
    monkeypatch.setattr(unsent_uploads.shutil, "disk_usage", lambda _path: usage)
    answer = await client.post("/files/uploads?filename=a.pdf", content=bytes(3 * MB))
    assert answer.status_code == 507
    assert answer.json()["detail"]["error_code"] == "upload_storage_full"
    assert (await client.post("/files/uploads?filename=a.pdf", content=b"x")).status_code == 201

    # Another program may take the space after the check.
    def full(*_args):
        raise OSError(errno.ENOSPC, "no space")

    monkeypatch.setattr(unsent_uploads._Part, "write", full)
    answer = await client.post("/files/uploads?filename=a.pdf", content=b"x")
    assert answer.status_code == 507
    assert len(_left()) == 2


@pytest.mark.asyncio
async def test_what_expired_or_died_is_swept_for_every_account(monkeypatch):
    monkeypatch.setattr(unsent_uploads, "time", SimpleNamespace(time=lambda: NOW))
    for account in ("student", "admin-a"):
        with account_context(account):
            store = UnsentUploads.of_account()
        old = await _receive(store, b"old")
        fresh = await _receive(store, b"fresh")
        dead, arriving = (
            store._directory / f"{'d' * 32}.part",
            store._directory / f"{'e' * 32}.part",
        )
        orphan = store._directory / f"{'f' * 32}.json"
        for path in (dead, arriving, orphan):
            path.write_bytes(b"{}")
        record = store._directory / f"{old.upload_id}.json"
        record.write_text(record.read_text().replace(str(old.expires_at), "1.0"))
        past = NOW - unsent_uploads.DEAD_PART_SECONDS - 1
        os.utime(dead, (past, past))
    # A deleted account keeps its directory, so its files must go too.
    from deeptutor.multi_user import identity

    users = identity.load_users()
    users.pop("student")
    identity._write_users(users)

    assert unsent_uploads.sweep_all_accounts() == 4
    assert _left("admin-a") == sorted([fresh.upload_id, f"{fresh.upload_id}.json", arriving.name])


@pytest.mark.asyncio
async def test_an_expired_upload_is_gone_before_the_sweep(client, monkeypatch):
    from deeptutor.services.rag import attachment_libraries

    monkeypatch.setattr(unsent_uploads, "time", SimpleNamespace(time=lambda: NOW))
    monkeypatch.setattr(attachment_libraries, "time", SimpleNamespace(time=lambda: NOW))
    upload = (await client.post("/files/uploads?filename=a.txt", content=b"x")).json()
    later = NOW + unsent_uploads.KEEP_SECONDS + 1
    monkeypatch.setattr(unsent_uploads, "time", SimpleNamespace(time=lambda: later))
    monkeypatch.setattr(attachment_libraries, "time", SimpleNamespace(time=lambda: later))
    assert (await client.get(f"/files/uploads/{upload['upload_id']}")).status_code == 404


def test_unsent_files_are_outside_the_workspace_and_on_its_disk():
    from deeptutor.multi_user.paths import get_account_path_service
    from deeptutor.services.storage.attachment_store import get_attachment_store

    with account_context("student"):
        paths = get_account_path_service()
        directory = UnsentUploads.of_account()._directory
        assert not directory.is_relative_to(paths.get_user_root())
        assert get_attachment_store()
    directory.mkdir(parents=True)
    paths.get_user_root().mkdir(parents=True, exist_ok=True)
    assert directory.stat().st_dev == paths.get_user_root().stat().st_dev


def test_the_routes_need_a_login():
    from deeptutor.modules.catalog import manifests

    routes = [route for manifest in manifests().values() for route in manifest["routes"]]
    route = next(r for r in routes if r["reference"] == "deeptutor.api.routers.uploads:router")
    assert route["auth"] == "learning"


@pytest.mark.asyncio
async def test_an_unannounced_size_may_use_the_whole_quota(monkeypatch):
    monkeypatch.setattr(unsent_uploads, "MAX_UNSENT_BYTES", 10 * MB)
    with account_context("student"):
        store = UnsentUploads.of_account()
    await _receive(store, bytes(4 * MB))
    assert (await _receive(store, *[bytes(MB)] * 6)).size_bytes == 6 * MB


@pytest.mark.asyncio
async def test_a_read_error_does_not_delete_an_upload(monkeypatch):
    with account_context("student"):
        store = UnsentUploads.of_account()
    kept, damaged = await _receive(store, b"kept"), await _receive(store, b"damaged")
    (store._directory / f"{damaged.upload_id}.json").write_text("{")
    read = Path.read_text

    def fails(path, *args, **kwargs):
        if path.stem == kept.upload_id:
            raise OSError(errno.EIO, "disk")
        return read(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", fails)
        assert store.sweep() == 1
        with pytest.raises(OSError):
            store.get(kept.upload_id)
    assert store.get(kept.upload_id)
    assert store.get(damaged.upload_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("other_disk", [False, True])
async def test_the_files_of_a_message_are_claimed_together_or_not_at_all(
    tmp_path, monkeypatch, other_disk
):
    with account_context("student"):
        store = UnsentUploads.of_account()
    files = [await _receive(store, body) for body in (b"one", b"two")]
    to = {f.upload_id: tmp_path / "chat" / f.filename / f.upload_id for f in files}
    if other_disk:
        rename = os.replace

        def replace(source, target):
            inside = [Path(p).is_relative_to(store._directory) for p in (source, target)]
            if inside[0] != inside[1]:
                raise OSError(errno.EXDEV, "other disk")
            rename(source, target)

        monkeypatch.setattr(os, "replace", replace)

    assert store.claim({**to, "0" * 32: tmp_path / "x"}) == ["0" * 32]
    assert all(store.get(f.upload_id) for f in files)

    assert store.claim(to) == []
    assert [to[f.upload_id].read_bytes() for f in files] == [b"one", b"two"]
    assert _left() == []
    assert store.claim(to) == [f.upload_id for f in files]

    store.give_back([(f, to[f.upload_id]) for f in files])
    assert [store.get(f.upload_id)[1].read_bytes() for f in files] == [b"one", b"two"]
    assert not any(path.exists() for path in to.values())

    # A disk that fails at the second file leaves both where they were.
    move, moved = unsent_uploads.move_file, []

    def fails_once(source, target):
        moved.append(target)
        if len(moved) == 2:
            raise OSError(errno.ENOSPC, "no space")
        move(source, target)

    monkeypatch.setattr(unsent_uploads, "move_file", fails_once)
    with pytest.raises(OSError):
        store.claim(to)
    assert all(store.get(f.upload_id) for f in files)


@pytest.mark.asyncio
async def test_one_of_two_claims_gets_the_file(tmp_path):
    with account_context("student"):
        store = UnsentUploads.of_account()
    upload = await _receive(store, b"x")
    answers = await asyncio.gather(
        *(asyncio.to_thread(store.claim, {upload.upload_id: tmp_path / str(n)}) for n in range(6))
    )
    assert sorted(answers) == [[]] + [[upload.upload_id]] * 5


_PNG = b"\x89PNG\r\n\x1a\n" + bytes(20)
_JPEG = b"\xff\xd8\xff\xe0" + bytes(20)
_PDF = b"%PDF-1.7\n" + bytes(20)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "announced", "body", "kept_as", "kind"),
    [
        ("a.pdf", "image/png", _PDF, "a.pdf", "application/pdf"),
        ("scan.png", "image/png", _PDF, "scan.png.pdf", "application/pdf"),
        ("notes.txt", "text/plain", _PNG, "notes.txt.png", "image/png"),
        ("photo.png", "image/png", _JPEG, "photo.png", "image/jpeg"),
        ("notes.txt", "image/png", b"plain words", "notes.txt", "text/plain"),
        ("a.docx", "application/pdf", b"PK\x03\x04", "a.docx", None),
    ],
)
async def test_the_file_and_not_the_page_says_what_it_is(name, announced, body, kept_as, kind):
    with account_context("student"):
        upload = await UnsentUploads.of_account().receive(
            _pieces(body), filename=name, mime_type=announced
        )
    assert upload.filename == kept_as
    assert upload.mime_type == (kind or FileTypeRouter.mime_type_for(kept_as))
