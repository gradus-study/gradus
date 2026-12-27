# MIT-licensed project file (not derived from DeepTutor sources).
"""The recognition service on a local port: jobs, their state and the pages that were read."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from email.parser import BytesParser
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import threading
from typing import Any

import pikepdf

TOKEN = "synthetic-recognition-token"


@dataclass
class Answer:
    """What the service says about one job."""

    #: Text by page of the PDF it received; None: a line of its own for every page.
    texts: dict[int, str] | None = None
    #: HTTP status and error code that refuse the job, instead of a result.
    refusal: tuple[int, str] | None = None


@dataclass
class Job:
    client_job_id: str
    pdf: bytes
    pages: int
    answer: Answer
    may_end: threading.Event = field(default_factory=threading.Event)

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.pdf).hexdigest()

    @property
    def texts(self) -> dict[int, str]:
        if self.answer.texts is not None:
            return self.answer.texts
        return {page: f"synthetic resonance page {page}" for page in range(self.pages)}

    def body(self) -> dict[str, Any]:
        whole = len(self.texts) == self.pages
        return {
            "state": "succeeded" if whole else "partial",
            "actual_usd": 0.03,
            "books": [{"sha256": self.digest, "state": "done"}],
        }

    def book(self) -> dict[str, Any]:
        def elements(page: int, text: str) -> list[dict[str, Any]]:
            if not text:
                return []
            box = [0, 0, 500, 500]
            figure = [{"category": "figure", "content": "circuit"}] if page == 0 else []
            return [{"category": "text", "content": text, "bbox": box}, *figure]

        missing = sorted(set(range(self.pages)) - self.texts.keys())
        return {
            "status": {"failed_page_indexes": missing},
            "ocr_pages": {
                "pages": [
                    {"page_index": page, "bbox_space": "norm1000", "elements": elements(page, text)}
                    for page, text in self.texts.items()
                ]
            },
        }


class RecognitionServer:
    """Answers in the order given to :meth:`answer`, and after those reads every page."""

    def __init__(self) -> None:
        #: Jobs that were accepted; a job sent again under its ID is the same job.
        self.jobs: list[Job] = []
        #: Every file received, also those that were refused.
        self.posts = 0
        self._answers: deque[Answer] = deque()
        self._holding = False
        self._changed = threading.Condition()
        self._http = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(target=self._http.serve_forever, args=(0.02,), daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._http.server_address[1]}"

    def answer(self, texts: dict[int, str] | None = None, refusal=None) -> None:
        self._answers.append(Answer(texts, refusal))

    def hold(self) -> None:
        """Jobs run without an end until :meth:`release`."""
        self._holding = True

    def release(self) -> None:
        with self._changed:
            self._holding = False
            for job in self.jobs:
                job.may_end.set()

    async def received(self, posts: int) -> None:
        def wait() -> bool:
            with self._changed:
                return self._changed.wait_for(lambda: self.posts >= posts, timeout=20)

        assert await asyncio.to_thread(wait), f"{self.posts} files arrived, not {posts}"

    def close(self) -> None:
        self.release()
        self._http.shutdown()
        self._http.server_close()
        self._thread.join(timeout=10)

    def _create(self, content_type: str, body: bytes) -> tuple[int, dict[str, Any]]:
        head = f"Content-Type: {content_type}\r\n\r\n".encode()
        parts = {
            part.get_param("name", header="Content-Disposition"): part.get_payload(decode=True)
            for part in BytesParser().parsebytes(head + body).get_payload()
        }
        with pikepdf.Pdf.open(BytesIO(parts["files"])) as document:
            pages = len(document.pages)
        with self._changed:
            self.posts += 1
            number = parts["client_job_id"].decode()
            found = [index for index, job in enumerate(self.jobs) if job.client_job_id == number]
            answer = Answer() if found or not self._answers else self._answers.popleft()
            if not found and not answer.refusal:
                job = Job(number, parts["files"], pages, answer)
                if not self._holding:
                    job.may_end.set()
                self.jobs.append(job)
            self._changed.notify_all()
        if answer.refusal:
            status, code = answer.refusal
            return status, {"error": {"code": code}}
        if pages > int(parts["max_pages_per_call"]):
            return 400, {"error": {"code": "too_many_pages"}}
        return 202, {"job_id": str(found[0] if found else len(self.jobs) - 1)}

    def _read(self, path: str) -> dict[str, Any]:
        number, *book = path.removeprefix("/v1/jobs/").split("/")
        job = self.jobs[int(number)]
        if book:
            assert book == ["books", job.digest]
            return job.book()
        job.may_end.wait(60)
        return job.body()

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def _reply(self, status: int, answer: dict[str, Any]) -> None:
                body = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _signed(self) -> bool:
                return self.headers["Authorization"] == f"Bearer {TOKEN}"

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if not self._signed():
                    self._reply(401, {})
                    return
                self._reply(*server._create(self.headers["Content-Type"], body))

            def do_GET(self) -> None:
                self._reply(200, server._read(self.path)) if self._signed() else self._reply(
                    401, {}
                )

            def log_message(self, *_args: Any) -> None:
                pass

        return Handler
