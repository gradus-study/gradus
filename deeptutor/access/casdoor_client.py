"""Casdoor transport with bounded admission and operation deadlines."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass, field
import os
import re
import threading
import time
from urllib.parse import urlsplit
import weakref

import httpx


class Denied(RuntimeError):
    """A dependency failed; the message is a safe log category."""


# Failures of the service or its queue. Any other category is a refusal that
# asking again would repeat.
_UNDECIDED = frozenset({"saturated", "deadline", "rpc_error", "http_error"})


def is_undecided(exc: BaseException) -> bool:
    """Whether the lookup failed without an answer, so that asking again may bring one."""
    return isinstance(exc, TimeoutError) or (isinstance(exc, Denied) and str(exc) in _UNDECIDED)


@dataclass(frozen=True)
class Deadline:
    ends: float = field(default_factory=lambda: time.monotonic() + 3)

    def remaining(self, ceiling: float = 3) -> float:
        remaining = min(ceiling, self.ends - time.monotonic())
        if remaining <= 0:
            raise Denied("deadline")
        return remaining


@dataclass(frozen=True)
class Config:
    url: str
    organization: str
    application: str
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    model_id: str

    def __post_init__(self):
        parsed = urlsplit(self.url)
        if (
            not all(
                (
                    self.url,
                    self.organization,
                    self.application,
                    self.client_id,
                    self.client_secret,
                    self.model_id,
                )
            )
            or parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
            or not re.fullmatch(r"[A-Za-z0-9_-]+", self.organization)
            or not re.fullmatch(re.escape(self.organization) + r"/[A-Za-z0-9_-]+", self.model_id)
        ):
            raise Denied("configuration")

    @classmethod
    def from_env(cls) -> Config:
        names = (
            "CASDOOR_INTERNAL_URL",
            "CASDOOR_ORGANIZATION",
            "CASDOOR_APPLICATION",
            "CASDOOR_CLIENT_ID",
            "CASDOOR_CLIENT_SECRET",
            "CASDOOR_MODEL_ID",
        )
        values = [os.environ.get(name, "") for name in names]
        if not all(values):
            raise Denied("configuration")
        return cls(*values)


# One reader page needs several short reads in a row, so a burst of pages meets
# full slots for a few milliseconds. Waiting is bounded here and by the deadline.
SLOT_WAIT_SECONDS = 1.0
_SLOT_POLL_SECONDS = 0.005


def _acquire_slot(slots, deadline):
    if not slots.acquire(timeout=deadline.remaining(SLOT_WAIT_SECONDS)):
        raise Denied("saturated")


async def _aacquire_slot(slots, deadline):
    """Wait for a slot that worker threads also use, without blocking the loop."""
    ends = time.monotonic() + deadline.remaining(SLOT_WAIT_SECONDS)
    while not slots.acquire(blocking=False):
        if time.monotonic() >= ends:
            raise Denied("saturated")
        await asyncio.sleep(_SLOT_POLL_SECONDS)


class BoundedReads:
    """Four running local reads; callers wait briefly for a slot, then are denied."""

    def __init__(self, workers: int = 4):
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="access")
        self.slots = threading.BoundedSemaphore(workers)

    def submit(self, function, *args):
        """Run *function* in a slot the caller already holds; the slot is freed when it ends."""
        try:
            future = self.executor.submit(copy_context().run, function, *args)
        except BaseException:
            self.slots.release()
            raise
        future.add_done_callback(lambda _: self.slots.release())
        return future

    def run(self, deadline, function, *args):
        _acquire_slot(self.slots, deadline)
        try:
            return self.submit(function, *args).result(timeout=deadline.remaining())
        except TimeoutError:
            raise Denied("deadline") from None

    async def arun(self, deadline, function, *args):
        await _aacquire_slot(self.slots, deadline)
        future = self.submit(function, *args)
        try:
            async with asyncio.timeout(deadline.remaining()):
                return await asyncio.wrap_future(future)
        except TimeoutError:
            raise Denied("deadline") from None


LOCAL_READS = BoundedReads()


class CasdoorClient:
    """Account/permission reads and model-scoped decisions share runtime credentials."""

    def __init__(self, config: Config, *, transport=None, async_transport=None):
        self.config = config
        options = dict(
            base_url=config.url.rstrip("/"),
            auth=httpx.BasicAuth(config.client_id, config.client_secret),
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=16),
            follow_redirects=False,
            trust_env=False,
        )
        self._options = options
        self._sync = httpx.Client(**options, transport=transport)
        self._async_transport = async_transport
        self._async = weakref.WeakKeyDictionary()
        self._slots = threading.BoundedSemaphore(16)
        self._rpc = BoundedReads(16)

    @classmethod
    def from_env(cls):
        return cls(Config.from_env())

    def close(self):
        self._sync.close()
        self._rpc.executor.shutdown(wait=False, cancel_futures=True)

    async def aclose(self):
        client = self._async.pop(asyncio.get_running_loop(), None)
        if client:
            await client.aclose()

    @staticmethod
    def _decode(response, *, permissions=False):
        if not 200 <= response.status_code < 300:
            raise Denied("http_error")
        try:
            payload = response.json()
        except ValueError:
            raise Denied("malformed_response") from None
        if not isinstance(payload, dict) or payload.get("status") != "ok":
            raise Denied("casdoor_error")
        return (payload.get("data"), payload.get("data2")) if permissions else payload.get("data")

    @staticmethod
    def decisions(data, count, *, batch):
        if not isinstance(data, list) or len(data) != 1:
            raise Denied("group_length")
        row = data[0] if batch else data
        if not isinstance(row, list) or len(row) != count:
            raise Denied("batch_length")
        if any(type(value) is not bool for value in row):
            raise Denied("malformed_boolean")
        return row

    def _arguments(self, operation, value):
        if operation == "get-user":
            return (
                "GET",
                "/api/get-user",
                dict(params={"owner": self.config.organization, "userId": value}),
            )
        if operation == "get-permissions":
            text, page, *field = value
            params = {"owner": self.config.organization, "p": page, "pageSize": 100}
            if text:
                # Casdoor returns every row whose field contains the text.
                params.update(field=field[0] if field else "users", value=text)
            return (
                "GET",
                "/api/get-permissions",
                dict(params=params),
            )
        if operation in {"add-permission", "delete-permission"}:
            return "POST", "/api/" + operation, dict(json=value)
        if operation not in {"enforce", "batch-enforce"}:
            raise Denied("unsupported_rpc")
        return (
            "POST",
            "/api/" + operation,
            dict(params={"modelId": self.config.model_id}, json=value),
        )

    def call(self, operation, value, deadline):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise Denied("sync_on_event_loop")
        budget = deadline.remaining(1)
        method, path, kwargs = self._arguments(operation, value)
        try:
            return self._rpc.run(
                Deadline(time.monotonic() + budget),
                lambda: self._decode(
                    self._sync.request(
                        method,
                        path,
                        **kwargs,
                        timeout=httpx.Timeout(
                            budget, connect=min(0.25, budget), pool=min(0.25, budget)
                        ),
                    ),
                    permissions=operation == "get-permissions",
                ),
            )
        except (httpx.HTTPError, TimeoutError):
            raise Denied("rpc_error") from None

    async def acall(self, operation, value, deadline):
        await _aacquire_slot(self._slots, deadline)
        try:
            budget = deadline.remaining(1)
            method, path, kwargs = self._arguments(operation, value)
            loop = asyncio.get_running_loop()
            if loop not in self._async:
                self._async[loop] = httpx.AsyncClient(
                    **self._options, transport=self._async_transport
                )
            async with asyncio.timeout(budget):
                response = await self._async[loop].request(
                    method,
                    path,
                    **kwargs,
                    timeout=httpx.Timeout(
                        budget, connect=min(0.25, budget), pool=min(0.25, budget)
                    ),
                )
                return self._decode(response, permissions=operation == "get-permissions")
        except (httpx.HTTPError, TimeoutError):
            raise Denied("rpc_error") from None
        finally:
            self._slots.release()
