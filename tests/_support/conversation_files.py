# MIT-licensed project file (not derived from DeepTutor sources).
"""A student's conversation with files: sent, read, retried and deleted through the real parts."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any

from fastapi import Depends, FastAPI
import httpx

from deeptutor.access.account import account_context, resolve_user
from deeptutor.api.routers import attachments as attachment_routes
from deeptutor.api.routers.auth import require_auth
from deeptutor.services.ocr import list_ocr_tasks
from deeptutor.services.path_service import get_path_service
from deeptutor.services.rag import (
    attachment_parse_status,
    parse_attachment_records,
    session_deletion_consumer,
)
from deeptutor.services.session import get_session_store
from deeptutor.services.session.attachments import (
    attachment_is_image,
    get_attachment_store,
    resolve_attachment_original,
)
from deeptutor.services.session.events import SessionDeleted, SessionScope
from tests._support.auth import signed_session_token
from tests._support.pdf_fixtures import PDFBuilder
from tests.attachments import accept_attachment

ENDED = {"parsed", "failed"}


def pdf_of(texts: Sequence[str]) -> bytes:
    """One page for each text; an empty text makes a page that needs recognition."""
    builder = PDFBuilder()
    for text in texts:
        builder.add_page().text((40, 72), text)
    return builder.to_bytes()


def scan(pages: int) -> bytes:
    return pdf_of([""] * pages)


class Clock:
    """The system clock, which a test can put forward."""

    def __init__(self, monkeypatch, *modules) -> None:
        self._now = 1_798_416_000.0
        for module in modules:
            monkeypatch.setattr(module, "time", self)

    def time(self) -> float:
        return self._now

    def forward(self, seconds: float) -> None:
        self._now += seconds


class SlowDisk:
    """The disk answers late for the first file with this name ending: it is there, but its writer waits."""

    def __init__(self, monkeypatch, ending: str) -> None:
        real, first = os.replace, threading.Lock()
        self._written, self._answered = threading.Event(), threading.Event()

        def replace(source, target, **options) -> None:
            real(source, target, **options)
            if str(target).endswith(ending) and first.acquire(blocking=False):
                self._written.set()
                self._answered.wait(60)

        monkeypatch.setattr(os, "replace", replace)

    async def reached(self) -> None:
        assert await asyncio.to_thread(self._written.wait, 20)

    def answer(self) -> None:
        self._answered.set()


class Conversation:
    """One conversation, always used as its own account."""

    def __init__(self, account_id: str, session_id: str, turn_id: str) -> None:
        self.account_id, self.id, self.turn_id = account_id, session_id, turn_id
        self._app = FastAPI()
        self._app.include_router(
            attachment_routes.router,
            prefix="/files/attachments",
            dependencies=[Depends(require_auth)],
        )

    @classmethod
    async def start(cls, account_id: str, session_id: str) -> Conversation:
        with account_context(account_id):
            store = get_session_store()
            await store.create_session(session_id=session_id)
            turn = await store.create_turn(session_id)
        return cls(account_id, session_id, turn["id"])

    async def request(self, method: str, path: str, **options: Any) -> httpx.Response:
        account = resolve_user(self.account_id)
        token = signed_session_token(account.id)

        async def send() -> httpx.Response:
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(transport=transport, base_url="http://offline") as client:
                return await client.request(
                    method,
                    f"/files/attachments/{path}",
                    headers={"Authorization": f"Bearer {token}"},
                    **options,
                )

        # A task of its own, so that the account of the request does not become the test's.
        return await asyncio.create_task(send())

    async def send_file(
        self, filename: str, data: bytes, mime_type: str = "", *, file_id: str = "doc"
    ) -> dict:
        with account_context(self.account_id):
            await accept_attachment(
                session_id=self.id,
                attachment_id=file_id,
                filename=filename,
                data=data,
                mime_type=mime_type,
            )
        return self.record(file_id)

    def record(self, file_id: str = "doc") -> dict | None:
        """What is stored about the file, without asking recognition for more."""
        with account_context(self.account_id):
            return attachment_parse_status(self.id, file_id)

    def stored(self, statement: str, *values: Any) -> None:
        """Change the records of this account's files, as an earlier release or a loss left them."""
        with account_context(self.account_id):
            root = get_path_service().get_parse_cache_root()
        with closing(sqlite3.connect(root / "chat_attachments.sqlite")) as db, db:
            assert db.execute(statement, values).rowcount == 1

    def forget_record(self, file_id: str = "doc") -> None:
        self.stored(
            "DELETE FROM attachment_jobs WHERE session_id=? AND attachment_id=?", self.id, file_id
        )

    def ocr_folder(self) -> Path:
        """Where recognition keeps this account's jobs."""
        with account_context(self.account_id):
            return get_path_service().get_user_root() / "ocr"

    async def recognized(self, attempts: int = 1) -> None:
        """Wait until this many attempts ended, without taking a result."""
        async with asyncio.timeout(30):
            while True:
                with account_context(self.account_id):
                    states = [task.state for task in list_ocr_tasks()]
                if sum(state in ENDED for state in states) >= attempts:
                    return
                await asyncio.sleep(0.01)  # noqa: TID251 -- polls the tested OCR state, bounded by the 30 s timeout above

    async def status(self, file_id: str = "doc") -> dict:
        """What the page shows; asking also takes a finished result."""
        response = await self.request("GET", f"{self.id}/{file_id}/parse")
        assert response.status_code == 200, response.text
        return response.json()

    async def ended(self, file_id: str = "doc") -> dict:
        async with asyncio.timeout(30):
            while (status := await self.status(file_id))["state"] not in ENDED:
                await asyncio.sleep(0.01)  # noqa: TID251 -- polls the tested OCR state, bounded by the 30 s timeout above
        return status

    async def retry(self, retry_of: str, request_id: str = "retry-1") -> httpx.Response:
        """The answer ends together with the attempt."""
        body = {"request_id": request_id, "retry_of": retry_of, "turn_id": self.turn_id}
        async with asyncio.timeout(30):
            return await self.request("POST", f"{self.id}/doc/parse/retry", json=body)

    async def ask(self, *files: dict, texts: Sequence[str] = (), **options: Any):
        """The files' records and texts, as a turn with these files gives them to the tutor."""
        with account_context(self.account_id):
            async with asyncio.timeout(30):
                return await parse_attachment_records(
                    list(files),
                    session_id=self.id,
                    attachment_store=get_attachment_store(),
                    document_texts=list(texts),
                    **{
                        "attachment_is_image": attachment_is_image,
                        "resolve_attachment_original": resolve_attachment_original,
                        **options,
                    },
                )

    def original(self, filename: str, file_id: str = "doc") -> Path | None:
        with account_context(self.account_id):
            return resolve_attachment_original(self.id, file_id, filename)

    def folder(self) -> Path:
        with account_context(self.account_id):
            return get_attachment_store().root / self.id

    def products(self, request_id: str = "", file_id: str = "doc") -> dict[str, bytes]:
        """Files made from the attachment, by the end of their name; of one attempt or of all."""
        prefix = f"{file_id}_parsed-"
        if request_id:
            prefix += hashlib.sha256(request_id.encode()).hexdigest()
        return {
            path.name.removeprefix(prefix): path.read_bytes()
            for path in self.folder().glob(f"{prefix}*")
        }

    async def delete_files(self) -> None:
        with account_context(self.account_id):
            await get_attachment_store().delete_session(self.id)

    def announce_deletion(self) -> None:
        """Deliver the event of the deleted conversation; it comes again if this fails."""
        with account_context(self.account_id):
            session_deletion_consumer(SessionScope(user_id=self.account_id, workspace_id=""))(
                SessionDeleted(
                    event_id=f"delete-{self.id}",
                    session_id=self.id,
                    user_id=self.account_id,
                    workspace_id="",
                    occurred_at="2026-12-20T00:00:00Z",
                )
            )


@contextmanager
def replaced(path: Path, content: bytes | None = None) -> Iterator[None]:
    """Something else is in the place of ``path``: a file with this content, or a directory."""
    aside = path.with_name(f"{path.name}.aside")
    if path.exists():
        path.rename(aside)
    path.mkdir(parents=True) if content is None else path.write_bytes(content)
    try:
        yield
    finally:
        path.rmdir() if content is None else path.unlink()
        if aside.exists():
            aside.rename(path)


def events(response: httpx.Response) -> list[dict]:
    assert response.status_code == 200, response.text
    return [json.loads(line) for line in response.text.splitlines()]
