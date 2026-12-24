"""Answer-page origin, confidence, the printed-page offset and editable chapter page spans."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path
import sqlite3

BASE = "/api/question-bank"


def _textbook(**extra):
    return {"name": "SYNTH control theory", "kind": "textbook", "kb_name": "synth-kb",
            "document_key": "synth-book.pdf", **extra}


def test_answer_pages_carry_origin_confidence_and_the_printed_offset(admin_api) -> None:
    client = admin_api()
    plain = client.post(f"{BASE}/sources", json=_textbook(answer_page_index_ranges=[[311, 339]])).json()["source"]
    assert plain["answer_page_origin"] == "manual"
    assert plain["answer_page_confidence"] is None
    assert plain["printed_page_one_index"] is None
    assert plain["chapter_page_ranges"] == []

    detected = client.post(
        f"{BASE}/sources",
        json=_textbook(
            answer_page_index_ranges=[[311, 339]],
            answer_page_origin="auto",
            answer_page_confidence=0.62,
            printed_page_one_index=9,
            chapter_page_ranges=[
                {"chapter_key": "ch01", "page_index_start": 0, "page_index_end": 31, "origin": "auto",
                 "confidence": 0.9},
                {"chapter_key": "ch02", "page_index_start": 32, "page_index_end": 77},
            ],
        ),
    ).json()["source"]
    assert detected["answer_page_origin"] == "auto"
    assert detected["answer_page_confidence"] == 0.62
    assert detected["printed_page_one_index"] == 9
    assert [
        (c["chapter_key"], c["page_index_start"], c["page_index_end"], c["origin"], c["confidence"])
        for c in detected["chapter_page_ranges"]
    ] == [
        ("ch01", 0, 31, "auto", 0.9),
        ("ch02", 32, 77, "manual", None),
    ]


def test_an_edit_can_turn_a_range_manual_and_clear_the_offset(admin_api) -> None:
    client = admin_api()
    source = client.post(
        f"{BASE}/sources",
        json=_textbook(answer_page_origin="auto", answer_page_confidence=0.4, printed_page_one_index=9),
    ).json()["source"]
    url = f"{BASE}/sources/{source['source_id']}"
    # An edit that does not mention them keeps both values.
    kept = client.put(url, json={"edition": "2"}).json()["source"]
    assert (kept["answer_page_origin"], kept["answer_page_confidence"]) == ("auto", 0.4)
    assert kept["printed_page_one_index"] == 9
    manual = client.put(
        url,
        json={"answer_page_index_ranges": [[10, 12]], "answer_page_origin": "manual",
              "answer_page_confidence": None, "printed_page_one_index": None},
    ).json()["source"]
    assert manual["answer_page_index_ranges"] == [[10, 12]]
    assert manual["answer_page_origin"] == "manual"
    assert manual["answer_page_confidence"] is None
    assert manual["printed_page_one_index"] is None


def test_out_of_range_origin_and_confidence_are_refused(admin_api) -> None:
    client = admin_api()
    assert client.post(f"{BASE}/sources", json=_textbook(answer_page_origin="guess")).status_code == 422
    assert client.post(f"{BASE}/sources", json=_textbook(answer_page_confidence=1.5)).status_code == 422
    assert client.post(f"{BASE}/sources", json=_textbook(answer_page_confidence=-0.1)).status_code == 422
    assert client.post(f"{BASE}/sources", json=_textbook(printed_page_one_index=-1)).status_code == 422


def test_chapter_ranges_are_refused_when_duplicated_overlapping_or_inverted(admin_api) -> None:
    client = admin_api()
    def attempt(ranges):
        return client.post(f"{BASE}/sources", json=_textbook(chapter_page_ranges=ranges))

    duplicate = attempt([
        {"chapter_key": "ch01", "page_index_start": 0, "page_index_end": 9},
        {"chapter_key": "ch01", "page_index_start": 20, "page_index_end": 29},
    ])
    assert duplicate.status_code == 422
    overlapping = attempt([
        {"chapter_key": "ch01", "page_index_start": 0, "page_index_end": 29},
        {"chapter_key": "ch02", "page_index_start": 20, "page_index_end": 49},
    ])
    assert overlapping.json()["detail"]["code"] == "overlapping_chapter_pages"
    inverted = attempt([{"chapter_key": "ch01", "page_index_start": 9, "page_index_end": 0}])
    assert inverted.status_code == 422
    blank = attempt([{"chapter_key": "  ", "page_index_start": 0, "page_index_end": 9}])
    assert blank.status_code == 422


def test_editing_the_chapter_ranges_replaces_the_stored_spans(admin_api) -> None:
    client = admin_api()
    source = client.post(
        f"{BASE}/sources",
        json=_textbook(chapter_page_ranges=[{"chapter_key": "ch01", "page_index_start": 0, "page_index_end": 9}]),
    ).json()["source"]
    url = f"{BASE}/sources/{source['source_id']}"
    replaced = client.put(
        url,
        json={"chapter_page_ranges": [
            {"chapter_key": "ch01", "page_index_start": 0, "page_index_end": 9, "origin": "auto", "confidence": 0.95},
            {"chapter_key": "ch02", "page_index_start": 10, "page_index_end": 19},
        ]},
    ).json()["source"]
    assert [c["chapter_key"] for c in replaced["chapter_page_ranges"]] == ["ch01", "ch02"]
    assert client.store.chapter_spans([source["source_id"]]) == {
        (source["source_id"], "ch01"): (0, 9),
        (source["source_id"], "ch02"): (10, 19),
    }
    emptied = client.put(url, json={"chapter_page_ranges": []}).json()["source"]
    assert emptied["chapter_page_ranges"] == []
    # An edit that does not mention the chapter ranges leaves them alone.
    client.put(url, json={"chapter_page_ranges": [{"chapter_key": "ch01", "page_index_start": 0,
                                                   "page_index_end": 9}]})
    kept = client.put(url, json={"edition": "3"}).json()["source"]
    assert [c["chapter_key"] for c in kept["chapter_page_ranges"]] == ["ch01"]


def test_moving_to_another_book_clears_origins_and_the_printed_offset(admin_api) -> None:
    client = admin_api()
    source = client.post(
        f"{BASE}/sources",
        json=_textbook(
            answer_page_index_ranges=[[300, 320]],
            answer_page_origin="auto",
            answer_page_confidence=0.55,
            printed_page_one_index=9,
            chapter_page_ranges=[{"chapter_key": "ch01", "page_index_start": 0, "page_index_end": 9}],
        ),
    ).json()["source"]
    moved = client.put(
        f"{BASE}/sources/{source['source_id']}", json={"document_key": "synth-other.pdf"}
    ).json()["source"]
    assert moved["answer_page_index_ranges"] == []
    assert moved["chapter_page_ranges"] == []
    assert moved["answer_page_origin"] == "manual"
    assert moved["answer_page_confidence"] is None
    assert moved["printed_page_one_index"] is None


def test_an_older_bank_gains_the_page_range_columns_with_manual_defaults(tmp_path: Path) -> None:
    db = tmp_path / "old.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE qb_sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,"
            " subject TEXT NOT NULL DEFAULT '', kb_name TEXT, document_key TEXT,"
            " solution_kb_name TEXT, solution_document_key TEXT,"
            " answer_page_index_ranges_json TEXT NOT NULL DEFAULT '[]',"
            " edition TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '', adapter TEXT NOT NULL DEFAULT '',"
            " license TEXT NOT NULL DEFAULT '', attribution TEXT NOT NULL DEFAULT '',"
            " display_mode TEXT NOT NULL DEFAULT 'original',"
            " enabled INTEGER NOT NULL DEFAULT 0, owner_user_id TEXT, import_status TEXT NOT NULL DEFAULT '',"
            " created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE qb_chapter_spans (source_id TEXT NOT NULL, chapter_key TEXT NOT NULL,"
            " page_index_start INTEGER NOT NULL, page_index_end INTEGER NOT NULL,"
            " PRIMARY KEY (source_id, chapter_key))"
        )
        conn.execute(
            "INSERT INTO qb_sources (source_id, name, kind, created_at, updated_at)"
            " VALUES ('synth-old', 'SYNTH old', 'textbook', 1, 1)"
        )
        conn.execute(
            "INSERT INTO qb_chapter_spans VALUES ('synth-old', 'ch01', 2, 14)"
        )
    from deeptutor.learning.qbank.schema import ensure_schema
    from deeptutor.learning.qbank.store import QuestionBankStore

    with sqlite3.connect(db) as conn:
        ensure_schema(conn)
    store = QuestionBankStore(db)
    source = store.get_source("synth-old")
    assert (source["answer_page_origin"], source["answer_page_confidence"]) == ("manual", None)
    assert source["printed_page_one_index"] is None
    spans = store.chapter_spans_detail(["synth-old"])
    assert spans == [
        {"source_id": "synth-old", "chapter_key": "ch01", "page_index_start": 2, "page_index_end": 14,
         "origin": "manual", "confidence": None}
    ]
    # The plain span view keeps its old shape: the origin and confidence columns stay out of it.
    assert store.chapter_spans(["synth-old"]) == {("synth-old", "ch01"): (2, 14)}


def test_confidence_belongs_to_a_detection_only(admin_api) -> None:
    client = admin_api()
    # A hand-entered range carries no confidence, whatever the request says.
    manual = client.post(
        f"{BASE}/sources",
        json=_textbook(
            answer_page_index_ranges=[[0, 9]],
            answer_page_origin="manual",
            answer_page_confidence=0.9,
            chapter_page_ranges=[
                {"chapter_key": "ch01", "page_index_start": 0, "page_index_end": 9,
                 "origin": "manual", "confidence": 0.9},
            ],
        ),
    ).json()["source"]
    assert manual["answer_page_confidence"] is None
    assert manual["chapter_page_ranges"][0]["confidence"] is None
    # A detection with no confidence recorded reads as 0: no evidence, so the review badge fires.
    detected = client.post(
        f"{BASE}/sources",
        json=_textbook(
            answer_page_index_ranges=[[0, 9]],
            answer_page_origin="auto",
            chapter_page_ranges=[
                {"chapter_key": "ch01", "page_index_start": 0, "page_index_end": 9, "origin": "auto"},
            ],
        ),
    ).json()["source"]
    assert detected["answer_page_confidence"] == 0.0
    assert detected["chapter_page_ranges"][0]["confidence"] == 0.0
    # Turning a detection into a hand-entered range drops its confidence in the same edit.
    edited = client.put(
        f"{BASE}/sources/{detected['source_id']}", json={"answer_page_origin": "manual"}
    ).json()["source"]
    assert edited["answer_page_confidence"] is None


def _bound_book(tmp_path: Path, monkeypatch, pages: int = 420) -> str:
    """A library whose book has a published, measured length; returns its document key."""
    from deeptutor.api.routers import question_bank
    from tests.acceptance.question_sources.published_books import publish_book

    root = tmp_path / "kbs"
    key = "SYNTH Analysis 2nd edition.pdf"
    raw = root / "synth-kb" / "raw" / key
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text("SYNTH placeholder", encoding="utf-8")
    assert publish_book(root, "synth-kb", key, pages=pages)["page_count"] == pages

    class _Library:
        def list_knowledge_bases(self) -> list[str]:
            return ["synth-kb"]

        def get_knowledge_base_path(self, name: str) -> Path:
            return root / name

    monkeypatch.setattr(question_bank, "_kb_manager", lambda: _Library())
    return key


def test_pages_beyond_the_published_book_are_refused(admin_api, tmp_path: Path, monkeypatch) -> None:
    client = admin_api()
    key = _bound_book(tmp_path, monkeypatch, pages=420)
    bound = {"kb_name": "synth-kb", "document_key": key}
    # PDF page 420 is index 419: the last page there is.
    ok = client.post(
        f"{BASE}/sources",
        json=_textbook(
            **bound,
            answer_page_index_ranges=[[400, 419]],
            printed_page_one_index=419,
            chapter_page_ranges=[{"chapter_key": "ch01", "page_index_start": 0, "page_index_end": 419}],
        ),
    )
    assert ok.status_code == 201
    for extra in (
        {"answer_page_index_ranges": [[400, 420]]},
        {"printed_page_one_index": 420},
        {"chapter_page_ranges": [{"chapter_key": "ch01", "page_index_start": 0, "page_index_end": 420}]},
    ):
        response = client.post(f"{BASE}/sources", json=_textbook(**bound, **extra))
        assert response.status_code == 422, extra
        assert response.json()["detail"]["code"] == "pages_beyond_book"
    # The same numbers are fine for a book whose length nobody measured.
    unbound = client.post(
        f"{BASE}/sources", json=_textbook(answer_page_index_ranges=[[400, 900]])
    )
    assert unbound.status_code == 201
    url = f"{BASE}/sources/{ok.json()['source']['source_id']}"
    assert client.put(url, json={"answer_page_index_ranges": [[0, 420]]}).status_code == 422
    assert client.put(url, json={"chapter_page_ranges": [
        {"chapter_key": "ch02", "page_index_start": 0, "page_index_end": 500}
    ]}).status_code == 422


def test_a_refused_book_change_leaves_the_stored_spans_alone(admin_api) -> None:
    client = admin_api()
    source = client.post(
        f"{BASE}/sources",
        json=_textbook(
            answer_page_index_ranges=[[300, 320]],
            chapter_page_ranges=[{"chapter_key": "ch01", "page_index_start": 0, "page_index_end": 9}],
        ),
    ).json()["source"]
    url = f"{BASE}/sources/{source['source_id']}"
    refused = client.put(
        url,
        json={
            "document_key": "synth-other.pdf",
            "chapter_page_ranges": [
                {"chapter_key": "ch01", "page_index_start": 0, "page_index_end": 29},
                {"chapter_key": "ch02", "page_index_start": 20, "page_index_end": 49},
            ],
        },
    )
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "overlapping_chapter_pages"
    # Nothing was written: the book, the answer pages and the chapter spans are all still the old ones.
    kept = client.get(f"{BASE}/sources").json()["sources"]
    row = next(s for s in kept if s["source_id"] == source["source_id"])
    assert row["document_key"] == "synth-book.pdf"
    assert row["answer_page_index_ranges"] == [[300, 320]]
    assert [(c["chapter_key"], c["page_index_start"], c["page_index_end"]) for c in row["chapter_page_ranges"]] == [
        ("ch01", 0, 9)
    ]


def test_a_bank_with_more_sources_than_sqlite_variables_still_lists(admin_api) -> None:
    client = admin_api()
    store = client.store
    for i in range(1100):
        store.add_source(f"synth-{i:04d}", name=f"SYNTH {i}", kind="textbook")
    store.set_chapter_spans("synth-1099", {"ch01": (0, 9)})
    rows = client.get(f"{BASE}/sources").json()["sources"]
    assert len(rows) == 1100
    last = next(s for s in rows if s["source_id"] == "synth-1099")
    assert [c["chapter_key"] for c in last["chapter_page_ranges"]] == ["ch01"]
