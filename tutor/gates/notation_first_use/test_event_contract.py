# MIT-licensed project file (not derived from DeepTutor sources).
"""FROZEN acceptance gate, §2: the ``notation_introduced`` payload and emission rules.

Section and rule numbers (§2, L3) are those of README.md.
"""

from __future__ import annotations

import asyncio
import importlib
import logging

import pytest


def _nf():
    return importlib.import_module("tm.services.notation_first_use")


def _relay():
    from service.tm_service.learning import LearningEventRelay
    from service.tm_service.schemas import TurnRequest

    turn = TurnRequest.model_validate(
        {
            "schema_version": "tm.turn_request.v10",
            "handoff_allowed": False,
            "attachments": [],
            "earlier_turns": [],
            "style_card": {"description": "", "example": ""},
            "session_id": "s-notation",
            "turn_id": "t-notation",
            "user": {"id": "u-notation"},
            "messages": [{"role": "user", "content": "合成提问"}],
            "metadata": {
                "deeptutor": {
                    "learning_ingest": {"schema": "tm.learning_event.v4"},
                    "course_id": "c-notation",
                },
            },
        }
    )
    return LearningEventRelay(turn)


def _accept(data: dict) -> dict:
    relay = _relay()
    assert relay.add({"type": "learning_event", "data": data}) is True
    flushed = relay.flush()
    assert len(flushed) == 1
    return flushed[0].data


SYMBOL_ITEM = {
    "notation_kind": "symbol",
    "symbol": r"$A^{\mathrm H}$",
    "meaning": "共轭转置",
}
TERM_ITEM = {
    "notation_kind": "term",
    "term_zh": "特征值",
    "term_en": "eigenvalue",
    "meaning": "线性变换保持方向时的伸缩倍数",
}


# ---- payload shape and limits -----------------------------------------------------------------------------


def test_notation_payload_is_accepted_and_empty_fields_are_not_present():
    """A term event keeps only the keys the producer supplied."""
    wire = _accept(
        {
            "event_type": "notation_introduced",
            "payload": {
                "notation_kind": "term",
                "term_zh": "特征值",
                "term_en": "eigenvalue",
                "meaning": "合成含义",
                "norm_key": "term:eigenvalue",
            },
        }
    )
    assert wire["event_type"] == "notation_introduced"
    assert wire["payload"]["notation_kind"] == "term"
    assert wire["payload"]["norm_key"] == "term:eigenvalue"
    assert "symbol" not in wire["payload"]


def test_symbol_payload_accepts_a_latex_norm_key_with_braces_and_backslash():
    """§2 allows ``sym:A^{\\mathrmH}``, which the ``Code`` pattern would reject."""
    wire = _accept(
        {
            "event_type": "notation_introduced",
            "payload": {
                "notation_kind": "symbol",
                "symbol": r"A^{\mathrm H}",
                "norm_key": r"sym:A^{\mathrmH}",
            },
        }
    )
    assert wire["payload"]["norm_key"] == r"sym:A^{\mathrmH}"


@pytest.mark.parametrize(
    "field,length,accepted",
    [
        ("symbol", 200, True),
        ("symbol", 201, False),
        ("meaning", 200, True),
        ("meaning", 201, False),
    ],
)
def test_notated_text_limits_are_200_characters(field, length, accepted):
    """§2 table: symbol / meaning / term_zh / term_en are limited to 200 characters."""
    payload = {"notation_kind": "symbol", "symbol": "x", "norm_key": "sym:x", field: "合" * length}
    if field == "symbol":
        payload["symbol"] = "a" * length
        payload["norm_key"] = "sym:a"
    assert (
        _relay().add(
            {
                "type": "learning_event",
                "data": {"event_type": "notation_introduced", "payload": payload},
            }
        )
        is accepted
    )


