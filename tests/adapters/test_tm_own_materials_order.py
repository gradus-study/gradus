# MIT-licensed project file (not derived from DeepTutor sources).
"""How passages of a textbook and of the student's own files share one answer."""

from __future__ import annotations

from itertools import combinations, product
import random

import pytest

from deeptutor.adapters.tm_service import own_materials


@pytest.mark.parametrize(
    "ranked,top_k,chosen",
    [
        ("OOOOTTT", 4, "OOTT"),
        ("OOOOT", 4, "OOOT"),
        ("OOOOTt", 4, "OOOT"),  # A weak textbook passage takes no place from a strong own one.
        ("OOOOtt", 4, "OOOt"),  # One textbook passage is still reserved when own passages dominate.
        ("TTTTo", 4, "TTTT"),
        ("TTTTO", 4, "TTTO"),
        ("TOOOT", 4, "TOOT"),
        ("OOOTT", 2, "OT"),
        ("TTO", 1, "T"),
        ("TO", 4, "TO"),
    ],
)
def test_places_of_both_sides(ranked, top_k, chosen):
    """T and O are textbook and own passages that count as found; small letters do not."""
    rows = [
        row(side, 0.8 if side.isupper() else 0.2, library_ref="own" if side in "Oo" else "book")
        for side in ranked
    ]
    result = own_materials.choose_rows(rows, top_k, {"own"}, threshold=0.5)
    assert "".join(item["document_key"] for item in result) == chosen


def orders():
    """Every order of up to three passages on each side, and a fixed sample of up to six."""
    for textbook, mine in product(range(1, 4), repeat=2):
        for places in combinations(range(textbook + mine), mine):
            for kinds in product(
                *("Oo" if index in places else "TtB" for index in range(textbook + mine))
            ):
                yield "".join(kinds)
    draw = random.Random(801)
    for _ in range(5000):
        ranked = draw.choices("TtB", k=draw.randint(1, 6)) + draw.choices(
            "Oo", k=draw.randint(1, 6)
        )
        draw.shuffle(ranked)
        yield "".join(ranked)


@pytest.mark.parametrize("mark", [{"discipline_fallback": True}, {"discipline_match": False}])
def test_places_of_both_sides_hold_in_every_order(mark):
    """B matches well but its book does not fit, so it does not count; a backfilled T does."""
    for ranked in orders():
        rows = [
            row(side, 0.8 if side.isupper() else 0.2, library_ref="own" if side in "Oo" else "book")
            | {"place": place, "backfill": place % 2 == 1}
            | (mark if side == "B" else {})
            for place, side in enumerate(ranked)
        ]
        for top_k in range(1, 9):
            result = own_materials.choose_rows(rows, top_k, {"own"}, threshold=0.5)
            places = [item["place"] for item in result]
            chosen = "".join(item["document_key"] for item in result)
            assert len(result) == min(top_k, len(rows)), (ranked, top_k)
            assert places == sorted(set(places)), (ranked, top_k)
            if top_k > 1 and "T" in ranked and "O" in ranked:
                least = min(2, top_k - 1, ranked.count("T"))
                assert chosen.count("T") >= least and "O" in chosen, (ranked, top_k, chosen)
            elif top_k > 1 and "O" in ranked:
                assert "O" in chosen and any(ch in "TtB" for ch in chosen), (ranked, top_k, chosen)
            else:
                assert chosen == ranked[:top_k]


def row(key, score, **values):
    return {
        "document_key": key,
        "text": key,
        "score": score,
        "source_identity": "public_reference",
        **values,
    }


@pytest.mark.parametrize(
    "textbook,own,order",
    [
        ([("a", 0.9), ("b", 0.6)], [("x", 0.7)], "axb"),
        ([("a", 0.9), ("b", 0.6)], [("x", 0.6)], "abx"),
        # Leading layer a, b; c and d are outside the question's discipline.
        ([("a", 0.6), ("b", 0.2), ("c", 0.9, True), ("d", 0.4, True)], [("x", 0.5)], "axbcd"),
        ([("a", 0.6), ("b", 0.2), ("c", 0.45, True), ("d", 0.3, True)], [("x", 0.4)], "abcxd"),
        ([("a", 0.2), ("b", 0.1)], [("x", 0.4), ("y", 0.15)], "xayb"),
        # The textbook was not measured.
        ([("a", None), ("b", None)], [("x", 0.4), ("y", 0.7)], "yabx"),
        ([], [("x", 0.1), ("y", 0.9)], "yx"),
    ],
)
def test_place_of_own_passages(textbook, own, order):
    rows = [row(key, score, backfill=bool(rest)) for key, score, *rest in textbook]
    mine = [row(key, score, source_identity="own_material") for key, score in own]
    placed = own_materials.place_own_rows(rows, mine, threshold=0.5)
    assert "".join(item["document_key"] for item in placed) == order
