"""Git fixtures are local to these tests and never use application state."""

import pytest

from scripts.checks._common import git


@pytest.fixture(autouse=True)
def _no_github_event(monkeypatch):
    """Checks pick their base from the GitHub event; CI's own push or pull request is not the test's.

    A test that needs an event sets it itself.
    """
    for name in (
        "GITHUB_EVENT_NAME",
        "GITHUB_EVENT_BEFORE",
        "GITHUB_EVENT_PATH",
        "GITHUB_BASE_REF",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """Create a synthetic repository without altering the working repository."""
    git(tmp_path, "init", "-b", "feature")
    git(tmp_path, "config", "user.name", "Synthetic CI")
    git(tmp_path, "config", "user.email", "ci@example.invalid")
    (tmp_path / "old.py").write_text("old\n", encoding="utf-8")
    git(tmp_path, "add", "old.py")
    git(tmp_path, "commit", "-m", "Synthetic base")
    git(tmp_path, "update-ref", "refs/remotes/origin/dev", "HEAD")
    git(tmp_path, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/dev")
    return tmp_path
