# MIT-licensed project file (not derived from DeepTutor sources).
"""Sent files whose library has records that cannot be read.

The conversation, the library and the recognition queue are those of ``test_tm_library_copies`` and
``test_tm_library_scans``.
"""

from __future__ import annotations

import asyncio

from deeptutor.access.account import account_context, get_current_user
from deeptutor.multi_user.paths import get_admin_path_service
from tests.adapters.test_tm_library_copies import BOOK, MINE, NAME, again
from tests.adapters.test_tm_library_copies import chat as chat
from tests.adapters.test_tm_library_scans import SCAN, upload_task
from tests.adapters.test_tm_library_scans import ocr as ocr
from tests.adapters.test_tm_own_materials import world as world  # noqa: F401
from tests.api.test_library_access import library_api as library_api  # noqa: F401
from tests.api.test_library_sharing import shared as shared

DAMAGED = b'{"file_hashes":'


def test_a_saved_file_is_not_reported_as_deleted(chat, ocr):
    chat.send(("a", NAME, BOOK))
    records = ocr.folder() / "metadata.json"
    records.write_bytes(DAMAGED)
    assert chat.state() == "kept"
    assert ocr.page_status()["saved_to_library"] is True
    # A retained original is not authority to bypass an unreadable destination registry.
    result = chat.read()
    assert (result["outcome"], result["reason_code"]) == ("unavailable", "dependency_unavailable")
    assert "pages" not in result


def test_a_file_sent_again_is_not_saved_again(chat, ocr, caplog):
    """Whether the library read it in is unknown, so nothing is started over."""
    chat.send(("a", NAME, BOOK))
    records = ocr.folder() / "metadata.json"
    records.write_bytes(DAMAGED)
    again(chat)
    assert [len(files) for files in chat.libraries().values()] == [1]
    assert (len(chat.indexed), records.read_bytes()) == (1, DAMAGED)
    assert "Attachment was not kept" not in caplog.text


def test_a_scan_in_the_students_library_is_reported_as_failed(chat, ocr):
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    ocr.recognize()
    assert ocr.page_status()["state"] == "parsed"
    (ocr.folder() / "metadata.json").write_bytes(DAMAGED)
    assert ocr.page_status()["state"] == "failed"
    result = chat.read()
    assert (result["outcome"], result["reason_code"]) == ("unavailable", "dependency_unavailable")
    assert "pages" not in result
    assert "Student files unreadable: 1." in ocr.ask()["notes"]


def test_a_scan_in_a_shared_library_stays_readable(chat, ocr):
    """The index of the shared library tells that it has the book."""
    chat.world.textbook({"other.md": "# Sampling\n\nThe Nyquist frequency."})
    base = get_admin_path_service().get_knowledge_bases_root()
    book = base / "textbooks" / "raw" / "book.pdf"
    book.write_bytes(SCAN)
    with account_context("operator"):
        owner = get_current_user()
        asyncio.run(upload_task("textbooks", str(base), [str(book)], "task", owner=owner))
    ocr.recognize()
    chat.send(("a", "scan.pdf", SCAN))
    assert MINE not in chat.libraries()
    (base / "textbooks" / "metadata.json").write_bytes(DAMAGED)
    status = ocr.page_status()
    assert (status["state"], status["failure"]) == ("parsed", None)
    assert chat.read()["reason_code"] == "too_long"
    assert not any("unreadable" in note for note in ocr.ask()["notes"])
