"""Dialogue experiment arm assignment and dialogue prompts."""

from __future__ import annotations

import collections
import json
import logging
import re
from types import SimpleNamespace

import pytest

import teaching_pipe
from tm.infra.prompt_registry import PromptRegistry
from tm.services.dialogue_arms import (
    EffectiveArm,
    parse_experiment,
    resolve_arm,
)
from tm.services.source_identity import MODEL_LABELS

ARMS = {
    "a_base": {"planner_model": "p1", "jev": True,
               "writer_model": "w1"},
    "b_other_model": {"planner_model": "p2", "jev": False,
             "writer_model": "w2"},
    "c_defaults": {},
}
ACCOUNTS = [f"user-{i:03d}" for i in range(31)]


def _valves(experiment=None):
    return teaching_pipe.Pipe.Valves(dialogue_experiment=experiment or {})


def _experiment(salt="s1", accounts=ACCOUNTS, arms=ARMS):
    return {"salt": salt, "accounts": list(accounts), "arms": arms}


def _assignment(valves, accounts=ACCOUNTS):
    return {account: resolve_arm(valves, account).arm for account in accounts}


def test_no_experiment_gives_every_account_the_defaults():
    valves = teaching_pipe.Pipe.Valves()
    assert valves.dialogue_experiment == {}
    assert resolve_arm(valves, "anyone") == EffectiveArm(arm="")


def test_arms_are_balanced_and_every_listed_account_gets_one():
    assignment = _assignment(_valves(_experiment()))
    assert set(assignment.values()) == set(ARMS)
    counts = collections.Counter(assignment.values())
    assert max(counts.values()) - min(counts.values()) <= 1


def test_assignment_is_deterministic_and_independent_of_list_and_arm_order():
    first = _assignment(_valves(_experiment()))
    again = _assignment(_valves(_experiment()))
    reordered_arms = dict(reversed(list(ARMS.items())))
    shuffled = _assignment(_valves(_experiment(accounts=reversed(ACCOUNTS), arms=reordered_arms)))
    assert first == again == shuffled


def test_assignment_follows_the_salted_hash_order_round_robin():
    import hashlib

    ordered = sorted(ACCOUNTS, key=lambda a: hashlib.sha256(("s1" + a).encode()).hexdigest())
    names = sorted(ARMS)
    expected = {account: names[i % len(names)] for i, account in enumerate(ordered)}
    assert _assignment(_valves(_experiment())) == expected


def test_changing_the_salt_reshuffles_the_arms():
    first = _assignment(_valves(_experiment(salt="s1")))
    second = _assignment(_valves(_experiment(salt="s2")))
    assert first != second
    counts = collections.Counter(second.values())
    assert max(counts.values()) - min(counts.values()) <= 1


def test_listed_account_gets_its_arm_settings():
    valves = _valves(_experiment())
    for account in ACCOUNTS:
        arm = resolve_arm(valves, account)
        config = ARMS[arm.arm]
        assert arm.planner_model == config.get("planner_model", "")
        assert arm.jev is config.get("jev", True)
        assert arm.writer_model == config.get("writer_model", "")
        assert arm.retrieval == config.get("retrieval", "normal")
        assert arm.unrelated_query == config.get("unrelated_query", "")
        assert arm.fixture_set == config.get("fixture_set", "")


def test_unlisted_accounts_get_the_defaults():
    assert resolve_arm(_valves(_experiment()), "not-listed") == EffectiveArm(arm="")


def test_empty_user_id_is_never_an_experiment_account():
    assert resolve_arm(_valves(_experiment()), "").arm == ""


def test_experiment_given_as_json_string_is_accepted():
    valves = _valves(json.dumps(_experiment()))
    assert _assignment(valves) == _assignment(_valves(_experiment()))


