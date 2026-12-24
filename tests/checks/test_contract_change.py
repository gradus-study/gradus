"""Provider gate tests use only synthetic paths, descriptions, and Git histories."""

import json

import pytest

from scripts.checks._common import body_from_event, git, labels_from_event
from scripts.checks.contract_change import check_contracts, main, without_moved_files

SCHEMA = "contracts/dt.example.v1.json"
NOTE = f"- `{SCHEMA}`: 新增可选字段，旧消费者无需修改，因此保持版本。\n"


@pytest.mark.parametrize(
    ("changes", "labels", "description", "failed"),
    [
        ({SCHEMA: "M"}, set(), NOTE, True),
        ({SCHEMA: "M"}, {"待用户审阅"}, "", True),
        ({SCHEMA: "M"}, {"待用户审阅"}, NOTE, False),
        ({SCHEMA: "M"}, {"跨上下文"}, NOTE, True),
        ({"contracts/dt.example.v2.json": "A"}, {"待用户审阅"}, "", False),
        ({"contracts/dt.example.v2.json": "A"}, set(), "", True),
        ({SCHEMA: "D", "contracts/dt.example.v2.json": "A"}, {"待用户审阅"}, "", False),
        ({SCHEMA: "M", "contracts/dt.other.v2.json": "A"}, {"待用户审阅"}, "", True),
        ({SCHEMA: "M", "contracts/dt.example.v2.json": "A"}, {"待用户审阅"}, "", True),
        ({"contracts/vendor/provider/schema.v1.json": "M"}, set(), "", False),
        ({"contracts/vendor/provider/SHA256SUMS": "M"}, set(), "", False),
        ({"contracts/CONTRACTS.md": "M"}, {"待用户审阅"}, "", True),
        ({"contracts/CONTRACTS.md": "M"}, {"待用户审阅"}, NOTE, True),
        ({SCHEMA: "M"}, {"待用户审阅"}, f"## 做了什么\n\n加了一个字段。\n\n{NOTE}", False),
        ({"scripts/checks/new.py": "A"}, set(), "", False),
        ({SCHEMA: "M"}, {"待用户审阅"}, f"- `{SCHEMA}`:", True),
        ({SCHEMA: "M"}, {"待用户审阅"}, f"- `{SCHEMA}`:\n- unrelated: other reason", True),
        ({SCHEMA: "D"}, {"待用户审阅"}, "", True),
    ],
)
def test_contract_gate(changes, labels, description, failed):
    failures = check_contracts(changes, labels, description)
    assert bool(failures) == failed
    if failed:
        assert any(path in message for path in changes for message in failures)
        assert all("请" in message for message in failures)


def write_event(tmp_path, pull_request):
    path = tmp_path / "event.json"
    path.write_text(json.dumps({"pull_request": pull_request}), encoding="utf-8")
    return str(path)


def test_the_reason_is_read_from_the_pull_request(tmp_path):
    label = {"name": "待用户审阅"}
    event = write_event(tmp_path, {"labels": [label], "body": f"说明\r\n\r\n{NOTE}\r\n"})
    assert not check_contracts({SCHEMA: "M"}, labels_from_event(event), body_from_event(event))
    empty = write_event(tmp_path, {"labels": [label], "body": None})
    assert body_from_event(empty) == ""
    assert body_from_event(None) == ""
    with pytest.raises(ValueError, match="body"):
        body_from_event(write_event(tmp_path, {"body": ["x"]}))


@pytest.mark.parametrize("in_pull_request", [True, False])
def test_a_failure_says_how_to_supply_the_reason(
    repo, tmp_path, monkeypatch, capsys, in_pull_request
):
    path = repo / SCHEMA
    path.parent.mkdir()
    path.write_text("{}", encoding="utf-8")
    git(repo, "add", SCHEMA)
    git(repo, "commit", "-m", "Synthetic contract")
    git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    path.write_text('{"type": "object"}', encoding="utf-8")
    arguments = ["contract_change.py", "--repo", str(repo), "--base-ref", "origin/dev"]
    if in_pull_request:
        arguments += ["--event", write_event(tmp_path, {"labels": [], "body": ""})]
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)
    monkeypatch.setattr("sys.argv", arguments)
    assert main() == 1
    output = capsys.readouterr().out
    assert SCHEMA in output
    assert ("去掉再加上标签" if in_pull_request else "本地没有 PR") in output


def test_file_that_moves_in_unchanged_is_not_a_change(repo):
    old = repo / "service" / SCHEMA
    old.parent.mkdir(parents=True)
    old.write_text("{}", encoding="utf-8")
    git(repo, "add", f"service/{SCHEMA}")
    git(repo, "commit", "-m", "Synthetic contract directory")
    base = git(repo, "rev-parse", "HEAD").strip()
    changes = {f"service/{SCHEMA}": "D", SCHEMA: "A", "contracts/dt.other.v1.json": "A"}
    new = repo / SCHEMA
    new.parent.mkdir()
    old.rename(new)
    kept = without_moved_files(repo, base, changes)
    assert SCHEMA not in kept and "contracts/dt.other.v1.json" in kept
    new.write_text('{"type": "object"}', encoding="utf-8")
    assert without_moved_files(repo, base, changes) == changes
