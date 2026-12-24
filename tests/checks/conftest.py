"""Git fixtures are local to these tests and never use application state."""

import pytest

from scripts.checks._common import git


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
    # CI sets this for the pull request under test, which is not this repository.
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    return tmp_path
