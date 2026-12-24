"""Zotero source: search the current account's own reference library."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import re
from typing import Any

import httpx

from ..web_service import (
    RESEARCH_TIMEOUT_S,
    ZOTERO_LIMITS,
    ZOTERO_MAX_RESULTS,
    ZOTERO_TIMEOUT_S,
    Hit,
    RuntimeCredentials,
    SearchQuery,
    SourceSpec,
    WebServiceError,
)
from ._http import ClientFactory, header_secret, status_code_error, text_field

SOURCE_ID = "zotero"
HOSTS = frozenset({"api.zotero.org"})
_LIBRARY_ID = re.compile(r"[A-Za-z0-9_-]+")  # goes into the request path


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(ZOTERO_TIMEOUT_S, connect=5.0))


def _author(creator: Any) -> str:
    if not isinstance(creator, dict):
        return ""
    names = (text_field(creator.get("firstName")), text_field(creator.get("lastName")))
    return text_field(creator.get("name")) or " ".join(filter(None, names))


def _hit(item: Any) -> Hit | None:
    """Normalize one library item; library fields are user-entered and often null."""
    data = item.get("data") if isinstance(item, dict) else None
    if not isinstance(data, dict):
        return None
    links = item.get("links")
    alternate = links.get("alternate") if isinstance(links, dict) else None
    alt_url = text_field(alternate.get("href")) if isinstance(alternate, dict) else ""
    creators = data.get("creators")
    return Hit(
        source_id=SOURCE_ID,
        url=text_field(data.get("url")) or alt_url,
        alt_url=alt_url or None,
        title=text_field(data.get("title")) or "Untitled",
        snippet=text_field(data.get("abstractNote")),
        authors=[
            name
            for creator in (creators if isinstance(creators, list) else [])
            if (name := _author(creator))
        ],
        published=text_field(data.get("date")) or None,
        doi=text_field(data.get("DOI")) or None,
        item_type=text_field(data.get("itemType")) or None,
    )


class ZoteroSource:
    def __init__(
        self,
        client_factory: ClientFactory | None = None,
        configured: Callable[[], bool] = lambda: False,
    ) -> None:
        self._client_factory = client_factory or _client
        self._configured = configured

    async def search(self, q: SearchQuery, creds: RuntimeCredentials | None) -> list[Hit]:
        user_id, api_key = (creds or {}).get("user_id"), (creds or {}).get("api_key")
        library = user_id.get_secret_value().strip() if user_id else ""
        if not library or api_key is None or not api_key.get_secret_value().strip():
            raise WebServiceError(SOURCE_ID, "unconfigured")
        if not _LIBRARY_ID.fullmatch(library):
            raise WebServiceError(SOURCE_ID, "invalid_credentials")
        headers = {
            "Zotero-API-Version": "3",
            "Authorization": f"Bearer {header_secret(SOURCE_ID, api_key)}",
        }
        # The client's 15 s bounds each read; this bounds redirects and slow bodies too.
        async with asyncio.timeout(RESEARCH_TIMEOUT_S), self._client_factory() as client:
            response = await client.get(
                f"https://api.zotero.org/users/{library}/items/top",
                headers=headers,
                params={
                    "format": "json",
                    "itemType": "-attachment",
                    "limit": min(q.limit, ZOTERO_MAX_RESULTS),
                    "q": q.query,
                    "qmode": "titleCreatorYear",
                },
                follow_redirects=True,
            )
        if response.status_code == 403:
            raise WebServiceError(SOURCE_ID, "invalid_credentials")
        if response.status_code != 200:
            raise WebServiceError(SOURCE_ID, status_code_error(response.status_code))
        payload = response.json()
        if not isinstance(payload, list):
            raise WebServiceError(SOURCE_ID, "upstream_error")
        return [hit for item in payload if (hit := _hit(item))]

    def spec(self) -> SourceSpec:
        return SourceSpec(
            id=SOURCE_ID,
            kinds=frozenset({"search"}),
            configured=self._configured,
            limits=ZOTERO_LIMITS,
            search=self.search,
            hosts=HOSTS,
        )