@pytest.mark.parametrize("experiment", [
    {"salt": "", "accounts": ["u1"], "arms": ARMS},
    {"salt": "s", "accounts": [], "arms": ARMS},
    {"salt": "s", "accounts": ["u1"], "arms": {}},
    {"salt": "s", "accounts": ["u1", "u1"], "arms": ARMS},
    {"salt": "s", "accounts": ["u1", " "], "arms": ARMS},
    {"salt": "s", "accounts": ["u1"], "arms": {"": {}}},
    {"salt": "s", "accounts": ["u1"], "arms": {"x": {"planner_prompt": "n9"}}},
    {"salt": "s", "accounts": ["u1"], "arms": {"x": {"writer": "typo"}}},
    {"salt": "s", "accounts": ["u1"], "arms": {"x": {"retrieval": "none"}}},
    {"salt": "s", "accounts": ["u1"], "arms": {"x": {"retrieval": "unrelated"}}},
    {"salt": "s", "accounts": ["u1"],
     "arms": {"x": {"retrieval": "unrelated", "unrelated_query": "  "}}},
    {"salt": "s", "accounts": ["u1"],
     "arms": {"x": {"retrieval": "fixture"}}},
    {"salt": "s", "accounts": ["u1"],
     "arms": {"x": {"retrieval": "fixture", "fixture_set": "../escape"}}},
    {"salt": "s", "accounts": ["u1"],
     "arms": {"x": {"retrieval": "fixture", "fixture_set": "A"}}},
    {"salt": "s", "accounts": ["u1"], "arms": ARMS, "extra": 1},
    {"accounts": ["u1"], "arms": ARMS},
    ["u1"],
    "{not json",
    "[1, 2]",
    42,
])
def test_invalid_experiment_is_logged_and_treated_as_off(experiment, caplog):
    valves = _valves(experiment)
    with caplog.at_level(logging.WARNING, logger="tm.services.dialogue_arms"):
        arm = resolve_arm(valves, "u1")
    assert arm == EffectiveArm(arm="")
    messages = [r.getMessage() for r in caplog.records if r.name == "tm.services.dialogue_arms"]
    assert len(messages) == 1 and messages[0].startswith("dialogue_experiment_invalid")
    # Only field paths and error types: never the account ids the config carries.
    assert "u1" not in messages[0]


@pytest.mark.parametrize("off", [None, "", {}])
def test_empty_experiment_is_off_without_a_log(off, caplog):
    with caplog.at_level(logging.WARNING, logger="tm.services.dialogue_arms"):
        assert parse_experiment(off) is None
        assert resolve_arm(SimpleNamespace(dialogue_experiment=off), "u1") == \
            EffectiveArm(arm="")
    assert not caplog.records


def test_core_is_a_registered_asset():
    assert PromptRegistry().version("dialogue/planner/core") >= 1


DIALOGUE_ASSETS = ("dialogue/planner/core", "dialogue/writer/core")
#: Experiment ids, decision and ticket ids, years (literature citations), file names and
#: note labels belong in stripped maintainer comments, never in what the model reads.
_MAINTAINER_RE = re.compile(
    r"\bE\d+|D-\d|GR-\d|\b(?:19|20)\d\d\b|\.md\b|\.py\b|\b[PNU]\d+\b|src:|note:|et al")


@pytest.mark.parametrize("name", DIALOGUE_ASSETS)
def test_dialogue_prompts_carry_no_maintainer_references(name):
    text = PromptRegistry().get(name)
    assert text.strip()
    assert "<!--" not in text
    hits = [line for line in text.splitlines() if _MAINTAINER_RE.search(line)]
    assert not hits, hits[:3]


