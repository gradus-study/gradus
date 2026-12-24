# Modified by the Gradus project, 2026.
"""Identifiers, file selection and PDF evidence for scientific research (#1629).

Nothing here uses the network or runs a repository.
"""

from __future__ import annotations

from pathlib import PurePosixPath
import re
from urllib.parse import urlsplit

_ID = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z][a-z.-]+/\d{7})(?:v[1-9]\d*)?")


class ResearchError(ValueError):
    pass


def arxiv_id(value: str) -> str:
    value = re.sub(r"^arxiv:\s*", "", value.strip(), flags=re.I)
    if "://" in value:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.hostname
            not in {"arxiv.org", "www.arxiv.org", "alphaxiv.org", "www.alphaxiv.org"}
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ResearchError("Use an arXiv identifier or canonical arXiv/alphaXiv paper URL.")
        value = re.sub(r"^/(?:abs|pdf)/", "", parsed.path)
    value = value.removesuffix(".pdf")
    if not _ID.fullmatch(value):
        raise ResearchError(
            "Invalid arXiv identifier; versions and legacy archive IDs are supported."
        )
    return value


def repository(value: str) -> tuple[str, str]:
    parsed = urlsplit(value)
    parts = parsed.path.strip("/").split("/")
    if (
        parsed.scheme != "https"
        or parsed.hostname != "github.com"
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or len(parts) != 2
    ):
        raise ResearchError(
            "Native audit needs https://github.com/owner/repository; other providers can use a configured research MCP server."
        )
    owner, name = parts[0], parts[1].removesuffix(".git")
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]{1,39}", owner)
        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name)
        or name in {".", ".."}
    ):
        raise ResearchError("Invalid GitHub repository identity.")
    return owner, name


def source_path(value: str) -> str:
    path = PurePosixPath(value)
    if not value or path.is_absolute() or ".." in path.parts or "\\" in value or len(value) > 300:
        raise ResearchError("Repository paths must be bounded relative file paths.")
    return path.as_posix()


def read_pdf(raw: bytes, pages: list[int] | None, figures: bool) -> tuple[dict, list[bytes]]:
    from deeptutor.utils import pdf_backend

    try:
        count = pdf_backend.page_count(raw)
    except (RuntimeError, ValueError, OSError) as exc:
        raise ResearchError(
            "Primary PDF is unreadable or damaged; no page evidence was extracted."
        ) from exc
    if not count:
        raise ResearchError("Primary PDF has no source pages.")
    if count > 500:
        raise ResearchError(
            "Research PDF exceeds 500 pages; use the knowledge-base long-document workflow."
        )
    texts = pdf_backend.page_texts(raw) if figures and pages is None else []
    caption_pages = [
        number
        for number, text in enumerate(texts, 1)
        if re.search(r"(?m)^\s*(?:Figure|Fig\.?|图)\s*\d+\s*[:：.]", text, re.I)
    ]
    selected = pages or caption_pages[:20] or list(range(1, min(count, 20) + 1))
    if len(selected) > 20 or any(
        isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= count
        for page in selected
    ):
        raise ResearchError("Choose at most 20 valid one-based source pages.")
    indices = [number - 1 for number in dict.fromkeys(selected)]
    selected_texts = (
        [texts[index] for index in indices] if texts else pdf_backend.page_texts(raw, indices)
    )
    sizes = pdf_backend.page_sizes(raw) if figures else []
    images: list[bytes] = []
    rendered_pages = []
    rows = []
    text_budget = 36000
    for index, full_text in zip(indices, selected_texts, strict=True):
        text = full_text[: min(4000, text_budget)]
        text_budget -= len(text)
        rows.append({"page": index + 1, "text": text, "text_truncated": len(full_text) > len(text)})
        if figures and len(images) < 2:
            scale = min(2.0, 1800 / max(sizes[index]))
            png = pdf_backend.render_page(raw, index, scale=scale)
            if len(png) <= 5 * 1024 * 1024:
                images.append(png)
                rendered_pages.append(index + 1)
    has_text = any(row["text"].strip() for row in rows)
    return {
        "pages": rows,
        "total_pages": count,
        "text_status": "extracted" if has_text else "no_extractable_text",
        "figure_discovery": "caption_candidate_pages"
        if caption_pages
        else "explicit_pages_or_page_fallback",
        "partial": not has_text or len(rows) != count or any(row["text_truncated"] for row in rows),
        "visual_scope": "faithful source-page renders; these are not automatically identified figure crops",
        "rendered_pages": rendered_pages,
    }, images


def choose_files(paths: list[str], *, any_readme: bool = False) -> list[str]:
    """Pick up to six files; ``any_readme`` also takes a root README.rst or README.

    Audits leave it off, because there a README would push out a code file.
    """
    preferred = sorted(
        paths,
        key=lambda path: (
            0
            if path.casefold().startswith("readme")
            else 1
            if re.search(r"(?:model|train|eval|config|requirements)", path, re.I)
            else 2,
            len(path),
            path,
        ),
    )
    return [
        path
        for path in preferred
        if PurePosixPath(path).suffix.lower()
        in {".py", ".md", ".toml", ".yaml", ".yml", ".json", ".txt", ".cpp", ".h"}
        or (any_readme and path.casefold() in {"readme", "readme.rst"})
    ][:6]
