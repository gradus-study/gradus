# MIT-licensed project file (not derived from DeepTutor sources).
"""Registered libraries with real documents, indexes and access grants."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any

from deeptutor.access.account import resolve_user
from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.multi_user import paths
from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService
from deeptutor.services.parsing.types import ParsedDocument
from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.visual_assets import VisualAssetStore, collect_visual_assets
from tests.casdoor_fake import load_grant, save_grant


class Library:
    """A registered library in the storage of the account that owns it."""

    def __init__(self, base: Path, name: str, ref: str, folder: Path | None = None) -> None:
        self.base = base
        self.name = name
        #: What the owner of a private library, and every reader of a site library, calls it.
        self.ref = ref
        #: Elsewhere than in ``base`` for a linked library.
        self.folder = folder or base / name

    @property
    def raw(self) -> Path:
        return self.folder / "raw"

    def add(self, documents: Mapping[str, str | bytes]) -> None:
        """Put documents into the library, replacing those of the same key."""
        self.raw.mkdir(parents=True, exist_ok=True)
        for key, content in documents.items():
            path = self.raw / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))

    def describe(self, key: str, **bib: Any) -> None:
        """Record what is known of a document as a book."""
        path = self.folder / "doc_meta.json"
        records = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        records[key] = {"bib": bib}
        path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

    def configure(self, **fields: Any) -> None:
        """Change the registration of the library."""
        config = KnowledgeBaseConfigService.get_instance(self.base / "kb_config.json")
        config.set_kb_config(self.name, fields)

    def index(self) -> None:
        """Index every document, without a model."""
        files = [str(path) for path in sorted(self.raw.rglob("*")) if path.is_file()]
        assert asyncio.run(FulltextIndex(str(self.base)).initialize(self.name, files))

    def open_book(self, key: str) -> None:
        """Have the reader open a book, which keeps its table of contents."""
        resource = SimpleNamespace(base_dir=self.base, name=self.name)
        assert TreeCatalogBuilder.document_sections(resource, key) is not None

    def add_figure(self, key: str, png: bytes, **block: Any) -> str:
        """Publish a figure a parser cut out of a document, and return its asset id."""
        with TemporaryDirectory() as cut:
            image = Path(cut) / "figure.png"
            image.write_bytes(png)
            parsed = ParsedDocument(
                markdown="",
                blocks=[{"type": "image", "img_path": str(image), **block}],
                asset_dir=Path(cut),
                engine="mineru",
            )
            [figure] = collect_visual_assets(parsed, self.raw / key, self.folder)
            VisualAssetStore(self.folder).publish([figure])
        return figure.record["asset_id"]


class Libraries:
    """Creates libraries, and lets accounts read those of the site."""

    def site(
        self, name: str, documents: Mapping[str, str | bytes] | None = None, **fields: Any
    ) -> Library:
        """A library of the administrator, which no other account can read yet.

        ``visible_to_students=True`` opens it to every account, without a grant.
        """
        base = paths.ADMIN_WORKSPACE_ROOT / "knowledge_bases"
        return self._create(base, name, f"admin:kb:{name}", documents, fields)

    def own(
        self,
        account: str,
        name: str,
        documents: Mapping[str, str | bytes] | None = None,
        **fields: Any,
    ) -> Library:
        """A private library of an account."""
        base = resolve_user(account).scope.root / "knowledge_bases"
        return self._create(base, name, f"user:kb:{name}", documents, fields)

    def _create(self, base, name, ref, documents, fields) -> Library:
        library = Library(base, name, ref)
        library.add(documents or {})
        KnowledgeBaseManager(base_dir=str(base)).register_knowledge_base(name)
        if fields:
            library.configure(**fields)
        return library

    def linked(self, name: str, folder: Path) -> Library:
        """A library of the administrator whose files stay in ``folder``."""
        folder.mkdir(parents=True, exist_ok=True)
        base = paths.ADMIN_WORKSPACE_ROOT / "knowledge_bases"
        KnowledgeBaseManager(base_dir=str(base)).register_linked_kb(
            name, str(folder), "library_search"
        )
        return Library(base, name, f"admin:kb:{name}", folder)

    def grant(self, account: str, *refs: str) -> None:
        """Let an account read libraries of the site."""
        grant = load_grant(account)
        grant["knowledge_bases"] += [{"resource_id": ref} for ref in refs]
        save_grant(account, grant)

    def revoke(self, account: str, *refs: str) -> None:
        """Take back what ``grant`` gave."""
        grant = load_grant(account)
        granted = {row["resource_id"] for row in grant["knowledge_bases"]}
        assert granted.issuperset(refs)
        grant["knowledge_bases"] = [
            row for row in grant["knowledge_bases"] if row["resource_id"] not in refs
        ]
        save_grant(account, grant)
