"""Make the repository's ``scripts`` namespace importable from the server process.

``scripts/`` (``import_ocr_cache``, ``migrate.kb_plan``) lives next to the ``deeptutor``
package in a source checkout and is not part of the installed package list.  The
incremental ingest reuses those modules unchanged, so the checkout root is added to
``sys.path`` once when it holds a ``scripts`` directory.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path
import sys
import threading

_lock = threading.Lock()


def repo_root() -> Path:
    import deeptutor

    return Path(deeptutor.__file__).resolve().parents[1]


def ensure_scripts_importable() -> None:
    with _lock:
        root = repo_root()
        if not (root / "scripts").is_dir():
            raise RuntimeError(f"scripts/ not found next to the deeptutor package ({root})")
        if str(root) not in sys.path and not any(
            Path(p or ".").resolve() == root for p in sys.path if isinstance(p, str)
        ):
            sys.path.append(str(root))
