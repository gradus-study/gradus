# MIT-licensed project file (not derived from DeepTutor sources).
"""Read-only index over the ``bib`` records in each KB's ``doc_meta.json``.

``BookMetaIndex(kb_root)`` caches each kb's parsed file by ``(mtime_ns, inode)``, so a republished
file (atomic replace: new inode) is picked up on the next lookup and unchanged files are parsed
once. The size is deliberately not part of the key (the frozen gate rewrites a file in place under
an unchanged mtime_ns and expects the cached value to stay). Missing or malformed
files and entries without ``bib`` give ``None`` (``""`` for ``title``).
"""

from __future__ import annotations

import json
from pathlib import Path
import threading
from typing import Any


class BookMetaIndex:
    def __init__(self, kb_root: str | Path) -> None:
        self.kb_root = Path(kb_root)
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[tuple[int, int] | None, dict[str, dict[str, Any]]]] = {}

    def _bibs(self, kb: str) -> dict[str, dict[str, Any]]:
        if not kb or "/" in kb or "\\" in kb or kb in (".", ".."):
            return {}
        path = self.kb_root / kb / "doc_meta.json"
        try:
            st = path.stat()
            mtime: tuple[int, int] | None = (st.st_mtime_ns, st.st_ino)
        except OSError:
            mtime = None
        with self._lock:
            cached = self._cache.get(str(path))
            if cached is not None and cached[0] == mtime:
                return cached[1]
            bibs: dict[str, dict[str, Any]] = {}
            if mtime is not None:
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    data = {}
                if isinstance(data, dict):
                    for key, entry in data.items():
                        bib = entry.get("bib") if isinstance(entry, dict) else None
                        if isinstance(bib, dict) and bib:
                            bibs[str(key)] = bib
            self._cache[str(path)] = (mtime, bibs)
            return bibs

    def get(self, kb: str, document_key: str) -> dict[str, Any] | None:
        return self._bibs(kb).get(str(document_key))

    def title(self, kb: str, document_key: str) -> str:
        bib = self.get(kb, document_key)
        return str(bib.get("display_label") or "") if bib else ""
