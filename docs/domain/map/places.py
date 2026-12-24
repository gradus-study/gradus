"""Where the code and the documents are, as listed under `places` in contexts.yml.

A place is named by its role, such as `tutor`. It says where its files are read
today and how its path is written for readers, so moving code to another
repository changes one entry. Standard library only.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
import subprocess

REF = "origin/main"


class Places:
    """Reads files by place; `.` means the working tree this file belongs to."""

    def __init__(
        self, places: dict, workspace: Path, root: Path, allow_missing: bool = False
    ) -> None:
        self._places = places
        self._workspace = workspace
        self._root = root
        self._allow_missing = allow_missing

    def __contains__(self, name: str) -> bool:
        return name in self._places

    def names(self) -> list[str]:
        return list(self._places)

    def shown(self, name: str, path: str = "") -> str:
        """Return the path as readers see it."""
        return "/".join(part for part in (self._places[name]["shown"], path) if part)

    def _roots(self, name: str) -> list[tuple[str, str]]:
        """Return (repository, directory inside it) for every spot the place is read from."""
        spots = (spot.partition("/") for spot in self._places[name]["read"])
        return [(repo, inside) for repo, _, inside in spots]

    def missing(self, name: str) -> bool:
        """Tell whether the place lives in a repository that is allowed to be absent, and is."""
        repos = {repo for repo, _ in self._roots(name)} - {"."}
        return self._allow_missing and any(
            not (self._workspace / "repos" / repo).is_dir() for repo in repos
        )

    def missing_repos(self) -> list[str]:
        """Return the absent repositories that nothing was checked against."""
        return sorted(self.shown(name) for name in self._places if self.missing(name))

    def _git(self, repo: str, *command: str) -> subprocess.CompletedProcess[str]:
        cwd = self._root if repo == "." else self._workspace / "repos" / repo
        return subprocess.run(["git", "-C", str(cwd), *command], capture_output=True, text=True)

    @cache  # noqa: B019 - one instance lives as long as the build
    def _listing(self, repo: str) -> frozenset[str]:
        if repo == ".":
            command = ("ls-files", "-co", "--exclude-standard")
        else:
            command = ("ls-tree", "-r", "--name-only", REF)
        listed = self._git(repo, "-c", "core.quotepath=off", *command)
        if listed.returncode:
            raise FileNotFoundError(f"读不到仓库 {repo} 的 {REF}：{listed.stderr.strip()}")
        files = listed.stdout.splitlines()
        if repo == ".":
            # Git still lists files that were deleted but not committed.
            files = [f for f in files if (self._root / f).exists()]
        return frozenset(files)

    def files(self, name: str) -> set[str]:
        """Return every file of the place, relative to it."""
        found = set()
        if self.missing(name):
            return found
        for repo, inside in self._roots(name):
            prefix = f"{inside}/" if inside else ""
            found |= {f[len(prefix) :] for f in self._listing(repo) if f.startswith(prefix)}
        return found

    def real(self, name: str, path: str) -> tuple[str, str] | None:
        """Return (repository, path inside it) of a file or directory, or None."""
        for repo, inside in self._roots(name):
            full = "/".join(part for part in (inside, path.strip("/")) if part)
            files = self._listing(repo)
            if full in files or any(f.startswith(f"{full}/") for f in files):
                return repo, full
        return None

    def text(self, name: str, path: str) -> str:
        """Return a file of the place.

        Raises:
            FileNotFoundError: the place has no such file.
        """
        found = self.real(name, path)
        if not found:
            raise FileNotFoundError(f"{self.shown(name, path)}")
        repo, full = found
        if repo == ".":
            return (self._root / full).read_text(encoding="utf-8")
        shown = self._git(repo, "show", f"{REF}:{full}")
        shown.check_returncode()
        return shown.stdout

    def words_in_use(self, words: set[str]) -> set[str]:
        """Return the words that occur in the code of any place."""
        found = set()
        wanted = [part for word in sorted(words) for part in ("-e", word)]
        read = [name for name in self._places if not self.missing(name)]
        for repo in {repo for name in read for repo, _ in self._roots(name)}:
            # docs/ quotes the words, so it proves nothing.
            where = ("--", ".", ":!docs") if repo == "." else (REF,)
            hits = self._git(repo, "grep", "-ohwF", *wanted, *where)
            found |= set(hits.stdout.split("\n"))
        return found & words
