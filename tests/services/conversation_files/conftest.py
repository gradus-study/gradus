# MIT-licensed project file (not derived from DeepTutor sources).
"""A signed-in student, and the outside of the server: recognition, LibreOffice and the clock.

These tests need a POSIX system, as the server runs on: the stand-in for LibreOffice is a
`/bin/sh` script made executable with chmod and found through a colon-separated PATH.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil

import pytest

from deeptutor.services.ocr import provider
from deeptutor.services.rag import attachment_retention, attachments
from deeptutor.services.session import sqlite_store
from tests._support.conversation_files import Clock, Conversation
from tests._support.recognition_server import TOKEN, RecognitionServer


@pytest.fixture
def ocr_budget(tmp_path, monkeypatch):
    """What the server may spend on one recognition by its own service; there is no other one."""
    path = tmp_path / "ocr_incremental.json"
    monkeypatch.setenv("DEEPTUTOR_OCR_INCREMENTAL_FILE", str(path))
    engines = tmp_path / "ocr_engines.json"
    engines.write_text('{"ocr_chain": ["ovisocr3"]}')
    monkeypatch.setenv("DEEPTUTOR_OCR_ENGINES_FILE", str(engines))

    def allow(usd: float) -> None:
        path.write_text(json.dumps({"modal": {"max_usd": usd, "max_usd_worst": usd}}))

    allow(0.5)
    return allow


@pytest.fixture
def recognition(ocr_budget, monkeypatch):
    server = RecognitionServer()
    monkeypatch.setenv("GRADUS_OCR_URL", server.url)
    monkeypatch.setenv("GRADUS_OCR_TOKEN", TOKEN)
    yield server
    server.close()


@pytest.fixture
def start(explicit_account, recognition, library_search):
    """Start a conversation, of the signed-in student unless another account is named."""

    async def start(session_id: str, account_id: str = explicit_account.id) -> Conversation:
        return await Conversation.start(account_id, session_id)

    return start


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch, attachments, attachment_retention, provider, sqlite_store)


class Office:
    """A LibreOffice command that hands out a prepared PDF and keeps the file it was given."""

    def __init__(self, folder: Path, monkeypatch) -> None:
        folder.mkdir()
        self._pdf, self._given = folder / "result.pdf", folder / "given"
        self._command = folder / "soffice"
        self.run('cp "$source" "$folder/given.tmp" && mv "$folder/given.tmp" "$folder/given"')
        monkeypatch.setenv("PATH", str(folder), prepend=":")

    def run(self, script: str) -> None:
        """Do this, then write the PDF where LibreOffice was told to."""
        self._command.write_text(
            f'#!/bin/sh\nfolder="{self._command.parent}"\n'
            'while [ $# -gt 1 ]; do [ "$1" = --outdir ] && out="$2"; shift; done\nsource="$1"\n'
            f'{script} || exit 1\ncp "$folder/result.pdf" "$out/source.pdf"\n'
        )
        self._command.chmod(0o755)

    def converts_to(self, pdf: bytes) -> None:
        self._pdf.write_bytes(pdf)

    def uninstall(self) -> None:
        self._command.unlink()

    @property
    def given(self) -> bytes | None:
        return self._given.read_bytes() if self._given.is_file() else None


@pytest.fixture
def office(tmp_path, monkeypatch):
    assert shutil.which("sh")
    return Office(tmp_path / "office", monkeypatch)
