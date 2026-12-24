"""A real tm-service turn (loopback DeepTutor, local model and JEV stubs) streams one ``sources``
event after the answer text and before ``done``, numbered like the answer's ``[n]``. No keys, no books, no paid
calls; every string is synthetic.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient

# test_tm_bridge puts tests/stubs on sys.path.
from test_tm_bridge import (  # noqa: F401, I001  (fixtures are used by name)
    TOKEN,
    FakeRetrieval,
    _bridge_factory,
    _configure_service_valves,
    _events,
    _turn_body,
    create_app,
    model_backend,
    service_files,
)
from retrieval_turn_fixtures import NT_DOC, REAL_REQUEST, _dt  # noqa: E402


def _stream(sf: SimpleNamespace, endpoint: Any, *, declared: bool) -> list[dict[str, Any]]:
    _configure_service_valves(sf)
    body = _turn_body(turn_id="cite-1", knowledge_bases=["kb-nt"])
    body["messages"] = [{"role": "user", "content": REAL_REQUEST}]
    if declared:
        body["metadata"]["deeptutor"] = {"citation_sources": True}
    app = create_app(sf.config, retrieval=FakeRetrieval(), bridge=_bridge_factory(endpoint.url, timeout=5.0))
    with TestClient(app) as client:
        response = client.post("/v1/turns", json=body, headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200
    return _events(response.text)


def test_a_declared_turn_streams_the_cited_rows_after_the_text_and_before_done(service_files) -> None:  # noqa: F811
    with _dt() as endpoint:
        events = _stream(service_files, endpoint, declared=True)
    types = [e["type"] for e in events]
    assert types.count("sources") == 1
    last_content = max(i for i, t in enumerate(types) if t == "content")
    assert last_content < types.index("sources") < types.index("done") == len(types) - 1

    text = "".join(e["data"]["content"] for e in events if e["type"] == "content")
    body, references = text.split(":::references[")
    in_text = sorted({int(n) for m in re.finditer(r":cite\[(\d+(?:,\s*\d+)*)", body) for n in re.split(r",\s*", m.group(1))})
    (event,) = [e for e in events if e["type"] == "sources"]
    rows = event["data"]["sources"]
    # The writer cites [1] once.
    assert [r["n"] for r in rows] == in_text == [1]
    (row,) = rows
    assert row["type"] == "rag" and row["kb_name"] == "kb-nt" and row["document_key"] == NT_DOC
    assert isinstance(row["page"], int) and row["page"] >= 1 and row["chunk_id"]
    first_reference = next(line for line in references.splitlines() if line.startswith("::ref[") and '{n="1"}' in line)
    assert str(row["page"]) in first_reference
    assert "text" not in row and "content" not in row


def test_an_undeclared_turn_streams_no_sources_event(service_files) -> None:  # noqa: F811
    with _dt() as endpoint:
        events = _stream(service_files, endpoint, declared=False)
    assert "sources" not in [e["type"] for e in events]
    assert events[-1]["type"] == "done"
