# MIT-licensed project file (not derived from DeepTutor sources).
"""A PDF followed by its opening index, over HTTP and with the real access check."""

import asyncio
from io import BytesIO
import os
import threading
from types import SimpleNamespace

import pikepdf
import pytest

from deeptutor.api.utils.indexed_pdf import indexed_pdf_response
from deeptutor.services.rag import opening_index
from tests.access.test_casdoor import client as client
from tests.access.test_casdoor import server as server
from tests.access.test_casdoor_owners import owner_files as owner_files
from tests.access.test_casdoor_runtime import casdoor as casdoor
from tests.access.test_raw_file_event_loop import URL
from tests.access.test_raw_file_event_loop import http as http
from tests.services.rag.test_opening_indexes import LARGE

BOOK = URL.format("visible")
pytestmark = pytest.mark.asyncio


@pytest.fixture
def raw(http, owner_files):
    for name in ("visible", "hidden"):
        (owner_files / "knowledge_bases" / name / "raw" / "book.pdf").write_bytes(LARGE)
    return owner_files / "knowledge_bases" / "visible" / "raw"


async def part(http, version, asked, **headers):
    headers = {"Range": f"bytes={asked}", **headers}
    return await http.get(BOOK, params={"opening_index": version}, headers=headers)


async def test_the_reader_gets_one_longer_file_in_parts(http, raw):
    asked = await part(http, "latest", "0-0")
    version = asked.headers["x-opening-index"]
    assert (asked.status_code, asked.content) == (206, b"%")

    whole = await http.get(BOOK, params={"opening_index": version})
    joined = whole.content
    size = len(joined)
    assert whole.status_code == 200
    assert joined.startswith(LARGE) and size > len(LARGE)
    assert whole.headers["content-length"] == str(size)
    assert whole.headers["content-type"] == "application/pdf"
    assert whole.headers["accept-ranges"] == "bytes"
    assert whole.headers["x-content-type-options"] == "nosniff"
    with pikepdf.open(BytesIO(joined)) as pdf:
        assert len(pdf.pages) == 40

    end = len(LARGE)
    for asked, begin, stop in (
        ("0-65535", 0, 65536),
        (f"{end - 10}-{end + 9}", end - 10, end + 10),
        (f"{end - 10}-{end - 1}", end - 10, end),
        (f"{end}-{end}", end, end + 1),
        (f"{end + 5}-", end + 5, size),
        (f"{size - 7}-{size + 65536}", size - 7, size),
        ("-12", size - 12, size),
        (f"-{size + 5}", 0, size),
    ):
        answer = await part(http, version, asked)
        assert answer.status_code == 206, asked
        assert answer.content == joined[begin:stop], asked
        assert answer.headers["content-range"] == f"bytes {begin}-{stop - 1}/{size}"
        assert answer.headers["content-length"] == str(stop - begin)
        assert answer.headers["etag"] == whole.headers["etag"]


async def test_ranges_that_cannot_be_given(http, raw):
    version = (await part(http, "latest", "0-0")).headers["x-opening-index"]
    size = int((await part(http, version, "0-0")).headers["content-range"].split("/")[1])
    for asked in (f"{size}-", "-0"):
        beyond = await part(http, version, asked)
        assert (beyond.status_code, beyond.headers["content-range"]) == (416, f"bytes */{size}")
    for asked in ("5-2", "-", "a-b", "0-1,4-5"):
        whole = await part(http, version, asked)
        assert (whole.status_code, len(whole.content)) == (200, size)


async def test_if_range_only_continues_the_same_file(http, raw):
    first = await part(http, "latest", "0-0")
    version, etag = first.headers["x-opening-index"], first.headers["etag"]
    assert (await part(http, version, "0-9", **{"If-Range": etag})).status_code == 206
    plain = await http.get(BOOK, headers={"Range": "bytes=0-9"})
    assert plain.headers["etag"] != etag
    for other in (plain.headers["etag"], plain.headers["last-modified"], f"W/{etag}"):
        assert (await part(http, version, "0-9", **{"If-Range": other})).status_code == 200


async def test_without_a_fitting_version_the_file_is_sent_as_it_is(http, raw):
    version = (await part(http, "latest", "0-0")).headers["x-opening-index"]
    for params in ({}, {"opening_index": ""}, {"opening_index": "0" * 16}):
        answer = await http.get(BOOK, params=params)
        assert answer.content == LARGE
        assert "x-opening-index" not in answer.headers
    # Replaced while someone reads it: the length tells the reader.
    (raw / "book.pdf").write_bytes(LARGE + b"\n")
    os.utime(raw / "book.pdf", ns=(1, 1))
    answer = await part(http, version, "0-9")
    assert answer.headers["content-range"] == f"bytes 0-9/{len(LARGE) + 1}"


async def test_an_index_finished_later_does_not_change_the_open_file(http, raw, monkeypatch):
    go = asyncio.Event()
    finished = threading.Event()
    run = opening_index.run_in_isolated_process
    store = opening_index._store

    async def slow(*args, **options):
        await go.wait()
        return await run(*args, **options)

    def stored(*args):
        store(*args)
        finished.set()

    async def no_wait(tasks, *, timeout):
        return set(), set(tasks)

    monkeypatch.setattr(opening_index, "run_in_isolated_process", slow)
    monkeypatch.setattr(opening_index, "_store", stored)
    monkeypatch.setattr(
        opening_index, "asyncio", SimpleNamespace(**{**vars(asyncio), "wait": no_wait})
    )
    early = await part(http, "latest", "0-0")
    assert "x-opening-index" not in early.headers
    go.set()
    assert await asyncio.to_thread(finished.wait, 10)
    assert "x-opening-index" in (await part(http, "latest", "0-0")).headers
    # That reader has the plain address.
    plain = await http.get(BOOK, headers={"Range": "bytes=0-0"})
    assert plain.headers["content-range"] == f"bytes 0-0/{len(LARGE)}"


async def test_who_may_not_read_the_library_gets_nothing(http, raw):
    version = (await part(http, "latest", "0-0")).headers["x-opening-index"]
    for value in ("latest", version):
        hidden = await http.get(URL.format("hidden"), params={"opening_index": value})
        assert hidden.status_code == 404
    assert not (raw.parent.parent / "hidden" / ".opening").exists()
    escape = "/api/knowledge-bases/visible/files/%2e%2e/%2e%2e/kb_config.json"
    assert (await http.get(escape, params={"opening_index": "latest"})).status_code == 404
    assert (
        await http.get(
            "/api/knowledge-bases/visible/documents/missing-doc/file",
            params={"opening_index": "latest"},
        )
    ).status_code == 404


async def test_who_is_not_signed_in_gets_no_part(http, raw):
    version = (await part(http, "latest", "0-0")).headers["x-opening-index"]
    http.headers.pop("authorization", None)
    http.headers.pop("cookie", None)
    assert (await part(http, version, "0-9")).status_code == 401


async def test_a_file_replaced_while_it_is_sent_breaks_the_answer(http, raw):
    await part(http, "latest", "0-0")
    book = (raw / "book.pdf").resolve()
    found = opening_index.find(raw.parent.resolve(), book)
    os.utime(book, ns=(1, 1))
    answer = indexed_pdf_response(found, {}, {})
    with pytest.raises(RuntimeError, match="replaced"):
        async for _chunk in answer.body_iterator:
            pytest.fail("Something of the other file was sent")
