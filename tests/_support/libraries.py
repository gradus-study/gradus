# MIT-licensed project file (not derived from DeepTutor sources).
"""Registered libraries with real documents, indexes and access grants."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import contextvars
import functools
from hashlib import sha256
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from deeptutor.access.account import resolve_user
from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.multi_user import paths
from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService
from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
from deeptutor.services.rag.tm_blocks.visuals import TmVisualAssetCandidateFactory
from deeptutor.services.rag.visual_assets import VisualAssetStore
from tests._support.visuals import visual_block
from tests.casdoor_fake import load_grant, save_grant


def create_library(manager: KnowledgeBaseManager, name: str) -> None:
    """Create a library through the product knowledge creation service."""
    Libraries._create_through_product(manager, name)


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
        from tests._support.document_registry import register_documents

        register_documents(self.folder / "metadata.json", list(documents), raw_dir=self.raw)

    def move(self, old_key: str, new_key: str, *, destination: Library | None = None) -> None:
        """Rename a synthetic registered document while retaining its stable identity."""
        from deeptutor.knowledge.document_registry import (
            document_id_for_path,
            register_library_document,
        )

        metadata = self.folder / "metadata.json"
        identity = document_id_for_path(metadata, old_key)
        target = destination or self
        old_path, new_path = self.raw / old_key, target.raw / new_key
        new_path.parent.mkdir(parents=True, exist_ok=True)
        old_path.rename(new_path)
        register_library_document(target.folder / "metadata.json", new_key, document_id=identity)
        registry = json.loads(metadata.read_text(encoding="utf-8"))
        registry["library_search_documents"].pop(old_key, None)
        metadata.write_text(json.dumps(registry), encoding="utf-8")

    def document_id(self, key: str) -> str:
        """Read the identity assigned to a synthetic document at fixture ingestion."""
        from deeptutor.knowledge.document_registry import document_id_for_path

        return document_id_for_path(self.folder / "metadata.json", key)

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
        """Index every raw document through the configured RAG provider."""
        files = [str(path) for path in sorted(self.raw.rglob("*")) if path.is_file()]
        from deeptutor.services.rag.service import RAGService

        service = RAGService(kb_base_dir=str(self.base), provider="library_search")
        assert asyncio.run(service.initialize(kb_name=self.name, file_paths=files))

    def open_book(self, key: str) -> None:
        """Have the reader open a book, which keeps its table of contents."""
        from deeptutor.knowledge.document_registry import document_id_for_path

        resource = SimpleNamespace(base_dir=self.base, name=self.name)
        metadata = self.base / self.name / "metadata.json"
        doc_key = document_id_for_path(metadata, key) if metadata.exists() else key
        assert TreeCatalogBuilder.document_sections(resource, doc_key) is not None

    def add_figure(self, key: str, png: bytes, **block: Any) -> str:
        """Publish a figure a parser cut out of a document, and return its asset id."""
        with TemporaryDirectory() as cut:
            image = Path(cut) / "figure.png"
            image.write_bytes(png)
            caption = block.get("caption") or block.get("image_caption") or []
            if isinstance(caption, list):
                caption = " ".join(str(value) for value in caption)
            bbox = block.get("bbox")
            figure = TmVisualAssetCandidateFactory().candidate(
                visual_block(
                    self.raw / key,
                    image,
                    kind=str(block.get("type") or "image"),
                    page_index=int(block.get("page_idx") or 0),
                    caption=str(caption),
                    page_context=str(block.get("notes") or ""),
                    bbox=tuple(float(value) for value in bbox) if bbox else None,
                    table_html=str(block.get("table_body") or block.get("table_html") or ""),
                    source_hash=sha256((self.raw / key).read_bytes()).hexdigest(),
                    parser_engine="mineru",
                    parser_signature="library-fixture",
                ),
                kb_dir=self.folder,
            )
            assert figure is not None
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
        self._create_through_product(KnowledgeBaseManager(base_dir=str(base)), name)
        library.add(documents or {})
        if fields:
            library.configure(**fields)
        return library

    @staticmethod
    def _create_through_product(manager: KnowledgeBaseManager, name: str) -> None:
        """Create an empty library through the knowledge creation service."""
        knowledge = importlib.import_module("deeptutor.api.routers.knowledge")

        previous_manager = knowledge.kb_manager
        knowledge.kb_manager = manager
        try:
            from deeptutor.access import provisioning

            @contextmanager
            def no_publication(*_args, **_kwargs):
                yield

            async def create() -> None:
                await knowledge._create_knowledge_base_owned(
                    knowledge._DetachedTasks(),
                    name=name,
                    files=[],
                    rag_provider="library_search",
                    rel_paths=None,
                    embedding_model="",
                )

            async def real_to_thread(func, /, *args, **kwargs):
                context = contextvars.copy_context()
                call = functools.partial(context.run, func, *args, **kwargs)
                return await asyncio.get_running_loop().run_in_executor(None, call)

            with (
                patch.object(provisioning, "library_publication", no_publication),
                patch.object(asyncio, "to_thread", real_to_thread),
            ):
                coroutine = create()
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    asyncio.run(coroutine)
                else:
                    context = contextvars.copy_context()
                    with ThreadPoolExecutor(max_workers=1) as executor:
                        executor.submit(context.run, asyncio.run, coroutine).result()
        finally:
            knowledge.kb_manager = previous_manager
        manager.config = manager._load_config()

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
