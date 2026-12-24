# Modified by the Gradus project, 2026.
"""RAG service exports."""

from .attachment_execution import parse_attachment_records
from .attachment_images import UnreadableImage, check_photo, on_picture_thread, photo_jpeg
from .attachment_library import save_attachment_to_library
from .attachment_source import (
    attachment_page_texts,
    attachment_parse,
    pdf_page_jpeg,
    pdf_page_visuals,
)
from .attachments import (
    MAX_SEARCHED_PASSAGES,
    AttachmentSearchState,
    attachment_parse_attempt,
    attachment_parse_status,
    attachment_passage_texts,
    cleanup_inactive_attachment_products,
    is_attachment_passage,
    other_language_passages,
    refresh_attachment_parse,
    request_attachment_parse,
    search_attachment_chunks,
    session_deletion_consumer,
    submit_attachment_parse,
)
from .factory import (
    DEFAULT_PROVIDER,
    get_pipeline,
    list_pipelines,
    normalize_provider_name,
)
from .file_routing import DocumentType, FileClassification, FileTypeRouter
from .library_copies import (
    LibraryPorts,
    install_library_ports,
    is_saved,
    keep_in_library,
    library_copy_state,
    status_with_library,
    student_files_state,
)
from .service import RAGService
from .source_text import SourceMaterialNotFound, read_source_text, source_text_image

__all__ = [
    "parse_attachment_records",
    "save_attachment_to_library",
    "LibraryPorts",
    "install_library_ports",
    "is_saved",
    "keep_in_library",
    "library_copy_state",
    "status_with_library",
    "student_files_state",
    "attachment_page_texts",
    "attachment_parse",
    "attachment_parse_attempt",
    "attachment_parse_status",
    "attachment_passage_texts",
    "UnreadableImage",
    "check_photo",
    "on_picture_thread",
    "pdf_page_jpeg",
    "pdf_page_visuals",
    "photo_jpeg",
    "cleanup_inactive_attachment_products",
    "refresh_attachment_parse",
    "AttachmentSearchState",
    "MAX_SEARCHED_PASSAGES",
    "is_attachment_passage",
    "other_language_passages",
    "search_attachment_chunks",
    "submit_attachment_parse",
    "SourceMaterialNotFound",
    "read_source_text",
    "source_text_image",
    "request_attachment_parse",
    "session_deletion_consumer",
    "RAGService",
    "FileTypeRouter",
    "FileClassification",
    "DocumentType",
    "get_pipeline",
    "list_pipelines",
    "normalize_provider_name",
    "DEFAULT_PROVIDER",
]