@pytest.mark.parametrize("length,accepted", [(210, True), (211, False)])
def test_norm_key_limit_is_210_characters(length, accepted):
    """§2 table: norm_key is limited to 210 characters."""
    payload = {
        "notation_kind": "symbol",
        "symbol": "a" * min(length, 200),
        "norm_key": "sym:" + "a" * (length - 4),
    }
    assert (
        _relay().add(
            {
                "type": "learning_event",
                "data": {"event_type": "notation_introduced", "payload": payload},
            }
        )
        is accepted
    )


def test_notation_kind_is_required():
    payload = {"symbol": "x", "norm_key": "sym:x"}
    assert (
        _relay().add(
            {
                "type": "learning_event",
                "data": {"event_type": "notation_introduced", "payload": payload},
            }
        )
        is False
    )


def test_symbol_kind_requires_a_non_empty_symbol():
    payload = {"notation_kind": "symbol", "symbol": "", "norm_key": "sym:"}
    assert (
        _relay().add(
            {
                "type": "learning_event",
                "data": {"event_type": "notation_introduced", "payload": payload},
            }
        )
        is False
    )


def test_term_kind_requires_chinese_or_english_name():
    for payload in (
        {"notation_kind": "term", "norm_key": "term:"},
        {"notation_kind": "term", "term_zh": "", "term_en": "", "norm_key": "term:"},
    ):
        assert (
            _relay().add(
                {
                    "type": "learning_event",
                    "data": {"event_type": "notation_introduced", "payload": payload},
                }
            )
            is False
        )


def test_unknown_notation_kind_is_rejected():
    payload = {"notation_kind": "concept", "symbol": "x", "norm_key": "sym:x"}
    assert (
        _relay().add(
            {
                "type": "learning_event",
                "data": {"event_type": "notation_introduced", "payload": payload},
            }
        )
        is False
    )


def test_notation_fields_are_rejected_on_other_event_types():
    """§2: these fields must not appear on another event type."""
    data = {
        "event_type": "move_executed",
        "phase": "performance",
        "move": "think_aloud_demo",
        "payload": {"notation_kind": "symbol", "symbol": "x", "norm_key": "sym:x"},
    }
    assert _relay().add({"type": "learning_event", "data": data}) is False


# ---- emission rules ---------------------------------------------------------------------------------------


def test_select_emissions_only_returns_items_that_appear_in_the_body():
    body = r"矩阵 $A^{\mathrm H}$ 的特征值（eigenvalue）是本轮重点。"
    events = _nf().select_emissions([SYMBOL_ITEM, TERM_ITEM], body)
    assert [e["notation_kind"] for e in events] == ["symbol", "term"]
    assert [e["norm_key"] for e in events] == [r"sym:A^{\mathrmH}", "term:eigenvalue"]


def test_select_emissions_drops_items_absent_from_the_body():
    assert _nf().select_emissions([SYMBOL_ITEM, TERM_ITEM], "正文只提到矩阵 B。") == []


@pytest.mark.parametrize(
    "item,body",
    [
        ({"notation_kind": "symbol", "symbol": r"a\,b"}, r"$a\,b$"),
        ({"notation_kind": "symbol", "symbol": r"a\,b"}, "$ab$"),
        ({"notation_kind": "symbol", "symbol": " x[n] "}, "$x[n]$"),
        ({"notation_kind": "symbol", "symbol": r"\lg x"}, r"$\lg x$"),
        ({"notation_kind": "symbol", "symbol": "ｘ"}, "变量 x 是实数"),
        # L3: the WHOLE body is normalised (whitespace deleted), then substring-matched.
        ({"notation_kind": "symbol", "symbol": "ab"}, "前文 a b 后文"),
        # L3: stripping ``$`` removes every ``$`` in the body, not just a surrounding pair.
        ({"notation_kind": "symbol", "symbol": "x"}, "$$x$$"),
    ],
)
def test_symbol_appearance_uses_the_norm_key_normalisation(item, body):
    """§2 / L3: normalise the whole body and the symbol by §1 (NFKC, drop whitespace and spacing
    commands, remove every ``$``), then match as a substring."""
    events = _nf().select_emissions([item], body)
    assert len(events) == 1


