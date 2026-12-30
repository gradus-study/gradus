"""Resolve stable document ids within the signed conversation's readable libraries."""

from dataclasses import dataclass
from pathlib import Path

from deeptutor.access.knowledge import resolve_kb
from deeptutor.adapters.tm_service.own_materials import find_own_materials, resolve_shared
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrant
from deeptutor.core.errors import AccessError
from deeptutor.knowledge.document_registry import document_path_for_id
from deeptutor.multi_user.models import KnowledgeResource
from deeptutor.services.rag import owned_document, resolve_attachment_original, saved_document
from deeptutor.services.rag.kb_paths import resolve_kb_dir


@dataclass(frozen=True)
class SourceDocument:
    """Authorized original and the storage coordinates of its parse products."""

    document_id: str
    title: str
    source_type: str
    original: Path | None
    resource: KnowledgeResource | None = None
    document_key: str = ""
    session_id: str = ""
    mime_type: str = ""


def resolve_document(grant: RetrievalGrant, document_id: str) -> SourceDocument | None:
    """Find a document only in this conversation, own libraries, or granted shared libraries.

    Access is checked afresh before any original or parse product is opened. Unknown and
    inaccessible ids both return None; storage and authorization outages propagate.
    """
    row = owned_document(grant.session_id, document_id)
    if row is not None and not row["saved_reference"]:
        return _conversation_document(row, document_id)
    libraries = find_own_materials()
    if libraries.failure or libraries.shared_libraries_unreadable:
        raise OSError("Readable libraries could not be determined")
    resources = {ref: library.resource for ref, library in libraries.libraries.items()}
    for name in grant.kb_names:
        try:
            ref, resource = resolve_shared(name, resolve_kb)
        except AccessError as exc:
            if exc.status_code in {403, 404}:
                continue
            raise
        resources[ref] = resource
    saved = saved_document(document_id)
    for resource in resources.values():
        folder = resolve_kb_dir(resource.base_dir, resource.name)
        try:
            key = document_path_for_id(folder / "metadata.json", document_id)
        except KeyError:
            continue
        # A saved original is still parsed at its stable evidence coordinates. The destination
        # library has just passed the current access decision, even from a later conversation.
        if saved is not None:
            return _conversation_document(saved, document_id, source_type="my_materials")
        original = folder / "raw" / key
        return SourceDocument(
            document_id,
            Path(key).name,
            "textbook" if resource.source == "admin" else "my_materials",
            original,
            resource=resource,
            document_key=key,
        )
    return None


def _conversation_document(
    row: dict, document_id: str, *, source_type: str = "chat_attachment"
) -> SourceDocument:
    return SourceDocument(
        document_id,
        row["filename"],
        source_type,
        resolve_attachment_original(row["session_id"], document_id, row["filename"]),
        session_id=row["session_id"],
        mime_type=row["mime_type"],
    )