def test_all_dialogue_prompt_assets_are_english():
    from prompt_layout import PromptLayout
    registry = PromptRegistry()
    for name in PromptLayout.names(registry.prompts_dir, "dialogue/"):
        text = registry.get(name)
        if name == "dialogue/writer/core" or name.startswith("dialogue/writer/voice/"):
            # The writer core and voice cards quote Chinese surface forms on purpose: the avoid list names
            # phrases users flagged verbatim, and the labelled examples show zh output.
            # Its instructions stay English: no CJK outside quotes, avoid items and examples.
            text = re.sub(r"<examples>.*?</examples>", "", text, flags=re.S)
            text = "\n".join(line for line in text.splitlines()
                              if not re.match(r"\s*(?:-|\d+\.)\s", line))
            text = re.sub(r"\([^()]*\)", "", text)  # glosses such as "we" (我们)
        elif name == "dialogue/planner/core":
            # These are literal material labels, not prompt instructions.
            for label in (*MODEL_LABELS.values(), "答案", "题目"):
                text = text.replace("`" + label + "`", "")
            # Example student messages of the handoff boundary; the narration stays English.
            text = re.sub(r'^- "[^"\n]*" → ', "", text, flags=re.M)
            # What the student says and sends in the attachment examples, quoted as in the wiki.
            text = re.sub(r"^ *>.*$", "", text, flags=re.M)
            # The basis of an item about the student quotes these words as they were written.
            text = re.sub(r'^ *basis: (?:"[^"\n]*" ?)+$', "", text, flags=re.M)
        elif name == "dialogue/planner/runtime/json_mode":
            # The example of notes shows that the student's words stay in their language.
            text = re.sub(r"the student's \"[^\"\n]*\"", "", text)
        elif name.startswith("dialogue/planner/wiki/"):
            # Wiki cases quote what a Chinese-speaking student or tutor says (T5 dialogues are in
            # the student's language); the narration stays English.
            text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">"))
            text = re.sub(r'"[^"\n]*"|“[^”\n]*”', "", text)
        assert not re.search(r"[\u3400-\u9fff]", text), name


def test_the_clinical_statement_is_asked_for_in_one_place():
    """The planner cannot see what the finished reply contains; a second rule there would double it."""
    from prompt_layout import PromptLayout
    registry = PromptRegistry()
    holders = [name for name in PromptLayout.names(registry.prompts_dir, "dialogue/")
               if "不构成对任何个人的医疗建议" in registry.get(name)
               or "medical advice" in registry.get(name)]
    assert holders == ["dialogue/writer/core"]


@pytest.mark.parametrize("retired_key", ["claim_check", "mode"])
def test_retired_arm_key_invalidates_experiment_and_is_logged(retired_key, caplog):
    experiment = _experiment(
        accounts=["u1"],
        arms={"a": {"writer_model": "w", retired_key: True}},
    )
    with caplog.at_level(logging.WARNING, logger="tm.services.dialogue_arms"):
        assert parse_experiment(experiment) is None
        assert resolve_arm(_valves(experiment), "u1") == EffectiveArm(arm="")
    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 2
    assert all(message.startswith("dialogue_experiment_invalid") for message in messages)
    assert all("arms.a." + retired_key in message for message in messages)


def test_removed_planner_prompt_is_rejected():
    assert parse_experiment(_experiment(arms={"a": {"planner_prompt": "n8"}})) is None


def test_retrieval_is_normal_unless_an_arm_changes_it():
    valves = _valves(_experiment())
    assert {resolve_arm(valves, account).retrieval for account in ACCOUNTS} == {"normal"}
    assert resolve_arm(valves, "not-listed").retrieval == "normal"
    assert EffectiveArm(arm="").retrieval == "normal"


@pytest.mark.parametrize("config,expected", [
    ({"retrieval": "off"}, ("off", "")),
    ({"retrieval": "unrelated", "unrelated_query": "傅里叶变换的定义"},
     ("unrelated", "傅里叶变换的定义")),
    ({"retrieval": "normal", "unrelated_query": "ignored"}, ("normal", "ignored")),
])
def test_retrieval_mode_reaches_the_effective_arm(config, expected):
    arms = {"only": {**config}}
    arm = resolve_arm(_valves(_experiment(accounts=["u1"], arms=arms)), "u1")
    assert arm.arm == "only" and (arm.retrieval, arm.unrelated_query) == expected


def test_fixture_mode_requires_and_keeps_a_simple_fixture_set_name():
    arms = {"only": {"retrieval": "fixture", "fixture_set": "good_set-1"}}
    arm = resolve_arm(_valves(_experiment(accounts=["u1"], arms=arms)), "u1")
    assert (arm.retrieval, arm.fixture_set) == ("fixture", "good_set-1")