@pytest.mark.parametrize(
    "item,body",
    [
        ({"notation_kind": "term", "term_zh": "卷积"}, "卷积是信号处理的核心运算。"),
        (
            {"notation_kind": "term", "term_en": "Convolution"},
            "The Convolution theorem is used here.",
        ),
        # L3: the term match against the original body is case-insensitive.
        (
            {"notation_kind": "term", "term_en": "Convolution"},
            "the convolution theorem is used here.",
        ),
    ],
)
def test_term_appearance_accepts_either_language(item, body):
    """§2 / L3: for a term, the original body contains term_zh or term_en, case-insensitively."""
    events = _nf().select_emissions([item], body)
    assert len(events) == 1


def test_select_emissions_caps_at_five_per_turn():
    items = [{"notation_kind": "symbol", "symbol": f"x{i}"} for i in range(7)]
    events = _nf().select_emissions(items, " ".join(f"x{i}" for i in range(7)))
    assert len(events) == 5


def test_select_emissions_keeps_one_event_per_norm_key():
    items = [
        {"notation_kind": "symbol", "symbol": "x"},
        {"notation_kind": "symbol", "symbol": "$x$"},
        {"notation_kind": "symbol", "symbol": " x "},
    ]
    events = _nf().select_emissions(items, "变量 x")
    assert len(events) == 1
    assert events[0]["norm_key"] == "sym:x"


def test_select_emissions_drops_invalid_items():
    items = [
        {},
        {"notation_kind": "symbol", "symbol": ""},
        {"notation_kind": "term"},
        {"notation_kind": "concept", "symbol": "x"},
        {"notation_kind": "symbol", "symbol": "$$"},
        {"notation_kind": "symbol", "symbol": "y", "meaning": "长" * 201},
    ]
    assert _nf().select_emissions(items, "正文含 x y $$") == []


def test_select_emissions_omits_empty_payload_fields():
    events = _nf().select_emissions(
        [{"notation_kind": "symbol", "symbol": "x", "meaning": "", "term_zh": "", "term_en": ""}],
        "变量 x",
    )
    assert len(events) == 1
    assert set(events[0]) == {"notation_kind", "symbol", "norm_key"}

    term = _nf().select_emissions(
        [{"notation_kind": "term", "term_zh": "卷积", "term_en": ""}], "卷积"
    )
    assert set(term[0]) == {"notation_kind", "term_zh", "norm_key"}


def test_select_emissions_with_no_planner_items_is_empty():
    assert _nf().select_emissions([], "任意正文") == []


# ---- pipe wiring ------------------------------------------------------------------------------------------


def _collect(pipe, contract, text):
    seen = []

    async def emitter(event):
        seen.append(event)

    asyncio.run(pipe._emit_notation_events(emitter, contract, text))
    return seen


def test_pipe_emits_notation_events_for_the_body(pipe):
    seen = _collect(
        pipe, {"new_notation": [SYMBOL_ITEM], "notation": []}, r"矩阵 $A^{\mathrm H}$ 是厄米矩阵。"
    )
    assert len(seen) == 1
    data = seen[0]["data"]
    assert seen[0]["type"] == "learning_event"
    assert data["event_type"] == "notation_introduced"
    wire = _accept(data)
    assert wire["payload"]["norm_key"] == r"sym:A^{\mathrmH}"


def test_pipe_emits_nothing_when_the_valve_is_off(pipe):
    pipe.valves.notation_first_use = False
    seen = _collect(
        pipe, {"new_notation": [SYMBOL_ITEM], "notation": []}, r"矩阵 $A^{\mathrm H}$ 是厄米矩阵。"
    )
    assert seen == []


def test_pipe_emission_exception_is_logged_and_skipped(pipe, caplog):
    class ExplodingList(list):
        def __iter__(self):
            raise RuntimeError("synthetic notation failure")

        def __len__(self):
            return 1

    seen = _collect(pipe, {"new_notation": ExplodingList(), "notation": []}, "任意正文")
    assert seen == []
    assert any(record.levelno >= logging.WARNING for record in caplog.records)
