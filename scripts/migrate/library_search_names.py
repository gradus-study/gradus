# MIT-licensed project file (not derived from DeepTutor sources).
"""Rename the library search's on-disk names in existing libraries, or back.

Earlier releases wrote ``cheap_first`` (and, for a library made with the old
stand-alone engine, ``tm_fts``) as a library's ``rag_provider`` in
``kb_config.json`` and ``metadata.json`` and as ``provider`` in the records of
``update_history`` in ``metadata.json`` and in ``.indexing-run.json``;
``tm_fts`` as ``provider`` and ``signature`` in every index version's
``meta.json`` and in the copy of those versions a library's entry in
``kb_config.json`` keeps as ``index_versions``; and named the index file
``tm_fts.sqlite3``. A library with no ``rag_provider`` used the default engine,
which was ``cheap_first``.

The ``defaults`` of each ``kb_config.json`` get the same renaming: its
``rag_provider`` and the keys of its ``provider_modes``. A default engine the
current code does not know at all (``llamaindex`` in data from much older
releases) becomes ``library_search``, and a ``provider_modes`` entry for such an
engine is removed. Both are listed on their own lines and ``--reverse`` does not
restore them: the code that wrote them is gone. The current code only knows ``library_search`` and
``fulltext_index.sqlite3``: without this migration it finds no index and marks
every library for a rebuild. ``--reverse`` writes the old names back, so the
previous release can run again after a rollback.

Only names change; no index content is rewritten, so the dense index stays valid.

A run goes in three passes, so that a library in a state the migration will not
guess about stops it before anything is changed:

1. Check every library root, library and index version: every directory must
   be searchable, each JSON file must read as an object, no ``kb_config.json``
   may be a symbolic link, no index may be under both names or have a
   ``-wal``, ``-shm`` or ``-journal`` left under the name it is given, and no
   index may still be open (stop the app first). A library with a symbolic
   link among its folders or the files the run would change is left as it is,
   with a warning.
2. Write back the ``-wal`` an app that stopped left beside an index file.
3. Rename. A rewritten JSON file keeps its permission bits and, where the
   user running the migration may keep it, its owner. Every change is
   printed as soon as it is made; each one is skipped
   when it is already done, so a run that failed half way can be repeated, or
   undone with ``--reverse``.

``--dry-run`` makes the same checks and lists the changes without making them.

Command line (Linux; the open-index check reads file locks)::

    python -m scripts.migrate.library_search_names DATA_DIR [DATA_DIR ...] [--dry-run] [--reverse]

Every ``kb_config.json`` under the given directories is migrated.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass, field
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import stat
import struct
import sys
import tempfile
from typing import Any

from deeptutor.knowledge.kb_types import external_root_of, is_connected_kb
from deeptutor.services.rag.factory import KNOWN_PROVIDERS

CONFIG_FILENAME = "kb_config.json"
METADATA_FILENAME = "metadata.json"
INDEXING_RUN_FILENAME = ".indexing-run.json"
META_FILENAME = "meta.json"
VERSION_PREFIX = "version-"

NEW_PROVIDER = "library_search"
NEW_INDEX_FILENAME = "fulltext_index.sqlite3"
# These names remain recognized here solely so the one-time migration can
# leave already-normalized historical records byte-for-byte stable. They are
# not runtime providers and must not be added back to the provider factory.
MIGRATION_KNOWN_PROVIDERS = KNOWN_PROVIDERS | frozenset(
    {"lightrag-server", "weknora", "kiwix", "ima", "marginnote4", "obsidian"}
)
# Names written by earlier releases. ``--reverse`` writes the first of each.
OLD_PROVIDERS = ("cheap_first", "tm_fts")
OLD_VERSION_PROVIDER = "tm_fts"
OLD_INDEX_FILENAME = "tm_fts.sqlite3"

# Linux's value; some Python builds do not export it.
F_OFD_GETLK = getattr(fcntl, "F_OFD_GETLK", 36)

SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
# Directories that never hold a library root; skipping them keeps the walk fast.
SKIPPED_DIRS = frozenset({"parse_cache", "raw", ".opening", "__pycache__"})


class MigrationError(RuntimeError):
    """A library is in a state the migration will not guess about."""


class SkipLibrary(Exception):
    """A library the run leaves as it is; the message says why."""


@dataclass(frozen=True)
class Direction:
    """The names one run reads and writes."""

    reverse: bool

    def provider(self, value: Any) -> str | None:
        """Return the library provider to write instead of ``value``, if any."""
        if self.reverse:
            return OLD_PROVIDERS[0] if value == NEW_PROVIDER else None
        return NEW_PROVIDER if value in OLD_PROVIDERS else None

    def version_provider(self, value: Any) -> str | None:
        """Return the index version provider to write instead of ``value``, if any."""
        if self.reverse:
            return OLD_VERSION_PROVIDER if value == NEW_PROVIDER else None
        return NEW_PROVIDER if value in OLD_PROVIDERS else None

    @property
    def index_names(self) -> tuple[str, str]:
        """``(current file name, target file name)`` of the index file."""
        if self.reverse:
            return NEW_INDEX_FILENAME, OLD_INDEX_FILENAME
        return OLD_INDEX_FILENAME, NEW_INDEX_FILENAME


@dataclass
class Step:
    """One change: what it says before (``plan``) and after (``done``) it is made."""

    plan: str
    done: str
    run: Callable[[], None]


@dataclass
class Plan:
    """Every change of a run, in the order it makes them."""

    write_backs: list[Step] = field(default_factory=list)
    renames: list[Step] = field(default_factory=list)


def _walk_failed(error: OSError) -> None:
    raise MigrationError(f"cannot search {error.filename}: {error.strerror}") from error


def find_library_roots(directories: list[Path]) -> list[Path]:
    """Every directory holding a ``kb_config.json`` under ``directories``."""
    roots: set[Path] = set()
    for directory in directories:
        if not directory.is_dir():
            raise MigrationError(f"{directory} is not a directory")
        for current, children, files in os.walk(directory, onerror=_walk_failed):
            if CONFIG_FILENAME in files:
                roots.add(Path(current).resolve())
            children[:] = [
                name
                for name in children
                if name not in SKIPPED_DIRS and not name.startswith(VERSION_PREFIX)
            ]
    return sorted(roots)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MigrationError(f"cannot read {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise MigrationError(f"{path} is not a JSON object")
    return payload


def _refuse_link(path: Path) -> None:
    if path.is_symlink():
        raise SkipLibrary(f"{path} is a symbolic link")


def _sidecars(database: Path) -> list[Path]:
    return [path for suffix in SIDECAR_SUFFIXES if (path := Path(f"{database}{suffix}")).exists()]


def _locked(path: Path) -> bool:
    """True when any program holds a lock on ``path``, as SQLite does on an open index."""
    # Asks as an open file description, so locks of this very process count too.
    request = struct.pack("hhqqi", fcntl.F_WRLCK, os.SEEK_SET, 0, 0, 0).ljust(32, b"\0")
    handle = os.open(path, os.O_RDONLY)
    try:
        answer = fcntl.fcntl(handle, F_OFD_GETLK, request)
    finally:
        os.close(handle)
    return struct.unpack_from("h", answer)[0] != fcntl.F_UNLCK


def _write_back_wal(database: Path) -> None:
    """Fold the ``-wal`` into the database; raise if a sidecar is left over."""
    if _sidecars(database):
        # The last connection to close writes the -wal back and removes both sidecars;
        # one the app still holds keeps them, which the check below reports.
        connection = sqlite3.connect(database)
        try:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        except sqlite3.Error as exc:
            raise MigrationError(f"cannot write back the -wal of {database}: {exc}") from exc
        finally:
            connection.close()
    left = _sidecars(database)
    if left:
        names = ", ".join(path.name for path in left)
        raise MigrationError(f"{database} still has {names}; stop the app first")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    """Replace ``path`` whole with a file that already has its permission bits and owner.

    The new file gets them before it takes the old one's place, so a failure leaves the old
    file as it was and the next run tries again.
    """
    before = path.stat()
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    temporary = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fchmod(stream.fileno(), stat.S_IMODE(before.st_mode))
            try:
                os.fchown(stream.fileno(), before.st_uid, before.st_gid)
            except PermissionError:
                pass  # Only root may give a file away; the app's own user keeps its files.
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _json_step(path: Path, payload: dict[str, Any], what: str) -> Step:
    return Step(
        plan=f"would set {what} in {path}",
        done=f"set {what} in {path}",
        run=lambda: _write_json(path, payload),
    )


def _sync_directory(directory: Path) -> None:
    handle = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def _rename_step(current: Path, target: Path) -> Step:
    def run() -> None:
        _write_back_wal(current)
        current.rename(target)
        _sync_directory(target.parent)

    return Step(
        plan=f"would rename {current} -> {target.name}",
        done=f"renamed {current} -> {target.name}",
        run=run,
    )


def _plan_version(version: Path, direction: Direction, plan: Plan) -> None:
    current_name, target_name = direction.index_names
    current, target = version / current_name, version / target_name
    for path in (current, target, *(Path(f"{current}{suffix}") for suffix in SIDECAR_SUFFIXES)):
        _refuse_link(path)
    if current.exists():
        if target.exists():
            raise MigrationError(f"{version} has both {current_name} and {target_name}")
        # SQLite would read a -wal left under the new name into the renamed index.
        for suffix in SIDECAR_SUFFIXES:
            if os.path.lexists(f"{target}{suffix}"):
                raise MigrationError(
                    f"{version} has a leftover {target_name}{suffix}; remove it first"
                )
        if any(_locked(path) for path in (current, *_sidecars(current))):
            raise MigrationError(f"{current} is open; stop the app first")
        if _sidecars(current):
            plan.write_backs.append(
                Step(
                    plan=f"would write back the -wal of {current}",
                    done=f"wrote back the -wal of {current}",
                    run=lambda: _write_back_wal(current),
                )
            )
        plan.renames.append(_rename_step(current, target))

    meta_path = version / META_FILENAME
    _refuse_link(meta_path)
    if not meta_path.is_file():
        return
    meta = _read_json(meta_path)
    updated = dict(meta)
    for key in ("provider", "signature"):
        replacement = direction.version_provider(meta.get(key))
        if replacement is not None:
            updated[key] = replacement
    if updated != meta:
        plan.renames.append(_json_step(meta_path, updated, "provider"))


def _plan_library(folder: Path, direction: Direction, plan: Plan) -> None:
    _refuse_link(folder)
    if not folder.is_dir():
        return
    for version in sorted(folder.glob(f"{VERSION_PREFIX}*")):
        _refuse_link(version)
        if version.is_dir():
            _plan_version(version, direction, plan)
    metadata_path = folder / METADATA_FILENAME
    _refuse_link(metadata_path)
    if metadata_path.is_file():
        metadata = _read_json(metadata_path)
        updated = dict(metadata)
        replacement = direction.provider(_provider_text(metadata.get("rag_provider")))
        if replacement is not None:
            updated["rag_provider"] = replacement
        history = _renamed_records(
            metadata.get("update_history"), ("provider",), direction.provider
        )
        if history is not None:
            updated["update_history"] = history
        if updated != metadata:
            what = [
                key
                for key in ("rag_provider", "update_history")
                if updated.get(key) != metadata.get(key)
            ]
            plan.renames.append(_json_step(metadata_path, updated, " and ".join(what)))
    run_path = folder / INDEXING_RUN_FILENAME
    _refuse_link(run_path)
    if run_path.is_file():
        run = _read_json(run_path)
        replacement = direction.provider(run.get("provider"))
        if replacement is not None:
            plan.renames.append(_json_step(run_path, {**run, "provider": replacement}, "provider"))


def _renamed_records(
    records: Any, keys: tuple[str, ...], rename: Callable[[Any], str | None]
) -> list[Any] | None:
    """``records`` with the engine names under ``keys`` renamed, or None when none is.

    Only a value that is exactly an engine name is renamed: the app wrote these
    fields with the engine's own name, so any other spelling is left as it is.
    """
    if not isinstance(records, list):
        return None
    renamed: list[Any] = []
    for record in records:
        if isinstance(record, dict):
            record = dict(record)
            for key in keys:
                replacement = rename(record.get(key))
                if replacement is not None:
                    record[key] = replacement
        renamed.append(record)
    return renamed if renamed != records else None


def _provider_text(value: Any) -> str:
    return str(value or "").strip().lower()


def _uses_library_search(entry: dict[str, Any]) -> bool:
    """True for a library of this engine, in either the old or the new names."""
    provider = _provider_text(entry.get("rag_provider"))
    if not provider:
        # Both releases give an ordinary library with no provider the default engine.
        return not is_connected_kb(entry)
    return provider in (NEW_PROVIDER, *OLD_PROVIDERS)


def plan_root(root: Path, direction: Direction, plan: Plan, warn: Callable[[str], None]) -> None:
    """Check one library root and add its changes to ``plan``: libraries first, ``kb_config.json`` last."""
    config_path = root / CONFIG_FILENAME
    if config_path.is_symlink():
        raise MigrationError(
            f"{config_path} is a symbolic link; the run would replace it with a file"
        )
    config = _read_json(config_path)
    libraries = config.get("knowledge_bases")
    if not isinstance(libraries, dict):
        libraries = {}
    renamed: list[str] = []
    for name, entry in sorted(libraries.items()):
        if not isinstance(entry, dict) or not _uses_library_search(entry):
            continue
        external = external_root_of(entry)
        folder = Path(external).expanduser() if external else root / name
        library_plan = Plan()
        try:
            _plan_library(folder, direction, library_plan)
        except SkipLibrary as exc:
            warn(f"warning: {exc}; {name} in {config_path} is left as it is")
            continue
        plan.write_backs += library_plan.write_backs
        plan.renames += library_plan.renames
        replacement = direction.provider(_provider_text(entry.get("rag_provider")))
        if replacement is not None:
            entry["rag_provider"] = replacement
        versions = _renamed_records(
            entry.get("index_versions"), ("provider", "signature"), direction.version_provider
        )
        if versions is not None:
            entry["index_versions"] = versions
        if replacement is not None or versions is not None:
            renamed.append(name)
    changes = [Change("set", "set", f"provider names of {', '.join(renamed)}")] if renamed else []
    defaults = config.get("defaults")
    if isinstance(defaults, dict):
        changes += _rename_defaults(defaults, direction, config_path)
    if changes:
        plan.renames.append(_config_step(config_path, config, changes))


@dataclass(frozen=True)
class Change:
    """One change inside a rewritten ``kb_config.json``, worded before and after it is made."""

    verb: str
    past: str
    what: str
    #: Set for a change ``--reverse`` does not undo.
    one_way: bool = False

    def line(self, path: Path, *, done: bool) -> str:
        text = f"{self.past if done else 'would ' + self.verb} {self.what} in {path}"
        return f"{text}; --reverse does not restore it" if self.one_way else text


def _rename_defaults(
    defaults: dict[str, Any], direction: Direction, config_path: Path
) -> list[Change]:
    """Rename the engine names in a root's ``defaults`` in place."""
    changes: list[Change] = []
    value = defaults.get("rag_provider")
    if isinstance(value, str) and _provider_text(value):
        replacement = direction.provider(_provider_text(value))
        if replacement is not None:
            changes.append(Change("set", "set", f"the default engine {value} -> {replacement}"))
        elif not direction.reverse and _provider_text(value) not in MIGRATION_KNOWN_PROVIDERS:
            replacement = NEW_PROVIDER
            changes.append(
                Change(
                    "replace",
                    "replaced",
                    f"the unknown default engine {value} -> {replacement}",
                    one_way=True,
                )
            )
        if replacement is not None:
            defaults["rag_provider"] = replacement
    modes = defaults.get("provider_modes")
    if isinstance(modes, dict):
        for key in list(modes):
            replacement = direction.provider(key)
            if replacement is not None and replacement in modes:
                raise MigrationError(
                    f"{config_path} has provider_modes for both {key} and {replacement}; "
                    "remove one first"
                )
            if replacement is not None:
                modes[replacement] = modes.pop(key)
                changes.append(
                    Change("set", "set", f"the provider_modes key {key} -> {replacement}")
                )
            elif not direction.reverse and key not in MIGRATION_KNOWN_PROVIDERS:
                mode = modes.pop(key)
                changes.append(
                    Change(
                        "remove",
                        "removed",
                        f"the unknown engine {key} (mode {mode!r}) from provider_modes",
                        one_way=True,
                    )
                )
    return changes


def _config_step(path: Path, config: dict[str, Any], changes: list[Change]) -> Step:
    """One rewrite of ``kb_config.json``, printed as a line for each change in it."""
    return Step(
        plan="\n".join(change.line(path, done=False) for change in changes),
        done="\n".join(change.line(path, done=True) for change in changes),
        run=lambda: _write_json(path, config),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directories", nargs="+", type=Path, help="data directories to search")
    parser.add_argument(
        "--dry-run", action="store_true", help="check and list the changes without making them"
    )
    parser.add_argument("--reverse", action="store_true", help="write the old names back")
    args = parser.parse_args(argv)
    direction = Direction(args.reverse)
    plan = Plan()
    try:
        roots = find_library_roots(args.directories)
        for root in roots:
            plan_root(root, direction, plan, lambda message: print(message, file=sys.stderr))
        for step in [*plan.write_backs, *plan.renames]:
            if args.dry_run:
                print(step.plan)
            else:
                step.run()
                print(step.done, flush=True)
    except (MigrationError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{len(roots)} library roots {'checked' if args.dry_run else 'migrated'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
