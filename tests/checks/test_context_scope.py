"""Synthetic path ownership, event labels, and merge-base regression tests."""

import pytest

pytestmark = pytest.mark.no_account

from scripts.checks._common import (
    changed_files,
    default_base_ref,
    git,
    labels_from_event,
    merge_base,
)
from scripts.checks.context_scope import ROOT, check_scope, context_for_path, load_contexts


@pytest.fixture
def contexts():
    return load_contexts(ROOT / "contexts.yml")


@pytest.mark.parametrize(
    ("path", "owner"),
    [
        ("deeptutor/learning/grader.py", "学务"),
        ("deeptutor/learning/qbank/store.py", "证据"),
        ("deeptutor/learning/book_exercise.py", "证据"),
        ("deeptutor/learning/exercise_index.py", "证据"),
        ("deeptutor/learning/lesson_evidence.py", "证据"),
        ("deeptutor/adapters/tm_service/snapshot.py", "学务"),
        ("deeptutor/adapters/tm_service/retrieval_scope.py", "证据"),
        ("web/app/page.tsx", "用户界面"),
        ("deeptutor/services/session/sqlite_store.py", "账号与会话"),
        ("deeptutor/multi_user/paths.py", "账号与会话"),
        ("tutor/plugin/teaching_pipe.py", "讲解"),
        ("tutor/plugin/runtime/prompts/dialogue/writer/core.md", "讲解"),
        ("tutor/plugin/tm/services/practice.py", "学务"),
        ("tutor/plugin/tm/infra/judge.py", "模型网关"),
        ("tutor/tests/unit/test_gateway_instructions_as.py", "模型网关"),
        ("deeptutor/api/routers/unified_ws.py", None),
        ("web/contracts/schema/openapi.json", None),
        ("web/contracts/generated/api.ts", None),
    ],
)
def test_ownership(contexts, path, owner):
    assert context_for_path(path, contexts) == owner


@pytest.mark.parametrize(
    ("paths", "labels", "failed"),
    [
        (
            ["deeptutor/learning/service.py", "deeptutor/capabilities/mastery/tools.py"],
            set(),
            False,
        ),
        (["deeptutor/learning/service.py", "deeptutor/services/rag/service.py"], set(), True),
        (["deeptutor/learning/service.py", "web/app/page.tsx"], {"跨上下文"}, False),
        (["contracts/one.v1.json", "contracts/vendor/two.v1.json"], set(), False),
        (["contracts/one.v1.json", "web/app/page.tsx"], set(), False),
        (["tutor/plugin/teaching_pipe.py", "web/app/page.tsx"], set(), True),
        (["scripts/new.py"], set(), False),
    ],
)
def test_scope(contexts, paths, labels, failed):
    warnings, failures = check_scope(paths, labels, contexts)
    assert bool(failures) == failed
    if failures:
        assert "docs/rules/working-together.md" in failures[0]
        assert all(path in failures[0] for path in paths)
        assert "先把接口商量好" in failures[0]
    if paths == ["scripts/new.py"]:
        assert "scripts/new.py" in warnings[0]


def test_ambiguous_map_fails():
    with pytest.raises(ValueError, match="重复归属"):
        context_for_path("x.py", {"one": {"paths": ["*.py"]}, "two": {"paths": ["*.py"]}})


def test_invalid_map_fails(tmp_path):
    path = tmp_path / "contexts.yml"
    path.write_text("contexts: []", encoding="utf-8")
    with pytest.raises(ValueError, match="contexts"):
        load_contexts(path)


def test_event_labels(tmp_path):
    event = tmp_path / "event.json"
    event.write_text('{"pull_request":{"labels":[{"name":"跨上下文"}]}}', encoding="utf-8")
    assert labels_from_event(str(event)) == {"跨上下文"}
    assert labels_from_event(None) == set()
    event.write_text("{}", encoding="utf-8")
    assert labels_from_event(str(event)) == set()


@pytest.mark.parametrize("payload", ["[]", '{"pull_request":{"labels":null}}'])
def test_malformed_event_fails_closed(tmp_path, payload):
    event = tmp_path / "event.json"
    event.write_text(payload, encoding="utf-8")
    with pytest.raises(ValueError):
        labels_from_event(str(event))


def test_merge_base_not_tip_and_local_changes(repo):
    base = merge_base(repo, "origin/dev")
    git(repo, "switch", "-c", "upstream")
    (repo / "upstream.py").write_text("upstream\n", encoding="utf-8")
    git(repo, "add", "upstream.py")
    git(repo, "commit", "-m", "Synthetic upstream")
    git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    git(repo, "switch", "feature")
    assert merge_base(repo, "origin/dev") == base
    (repo / "old.py").rename(repo / "new.py")
    changes = changed_files(repo, base)
    assert changes == {"old.py": "D", "new.py": "A"}
    git(repo, "add", "-A")
    assert changed_files(repo, base) == changes
    git(repo, "commit", "-m", "Synthetic feature")
    assert changed_files(repo, base) == changes


def test_the_base_is_the_pull_requests_target_or_the_default_branch(repo, monkeypatch):
    assert merge_base(repo, default_base_ref()) == merge_base(repo, "origin/dev")
    monkeypatch.setenv("GITHUB_BASE_REF", "main")
    assert default_base_ref() == "origin/main"


@pytest.mark.parametrize("before", ["", "0" * 40])
def test_push_without_previous_commit_has_no_incremental_base(repo, monkeypatch, before):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_EVENT_BEFORE", before)
    assert default_base_ref() is None


def test_push_uses_previous_commit_as_incremental_base(repo, monkeypatch):
    before = git(repo, "rev-parse", "HEAD").strip()
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_EVENT_BEFORE", before)
    assert default_base_ref() == before
    assert merge_base(repo, default_base_ref()) == before


def test_local_without_github_environment_keeps_default_base_behavior(repo, monkeypatch):
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    monkeypatch.delenv("GITHUB_EVENT_BEFORE", raising=False)
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    assert default_base_ref() == "origin/HEAD"


def test_missing_base_fails_closed(repo):
    with pytest.raises(ValueError, match="git fetch"):
        merge_base(repo, "origin/missing")
