# MIT-licensed project file (not derived from DeepTutor sources).
"""How often a Chinese question reaches the right page of an English lecture.

The student's libraries have no vectors. The English keywords stand in for what the query writer
adds; without them every English page is given to the reranker. No model is called.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import socket

import pytest

from deeptutor.services.rag.pipelines.library_search.own_libraries import OwnLibraries


def test_own_library_search_reports_service_outage(tmp_path, library_search, monkeypatch):
    library = tmp_path / "notes"
    library_search_label = library_search.fresh_label()
    (library / "metadata.json").parent.mkdir(parents=True)
    (library / "metadata.json").write_text(
        '{"library_search_label": "' + library_search_label + '"}', encoding="utf-8"
    )
    (library / "raw").mkdir()
    (library / "raw" / "note.md").write_text("Synthetic note.", encoding="utf-8")
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        monkeypatch.setenv(
            "LIBRARY_SEARCH_SERVICE_URL", f"http://127.0.0.1:{port.getsockname()[1]}"
        )
        opened = asyncio.run(OwnLibraries.open({"own": library}))
        result = asyncio.run(
            opened.search(
                None,
                "synthetic",
                ["synthetic"],
                is_held=lambda _source: False,
                translated=False,
                timeout=0.1,
            )
        )
    assert result.failure == "search_failed"
