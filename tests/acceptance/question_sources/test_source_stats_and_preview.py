"""Per-source statistics and the read-only item preview; solutions are shown by the item route only."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from tests.acceptance.question_bank.harness import SRC_A, SRC_C, expected_item_id

BASE = "/api/question-bank"


def test_stats_count_chapters_solutions_verifiability_verification_and_stale(admin_api) -> None:
    client = admin_api(seeded=True)
    stats = client.get(f"{BASE}/sources/{SRC_A}/stats").json()

    # SRC_A holds 9 items: 7 active, 1 draft, 1 stale.
    assert stats["total"] == 9
    assert stats["stale_count"] == 1
    assert stats["by_status"] == {"draft": 1, "active": 7, "stale": 1, "retired": 0}
    assert {c["chapter_key"]: c["count"] for c in stats["chapters"]} == {"ch01": 3, "ch02": 2, "ch03": 4}
    assert stats["verifiability"] == {"V1": 6, "V2": 1, "V3": 2}
    # 1.3 has no solution and the only one of 2.1 failed verification.
    assert stats["with_usable_solution"] == 7 and stats["with_any_solution"] == 7
    assert abs(stats["usable_solution_share"] - 7 / 9) < 1e-9
    assert stats["verification"] == {"pending": 0, "verified": 7, "failed": 1}
    # Scorable and servable: V1 with a usable solution and status active (draft and stale items do not count).
    assert stats["gradable"] == 3


def test_stats_of_an_empty_source_are_zero_not_an_error(admin_api) -> None:
    client = admin_api()
    client.post(f"{BASE}/sources", json={"source_id": "synth-empty", "name": "SYNTH empty", "kind": "workbook"})
    stats = client.get(f"{BASE}/sources/synth-empty/stats").json()
    assert stats["total"] == 0 and stats["usable_solution_share"] == 0 and stats["any_solution_share"] == 0 and stats["chapters"] == []
    assert stats["stale_count"] == 0


def test_stats_leave_out_retired_items(admin_api) -> None:
    client = admin_api(seeded=True)
    from tests.acceptance.question_bank.harness import item

    client.store.upsert_batch(SRC_C, [item("9.9", status="retired", document_key="doc-c")], [])
    assert client.get(f"{BASE}/sources/{SRC_C}/stats").json()["total"] == 1


def test_source_list_carries_item_counts(admin_api) -> None:
    client = admin_api(seeded=True)
    rows = {s["source_id"]: s for s in client.get(f"{BASE}/sources").json()["sources"]}
    assert rows[SRC_A]["item_count"] == 9 and rows[SRC_A]["active_count"] == 7
    # The overview's scorable count agrees with the source's own statistics.
    stats = client.get(f"{BASE}/sources/{SRC_A}/stats").json()
    assert rows[SRC_A]["gradable_count"] == stats["gradable"] == 3


def test_item_list_is_paged_in_book_order_and_has_no_solution_fields(admin_api) -> None:
    client = admin_api(seeded=True)
    page = client.get(f"{BASE}/sources/{SRC_A}/items", params={"limit": 4}).json()
    assert page["total"] == 9 and len(page["items"]) == 4
    assert [i["number_label"] for i in page["items"]] == ["1.1", "1.2", "1.3", "2.1"]
    second = client.get(f"{BASE}/sources/{SRC_A}/items", params={"limit": 4, "offset": 4}).json()
    assert [i["number_label"] for i in second["items"]][0] == "2.2"
    chapter = client.get(f"{BASE}/sources/{SRC_A}/items", params={"chapter_key": "ch02"}).json()
    assert chapter["total"] == 2
    for row in page["items"]:
        assert not {"solution", "solutions", "final_answer", "accepted_answers", "text", "explanation"} & set(row)
    assert "SYNTH-FINAL" not in str(page) and "worked solution" not in str(page)


def test_item_preview_returns_the_solution_to_an_administrator(admin_api) -> None:
    client = admin_api(seeded=True)
    body = client.get(f"{BASE}/items/{expected_item_id(SRC_A, '1.1')}").json()
    assert body["item"]["stem"] == "SYNTH stem 1.1"
    assert body["item"]["gradable"] is True
    assert body["item"]["kp_labels"] == ["kp-1"]
    assert [s["origin"] for s in body["solutions"]] == ["official"]
    assert body["solutions"][0]["text"] == "SYNTH worked solution for 1.1"
    assert body["solutions"][0]["final_answer"] == "SYNTH-FINAL"
    assert body["solutions"][0]["verification_status"] == "verified"


def test_item_preview_shows_a_failed_solution_to_the_administrator_only_as_failed(admin_api) -> None:
    client = admin_api(seeded=True)
    body = client.get(f"{BASE}/items/{expected_item_id(SRC_A, '2.1')}").json()
    assert body["solutions"][0]["verification_status"] == "failed"
    assert body["item"]["gradable"] is False


def test_unknown_item_is_404(admin_api) -> None:
    assert admin_api().get(f"{BASE}/items/{'0' * 32}").json()["detail"]["code"] == "item_not_found"


def test_a_learner_never_receives_a_solution_from_any_route(admin_api) -> None:
    client = admin_api("user", seeded=True)
    for path in (
        f"{BASE}/items/{expected_item_id(SRC_A, '1.1')}",
        f"{BASE}/sources/{SRC_A}/items",
        f"{BASE}/sources/{SRC_A}/stats",
        f"{BASE}/sources",
    ):
        text = client.get(path).text
        assert "SYNTH-FINAL" not in text and "worked solution" not in text, path


def test_usable_and_any_solution_coverage_are_counted_separately(admin_api) -> None:
    from tests.acceptance.question_bank.harness import item, solution

    client = admin_api(seeded=True)
    client.store.upsert_batch(
        SRC_C,
        [item("8.1", document_key="doc-c"), item("8.2", document_key="doc-c")],
        [solution("8.1", origin="ai_generated", verification="pending"), solution("8.2", origin="official")],
    )
    stats = client.get(f"{BASE}/sources/{SRC_C}/stats").json()
    assert stats["total"] == 3
    # 1.1 (ai_generated, verified) and 8.2 (official) are usable; 8.1 (pending AI) only counts as any.
    assert stats["with_usable_solution"] == 2
    assert stats["with_any_solution"] == 3


def test_chapters_are_in_natural_order_in_stats_and_item_list(admin_api) -> None:
    from tests.acceptance.question_bank.harness import add_source, item, solution

    client = admin_api()
    add_source(client.store, "synth-nat", kind="workbook")
    keys = ["ch10", "ch2", "ch1"]
    client.store.upsert_batch(
        "synth-nat",
        [item(f"{k}.1", chapter_key=k, chapter_label=f"SYNTH {k}", ordinal=1, document_key=None) for k in keys],
        [],
    )
    stats = client.get(f"{BASE}/sources/synth-nat/stats").json()
    assert [c["chapter_key"] for c in stats["chapters"]] == ["ch1", "ch2", "ch10"]
    listed = client.get(f"{BASE}/sources/synth-nat/items").json()["items"]
    assert [i["chapter_key"] for i in listed] == ["ch1", "ch2", "ch10"]


def test_a_retired_item_can_still_be_previewed_and_says_so(admin_api) -> None:
    from tests.acceptance.question_bank.harness import item, solution

    client = admin_api(seeded=True)
    client.store.upsert_batch(SRC_C, [item("9.9", status="retired", document_key="doc-c")], [solution("9.9")])
    body = client.get(f"{BASE}/items/{expected_item_id(SRC_C, '9.9')}").json()
    assert body["item"]["status"] == "retired"
    listed = client.get(f"{BASE}/sources/{SRC_C}/items").json()["items"]
    assert "9.9" not in [i["number_label"] for i in listed]


def test_empty_chapter_key_can_be_filtered(admin_api) -> None:
    from tests.acceptance.question_bank.harness import add_source, item

    client = admin_api()
    add_source(client.store, "synth-nochap", kind="workbook")
    client.store.upsert_batch(
        "synth-nochap",
        [item("1", chapter_key="", chapter_label="", document_key=None), item("2", document_key=None)],
        [],
    )
    page = client.get(f"{BASE}/sources/synth-nochap/items", params={"chapter_key": ""}).json()
    assert [i["number_label"] for i in page["items"]] == ["1"]


def test_chapter_keys_with_superscript_or_non_ascii_digits_do_not_break_ordering(admin_api) -> None:
    from tests.acceptance.question_bank.harness import add_source, item

    client = admin_api()
    add_source(client.store, "synth-odd", kind="workbook")
    keys = ["ch²", "²", "ch2²", "ch10", "ch2", "ch٣", "ch"]
    client.store.upsert_batch(
        "synth-odd",
        [item(f"{i}", chapter_key=k, chapter_label=f"SYNTH {k}", ordinal=1, document_key=None) for i, k in enumerate(keys)],
        [],
    )
    stats = client.get(f"{BASE}/sources/synth-odd/stats")
    assert stats.status_code == 200
    assert len(stats.json()["chapters"]) == len(keys)
    assert client.get(f"{BASE}/sources/synth-odd/items").status_code == 200
