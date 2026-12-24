"""Built-in sources of the web service."""

from __future__ import annotations

from collections.abc import Callable

from ..web_service import SourceSpec
from . import arxiv, github, web, zotero
from ._http import ClientFactory


def default_specs(
    client_factory: ClientFactory | None = None,
    account_configured: Callable[[str], bool] = lambda _source_id: False,
    *,
    deadline: float | None = None,
) -> dict[str, SourceSpec]:
    """Register the four sources.

    ``account_configured`` answers whether the current account holds the
    credentials a source needs; it is asked on every call, inside the request.
    ``deadline`` (event loop time) keeps an arXiv search from queueing past it.
    """
    specs = (
        web.WebSource(client_factory).spec(),
        arxiv.ArxivSource(client_factory, deadline=deadline).spec(),
        zotero.ZoteroSource(
            client_factory, configured=lambda: account_configured(zotero.SOURCE_ID)
        ).spec(),
        github.GithubSource(client_factory).spec(),
    )
    return {spec.id: spec for spec in specs}


def source_for(target: str) -> str:
    """Return the source that reads a ref or URL, judged by its parsed host."""
    if target.strip().lower().startswith(arxiv.REF_PREFIX) or arxiv.owns_url(target):
        return arxiv.SOURCE_ID
    if github.repository_at(target):
        return github.SOURCE_ID
    return web.SOURCE_ID
