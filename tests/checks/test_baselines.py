"""A baseline of known problems may lose entries in a change, never gain them."""

import json

from scripts.checks import baselines
from scripts.checks._common import git

KNIP = "web/.knip-suppressions.production.json"


def knip_baseline(*files):
    return json.dumps(
        {"version": 1, "suppressions": {f: {"files": {f: {}}} for f in files}}, indent=2
    )


def write(repo, name, text):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def commit_base(repo, name, text):
    write(repo, name, text)
    git(repo, "add", name)
    git(repo, "commit", "-m", "Synthetic base baseline")
    git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")


def added(repo, name):
    return baselines.added_entries(repo, baselines.merge_base(repo, "origin/dev"), name)


def test_taking_out_entries_passes_even_when_a_comma_moves(repo):
    commit_base(repo, KNIP, knip_baseline("lib/a.ts", "lib/b.ts"))
    write(repo, KNIP, knip_baseline("lib/a.ts"))

    assert added(repo, KNIP) == []


def test_a_new_entry_fails_and_names_it(repo):
    commit_base(repo, KNIP, knip_baseline("lib/a.ts"))
    write(repo, KNIP, knip_baseline("lib/a.ts", "lib/new.ts"))

    assert added(repo, KNIP) == ["/suppressions/lib/new.ts/files/lib/new.ts = {}"]


def test_swapping_an_entry_for_another_fails(repo):
    commit_base(repo, KNIP, knip_baseline("lib/a.ts"))
    write(repo, KNIP, knip_baseline("lib/b.ts"))

    assert added(repo, KNIP) == ["/suppressions/lib/b.ts/files/lib/b.ts = {}"]


def test_a_baseline_the_target_branch_does_not_have_is_a_first_record(repo):
    write(repo, KNIP, knip_baseline("lib/a.ts"))

    assert added(repo, KNIP) == []


def test_lines_of_a_text_baseline_count_one_by_one(repo):
    commit_base(repo, "baseline.txt", "a.py\nb.py\n")
    write(repo, "baseline.txt", "a.py\na.py\n")

    assert added(repo, "baseline.txt") == ["a.py"]


def test_the_command_names_the_new_entry_and_how_to_fix_it(repo, monkeypatch, capsys):
    monkeypatch.setattr(baselines, "ROOT", repo)
    commit_base(repo, KNIP, knip_baseline("lib/a.ts"))
    write(repo, KNIP, knip_baseline("lib/a.ts", "lib/new.ts"))

    assert baselines.main(["--base-ref", "origin/dev"]) == 1
    message = capsys.readouterr().err
    assert "lib/new.ts" in message and "入口清单" in message

    write(repo, KNIP, knip_baseline())
    assert baselines.main(["--base-ref", "origin/dev"]) == 0
