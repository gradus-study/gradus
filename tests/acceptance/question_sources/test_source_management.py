"""Register, edit, enable and disable sources."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import sqlite3

from tests.acceptance.question_bank.harness import SRC_A

BASE = "/api/question-bank/sources"


def _body(**extra):
    return {"name": "SYNTH register me", "kind": "workbook", "subject": "SYNTH math", **extra}


def test_register_creates_a_disabled_source_with_a_generated_id(admin_api) -> None:
    client = admin_api()
    created = client.post(
        BASE,
        json=_body(subject="SYNTH subject", license="CC BY 4.0", attribution="SYNTH author"),
    )
    assert created.status_code == 201
    source = created.json()["source"]
    assert source["enabled"] is False
    assert source["source_id"].startswith("src-")
    assert source["subject"] == "SYNTH subject"
    assert source["license"] == "CC BY 4.0"
    assert source["attribution"] == "SYNTH author"
    assert source["display_mode"] == "original"
    assert [s["source_id"] for s in client.get(BASE).json()["sources"]] == [source["source_id"]]


def test_register_rejects_bad_kind_display_mode_id_and_duplicates(admin_api) -> None:
    client = admin_api()
    assert client.post(BASE, json=_body(kind="nonsense")).json()["detail"]["code"] == "invalid_kind"
    assert client.post(BASE, json=_body(display_mode="x")).json()["detail"]["code"] == "invalid_display_mode"
    assert client.post(BASE, json=_body(source_id="../bad")).json()["detail"]["code"] == "invalid_source_id"
    assert client.post(BASE, json=_body(source_id="synth-one")).status_code == 201
    assert client.post(BASE, json=_body(source_id="synth-one")).json()["detail"]["code"] == "source_exists"
    assert client.post(BASE, json={"name": "", "kind": "workbook"}).status_code == 422


def test_edit_changes_only_the_fields_sent_and_keeps_enabled(admin_api) -> None:
    client = admin_api(seeded=True)
    before = client.store.get_source(SRC_A)
    response = client.put(f"{BASE}/{SRC_A}", json={"name": "SYNTH renamed", "display_mode": "bilingual", "edition": "2"})
    assert response.status_code == 200
    after = response.json()["source"]
    assert (after["name"], after["display_mode"], after["edition"]) == ("SYNTH renamed", "bilingual", "2")
    assert after["kind"] == before["kind"] and after["kb_name"] == before["kb_name"]
    assert after["enabled"] is True


def test_edit_can_clear_the_knowledge_base_binding(admin_api) -> None:
    client = admin_api(seeded=True)
    response = client.put(f"{BASE}/{SRC_A}", json={"kb_name": "", "document_key": ""})
    assert response.json()["source"]["kb_name"] is None
    assert response.json()["source"]["document_key"] is None


def test_enable_and_disable_toggle_the_source(admin_api) -> None:
    client = admin_api(seeded=True)
    off = client.post(f"{BASE}/{SRC_A}/enabled", json={"enabled": False})
    assert off.json()["source"]["enabled"] is False
    on = client.post(f"{BASE}/{SRC_A}/enabled", json={"enabled": True})
    assert on.json()["source"]["enabled"] is True


def test_a_removed_source_kind_is_readable_and_can_be_switched_off(admin_api) -> None:
    """A row the removed importer left keeps its kind. Reads and the on/off switch still work."""
    client = admin_api(seeded=True)
    with sqlite3.connect(str(client.store.path)) as conn:
        conn.execute("UPDATE qb_sources SET kind = 'open_bank' WHERE source_id = ?", (SRC_A,))

    # The admin still sees the row so it can be re-registered or switched off instead of disappearing.
    listed = {row["source_id"]: row for row in client.get(BASE).json()["sources"]}
    assert listed[SRC_A]["kind"] == "open_bank"
    assert listed[SRC_A]["enabled"] is True

    # The switch only writes ``enabled``; an unknown kind must not make it fail.
    off = client.post(f"{BASE}/{SRC_A}/enabled", json={"enabled": False})
    assert off.status_code == 200
    assert off.json()["source"]["enabled"] is False
    assert client.store.get_source(SRC_A)["kind"] == "open_bank"
    on = client.post(f"{BASE}/{SRC_A}/enabled", json={"enabled": True})
    assert on.status_code == 200
    assert on.json()["source"]["enabled"] is True


def test_a_removed_source_kind_must_be_re_registered_with_a_supported_kind(admin_api) -> None:
    """Editing the row itself keeps refusing until the request carries a supported kind."""
    client = admin_api(seeded=True)
    with sqlite3.connect(str(client.store.path)) as conn:
        conn.execute("UPDATE qb_sources SET kind = 'open_bank' WHERE source_id = ?", (SRC_A,))

    edited = client.put(f"{BASE}/{SRC_A}", json={"name": "SYNTH renamed"})
    assert edited.status_code == 409
    assert edited.json()["detail"]["code"] == "source_kind_unsupported"
    unchanged = client.store.get_source(SRC_A)
    assert (unchanged["kind"], unchanged["name"], unchanged["enabled"]) == ("open_bank", "SYNTH src-a", 1)

    # Sending a valid kind is the explicit way back into the supported vocabulary (the admin form does this
    # once the administrator chooses the book the old source came from).
    repaired = client.put(f"{BASE}/{SRC_A}", json={"kind": "textbook"})
    assert repaired.status_code == 200
    assert repaired.json()["source"]["kind"] == "textbook"


def test_explicit_null_kind_is_a_validation_error(admin_api) -> None:
    client = admin_api(seeded=True)
    response = client.put(f"{BASE}/{SRC_A}", json={"kind": None})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_kind"
    assert client.store.get_source(SRC_A)["kind"] == "textbook"


def test_unknown_source_is_404(admin_api) -> None:
    client = admin_api()
    assert client.put(f"{BASE}/nope", json={"name": "SYNTH"}).json()["detail"]["code"] == "source_not_found"
    assert client.post(f"{BASE}/nope/enabled", json={"enabled": True}).status_code == 404
    assert client.get(f"{BASE}/nope/stats").status_code == 404
    assert client.get(f"{BASE}/nope/items").status_code == 404


def test_creating_an_existing_id_never_overwrites_the_source(admin_api) -> None:
    client = admin_api()
    assert client.post(BASE, json=_body(source_id="synth-dup", name="SYNTH first", edition="1")).status_code == 201
    again = client.post(BASE, json=_body(source_id="synth-dup", name="SYNTH second", edition="2"))
    assert again.status_code == 409
    kept = client.store.get_source("synth-dup")
    assert (kept["name"], kept["edition"]) == ("SYNTH first", "1")


def test_store_create_is_insert_only_and_reports_the_loser(tmp_path) -> None:
    from tests.acceptance.question_bank.harness import new_store

    store = new_store(tmp_path)
    assert store.create_source("synth-x", name="SYNTH a", kind="workbook") is True
    assert store.create_source("synth-x", name="SYNTH b", kind="workbook") is False
    assert store.get_source("synth-x")["name"] == "SYNTH a"


def test_concurrent_creates_of_one_id_yield_exactly_one_winner(tmp_path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from tests.acceptance.question_bank.harness import new_store

    store = new_store(tmp_path)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda i: store.create_source("synth-race", name=f"SYNTH {i}", kind="workbook"), range(8)))
    assert results.count(True) == 1


def test_names_are_trimmed_and_blank_names_rejected(admin_api) -> None:
    client = admin_api()
    assert client.post(BASE, json=_body(name="   ")).status_code == 422
    created = client.post(BASE, json=_body(name="  SYNTH padded  "))
    assert created.json()["source"]["name"] == "SYNTH padded"
    sid = created.json()["source"]["source_id"]
    assert client.put(f"{BASE}/{sid}", json={"name": "  "}).status_code == 422


def test_field_lengths_are_bounded(admin_api) -> None:
    client = admin_api()
    for field, limit in (
        ("name", 200),
        ("subject", 100),
        ("edition", 100),
        ("kb_name", 200),
        ("document_key", 200),
        ("solution_kb_name", 200),
        ("solution_document_key", 200),
        ("url", 500),
        ("license", 200),
        ("license_url", 500),
        ("attribution", 500),
    ):
        value = "https://x.example/" + "a" * limit if field in ("url", "license_url") else "a" * (limit + 1)
        assert client.post(BASE, json=_body(**{field: value})).status_code == 422, field


def test_url_must_be_http_or_https_or_empty(admin_api) -> None:
    client = admin_api()
    for bad in ("javascript:alert(1)", "ftp://x.example/a", "file:///etc/passwd", "example.com"):
        assert client.post(BASE, json=_body(url=bad)).status_code == 422, bad
        assert client.post(BASE, json=_body(license_url=bad)).status_code == 422, bad
    for good in ("", "http://x.example/a", "HTTPS://x.example/b"):
        assert client.post(BASE, json=_body(url=good, license_url=good)).status_code == 201, good
    sid = client.post(BASE, json=_body()).json()["source"]["source_id"]
    assert client.put(f"{BASE}/{sid}", json={"url": "javascript:alert(1)"}).status_code == 422


def test_effective_attribution_defaults_to_the_book_name_and_edition(admin_api) -> None:
    client = admin_api()
    created = client.post(BASE, json=_body(source_id="synth-attr", name="SYNTH Book", edition="第 4 版")).json()["source"]
    assert created["effective_attribution"] == "SYNTH Book 第 4 版"
    named = client.put(f"{BASE}/synth-attr", json={"attribution": "SYNTH Authors, CC BY"}).json()["source"]
    assert named["attribution"] == "SYNTH Authors, CC BY"
    assert named["effective_attribution"] == "SYNTH Authors, CC BY"
    bare = client.post(BASE, json=_body(source_id="synth-bare", name="SYNTH Bare")).json()["source"]
    assert bare["effective_attribution"] == "SYNTH Bare"


def test_a_source_is_enabled_whatever_its_licence_says(admin_api) -> None:
    """The licence is plain metadata: enabling never reads it, whatever the kind or the text."""
    client = admin_api()
    for source_id, kind, licence in (
        ("synth-nolicence", "workbook", ""),
        ("synth-arr", "third_party", "All rights reserved"),
        ("synth-nd", "third_party", "CC BY-ND 4.0"),
    ):
        created = client.post(BASE, json=_body(source_id=source_id, kind=kind, license=licence))
        assert created.status_code == 201
        assert created.json()["source"]["license"] == licence
        enabled = client.post(f"{BASE}/{source_id}/enabled", json={"enabled": True})
        assert enabled.status_code == 200, (kind, licence)
        assert enabled.json()["source"]["enabled"] is True

    # Clearing the licence of an enabled source is an ordinary metadata edit and leaves the source switched on.
    cleared = client.put(f"{BASE}/synth-arr", json={"license": ""})
    assert cleared.status_code == 200
    assert cleared.json()["source"]["license"] == ""
    assert cleared.json()["source"]["enabled"] is True


def test_the_card_provenance_carries_the_effective_attribution(tmp_path) -> None:
    from tests.acceptance.question_bank.harness import (
        SRC_A,
        add_source,
        item,
        new_store,
        select,
        solution,
    )

    store = new_store(tmp_path)
    add_source(store, SRC_A, kind="textbook", kb_name=None, document_key="doc-a")
    store.add_source(SRC_A, name="SYNTH src-a", kind="textbook", edition="2nd")
    store.upsert_batch(SRC_A, [item("1.1")], [solution("1.1")])
    view = select(store).items[0]
    assert view.attribution == "SYNTH src-a 2nd"
    from deeptutor.learning.qbank.service import to_pending_question

    assert to_pending_question(view).provenance["attribution"] == "SYNTH src-a 2nd"
