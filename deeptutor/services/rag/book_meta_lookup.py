# MIT-licensed project file (not derived from DeepTutor sources).
"""ISBN (Open Library) and DOI (Crossref) lookups with a persistent cache.

Sources: Open Library by ISBN (cached) and Crossref by DOI (cached, all papers with a
``doi_primary`` regardless of language). Only a validated ISBN-13 or DOI string is ever sent: no
e-mail, no other query parameters, no body, a generic User-Agent. Malformed identifiers are never
requested (status ``invalid_id`` in the statistics, not cached).

Cache statuses: ``hit`` and ``miss`` are permanent; ``invalid`` is a permanent 4xx other than
404/429 (e.g. 400), also not retried unless ``refresh``; ``error`` (429/5xx/transport failures after
all retries) is retried on the next run. ``refresh`` never destroys a good record: when the
refetch fails the prior record is kept and annotated with ``last_error`` / ``last_error_at``.

Rate limits: Open Library 1.0 s, Crossref 0.5 s between request starts. 429/5xx are retried with
backoff up to ``max_retries``; ``Retry-After`` (seconds or HTTP-date) is honoured up to 60 s, a
longer one trips the breaker at once. After 4 consecutive exhausted failures a client's circuit
breaker opens: its remaining identifiers are ``skipped`` (not cached) and reported in
``stats["breaker_open"]``. Cross-host redirects are never followed.

Time goes through ``time.monotonic`` / ``time.sleep`` (module attributes) so tests control it.
"""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any
from urllib.parse import quote

import httpx

from deeptutor.services.rag.book_meta import normalize_isbn

DEFAULT_USER_AGENT = "book-meta-lookup/1.0 (bibliographic metadata cache for a local study tool)"
KINDS = ("isbn", "doi")
STATUSES = ("hit", "miss", "error", "invalid")
CACHED_STATUSES = ("hit", "miss", "invalid")
SCHEMA_VERSION = "1"
RETRY_AFTER_CAP = 60.0
BREAKER_THRESHOLD = 4
_DOI_RE = re.compile(r"10\.\d{4,9}/\S+")


class LookupFailed(RuntimeError):
    """A request kept failing (429, 5xx or transport error) after all retries."""


class PermanentFailure(LookupFailed):
    """HTTP 4xx other than 404/429: retrying will not help."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class BreakerOpen(LookupFailed):
    """The client's circuit breaker is open; no request was made."""


class InvalidIdentifier(ValueError):
    """The identifier is not a valid ISBN or DOI; it is never sent."""


class CacheError(RuntimeError):
    """The sqlite cache cannot be opened, is corrupt, or has an unknown schema."""


# ---------------------------------------------------------------------------- identifiers


def valid_doi(doi: Any) -> bool:
    """Strict DOI shape; no ``.``/``..`` path segments (path traversal)."""
    if not isinstance(doi, str) or not _DOI_RE.fullmatch(doi):
        return False
    return not any(seg in (".", "..") for seg in doi.split("/"))


def _isbn10_form(isbn13: str) -> str | None:
    if not isbn13.startswith("978"):
        return None
    core = isbn13[3:12]
    total = sum((10 - i) * int(c) for i, c in enumerate(core))
    chk = (11 - total % 11) % 11
    return core + ("X" if chk == 10 else str(chk))


def canonical_isbn(raw: Any) -> str | None:
    """Valid ISBN as 13 ASCII digits, else None (non-ASCII digits are rejected)."""
    got = normalize_isbn(raw) if isinstance(raw, str) else None
    return got if got and re.fullmatch(r"[0-9]{13}", got) else None


def normalize_key(kind: str, key: str) -> str:
    """Cache key: ISBN-13 digits (invalid ISBN raises InvalidIdentifier) or lowercase DOI."""
    if kind not in KINDS:
        raise ValueError(f"unknown cache kind: {kind!r}")
    key = (key or "").strip()
    if kind == "isbn":
        got = canonical_isbn(key)
        if got is None:
            raise InvalidIdentifier(f"not a valid ISBN: {key[:30]!r}")
        return got
    return key.lower()


# ---------------------------------------------------------------------------- cache


class LookupCache:
    """sqlite cache ``(kind, key) -> JSON record`` (WAL, thread-safe, versioned).

    Any sqlite or JSON failure is raised as ``CacheError``.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
            self._db.execute("PRAGMA busy_timeout = 30000")
            self._db.execute("PRAGMA journal_mode = WAL")
            self._db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS lookup ("
                "kind TEXT NOT NULL, key TEXT NOT NULL, record TEXT NOT NULL, fetched_at TEXT NOT NULL, "
                "PRIMARY KEY (kind, key))"
            )
            self._db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
            self._db.commit()
            row = self._db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            if not row or row[0] != SCHEMA_VERSION:
                raise CacheError(f"unsupported lookup cache schema {row[0] if row else None!r} in {self.path}")
        except CacheError:
            self._db.close()
            raise
        except (sqlite3.Error, OSError) as exc:
            if self._db is not None:
                self._db.close()
            raise CacheError(f"cannot open lookup cache {self.path}: {exc}") from exc

    def get(self, kind: str, key: str) -> dict[str, Any] | None:
        k = normalize_key(kind, key)
        try:
            with self._lock:
                row = self._db.execute("SELECT record FROM lookup WHERE kind = ? AND key = ?", (kind, k)).fetchone()
            return json.loads(row[0]) if row else None
        except (sqlite3.Error, json.JSONDecodeError) as exc:
            raise CacheError(f"cannot read lookup cache {self.path}: {exc}") from exc

    def put(self, kind: str, key: str, record: dict[str, Any]) -> None:
        rec = dict(record)
        if rec.get("status") not in STATUSES:
            raise ValueError(f"record['status'] must be one of {STATUSES}")
        if not rec.get("fetched_at"):
            rec["fetched_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        k = normalize_key(kind, key)
        try:
            with self._lock:
                self._db.execute(
                    "INSERT OR REPLACE INTO lookup (kind, key, record, fetched_at) VALUES (?, ?, ?, ?)",
                    (kind, k, json.dumps(rec, ensure_ascii=False), rec["fetched_at"]),
                )
                self._db.commit()
        except sqlite3.Error as exc:
            raise CacheError(f"cannot write lookup cache {self.path}: {exc}") from exc

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()

    def __enter__(self) -> "LookupCache":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


# ---------------------------------------------------------------------------- clients


def _retry_after(resp: httpx.Response) -> float | None:
    ra = (resp.headers.get("retry-after") or "").strip()
    if not ra:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", ra):
        return float(ra)
    try:
        dt = parsedate_to_datetime(ra)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())


class _RateLimitedClient:
    service = "service"

    def __init__(
        self,
        transport: httpx.BaseTransport | None,
        *,
        base_url: str,
        min_interval: float,
        max_retries: int,
        user_agent: str,
        backoff: float = 2.0,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.min_interval = float(min_interval)
        self.max_retries = int(max_retries)
        self.backoff = float(backoff)
        self._last: float | None = None
        self.consecutive_failures = 0
        self.breaker_open = False
        self._http = httpx.Client(
            transport=transport, headers={"User-Agent": user_agent}, timeout=timeout, follow_redirects=False, trust_env=False
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Any:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _throttle(self) -> None:
        if self._last is not None and self.min_interval > 0:
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        self._last = time.monotonic()

    def _trip(self, why: str) -> LookupFailed:
        self.breaker_open = True
        return LookupFailed(why)

    def _fail(self, why: str) -> LookupFailed:
        self.consecutive_failures += 1
        if self.consecutive_failures >= BREAKER_THRESHOLD:
            self.breaker_open = True
        return LookupFailed(why)

    def _get(self, url: str, params: dict[str, str] | None = None) -> httpx.Response:
        """GET with throttling and bounded retries on 429, 5xx and transport errors."""
        if self.breaker_open:
            raise BreakerOpen(f"{self.service} circuit breaker is open")
        last_err = "no attempt"
        for attempt in range(self.max_retries + 1):
            self._throttle()
            delay = self.backoff * (2**attempt)
            try:
                resp = self._http.get(url, params=params)
            except httpx.TransportError as exc:
                last_err = f"transport error: {type(exc).__name__}"
            else:
                if resp.status_code != 429 and resp.status_code < 500:
                    self.consecutive_failures = 0
                    return resp
                last_err = f"HTTP {resp.status_code}"
                ra = _retry_after(resp)
                if ra is not None:
                    if ra > RETRY_AFTER_CAP:
                        raise self._trip(f"{last_err}, Retry-After {ra:.0f}s exceeds {RETRY_AFTER_CAP:.0f}s")
                    delay = ra
            if attempt < self.max_retries:
                time.sleep(min(delay, RETRY_AFTER_CAP))
        raise self._fail(f"{last_err} after {self.max_retries + 1} attempts")

    def _check(self, resp: httpx.Response) -> bool:
        """True for 200, False for 404; raises for everything else."""
        if resp.status_code == 200:
            return True
        if resp.status_code == 404:
            return False
        if 400 <= resp.status_code < 500:
            raise PermanentFailure(resp.status_code)
        raise LookupFailed(f"HTTP {resp.status_code}")


def _names(v: Any) -> list[str]:
    return [str(x.get("name")) for x in (v or []) if isinstance(x, dict) and x.get("name")]


class OpenLibraryClient(_RateLimitedClient):
    service = "openlibrary"

    def __init__(
        self,
        transport: httpx.BaseTransport | None = None,
        *,
        base_url: str = "https://openlibrary.org",
        min_interval: float = 1.0,
        max_retries: int = 3,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        super().__init__(
            transport, base_url=base_url, min_interval=min_interval, max_retries=max_retries, user_agent=user_agent
        )

    def lookup_isbn(self, isbn: str) -> dict[str, Any] | None:
        """Book data for one ISBN, or None when Open Library has no record. Raises on failures.

        Only the validated ISBN-13 is sent. The record is looked up by the exact ``ISBN:<isbn>``
        key; ``isbn_mismatch`` is true when the queried number is absent from the record.
        """
        q = normalize_key("isbn", isbn)
        resp = self._get(
            f"{self.base_url}/api/books", {"bibkeys": f"ISBN:{q}", "format": "json", "jscmd": "data"}
        )
        if not self._check(resp):
            return None
        try:
            data = resp.json()
        except ValueError as exc:
            raise LookupFailed("invalid JSON") from exc
        if not isinstance(data, dict):
            raise LookupFailed("unexpected JSON shape")
        rec = data.get(f"ISBN:{q}")
        if rec is None:
            return None
        if not isinstance(rec, dict):
            raise LookupFailed("unexpected record shape")
        ident = rec.get("identifiers") if isinstance(rec.get("identifiers"), dict) else {}
        i13 = list(rec.get("isbn_13") or ident.get("isbn_13") or [])
        i10 = list(rec.get("isbn_10") or ident.get("isbn_10") or [])
        known = {normalize_isbn(str(x)) for x in i13 + i10} - {None}
        return {
            "source": "openlibrary",
            "query_key": q,
            "title": rec.get("title"),
            "subtitle": rec.get("subtitle"),
            "authors": _names(rec.get("authors")),
            "publishers": _names(rec.get("publishers")),
            "publish_places": _names(rec.get("publish_places")),
            "publish_date": rec.get("publish_date"),
            "edition_name": rec.get("edition_name"),
            "by_statement": rec.get("by_statement"),
            "number_of_pages": rec.get("number_of_pages"),
            "isbn_13": i13,
            "isbn_10": i10,
            "isbn_mismatch": q not in known,
            "key": rec.get("key"),
            "url": rec.get("url"),
            "raw": rec,
        }


def _year(parts: Any) -> int | None:
    try:
        v = parts[0][0]
        if isinstance(v, bool):
            return None
        if isinstance(v, int):
            return v
        if isinstance(v, str) and re.fullmatch(r"\d{4}", v.strip()):
            return int(v)
    except (TypeError, IndexError, KeyError):
        pass
    return None


def _people(v: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for a in v or []:
        if not isinstance(a, dict):
            continue
        if a.get("family") or a.get("given"):
            out.append({"family": a.get("family"), "given": a.get("given")})
        elif a.get("name"):
            out.append({"name": a.get("name"), "org": True})
    return out


class CrossrefClient(_RateLimitedClient):
    service = "crossref"

    def __init__(
        self,
        transport: httpx.BaseTransport | None = None,
        *,
        base_url: str = "https://api.crossref.org",
        min_interval: float = 0.5,
        max_retries: int = 3,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        super().__init__(
            transport, base_url=base_url, min_interval=min_interval, max_retries=max_retries, user_agent=user_agent
        )

    def lookup_doi(self, doi: str) -> dict[str, Any] | None:
        """Work metadata for one DOI, or None on 404. Raises on failures.

        The DOI is validated first (``valid_doi``); the request path is exactly
        ``/works/<percent-encoded doi>`` with no query. The raw message is kept without its
        (large) ``reference`` list.
        """
        d = (doi or "").strip()
        if not valid_doi(d):
            raise InvalidIdentifier(f"not a valid DOI: {d[:40]!r}")
        resp = self._get(f"{self.base_url}/works/{quote(d, safe='/()')}")
        if not self._check(resp):
            return None
        try:
            body = resp.json()
        except ValueError as exc:
            raise LookupFailed("invalid JSON") from exc
        msg = body.get("message") if isinstance(body, dict) else None
        if not isinstance(msg, dict):
            raise LookupFailed("unexpected JSON shape")

        def first(v: Any) -> Any:
            return v[0] if isinstance(v, list) and v else None

        year = None
        dparts = None
        for key in ("issued", "published-print", "published-online", "published"):
            blk = msg.get(key)
            parts = blk.get("date-parts") if isinstance(blk, dict) else None
            if parts and dparts is None:
                dparts = parts
            year = _year(parts)
            if year is not None:
                break
        return {
            "source": "crossref",
            "query_key": d.lower(),
            "title": first(msg.get("title")),
            "subtitle": first(msg.get("subtitle")),
            "container_title": first(msg.get("container-title")),
            "short_container_title": first(msg.get("short-container-title")),
            "authors": _people(msg.get("author")),
            "editor": _people(msg.get("editor")),
            "issued_year": year,
            "issued_date_parts": dparts,
            "volume": msg.get("volume"),
            "issue": msg.get("issue"),
            "page": msg.get("page"),
            "article_number": msg.get("article-number"),
            "doi": msg.get("DOI") or d,
            "type": msg.get("type"),
            "publisher": msg.get("publisher"),
            "isbn": msg.get("ISBN"),
            "issn": msg.get("ISSN"),
            "language": msg.get("language"),
            "raw": {k: v for k, v in msg.items() if k != "reference"},
        }


# ---------------------------------------------------------------------------- orchestration


def _plan_isbns(doc: dict[str, Any]) -> tuple[list[str], int]:
    """Valid ISBN-13 chain (primary then alternates in order) and the number of malformed ones."""
    if doc.get("kind") == "note":
        return [], 0
    chain: list[str] = []
    bad = 0
    raws = [doc.get("isbn_primary"), *[a.get("isbn") for a in (doc.get("isbn_alternates") or []) if isinstance(a, dict)]]
    for raw in raws:
        if not raw:
            continue
        k = canonical_isbn(str(raw))
        if k is None:
            bad += 1
        elif k not in chain:
            chain.append(k)
    return chain, bad


class _Resolver:
    """Resolves identifiers through the cache and the clients; keeps run statistics."""

    def __init__(
        self,
        cache: LookupCache,
        ol: OpenLibraryClient | None,
        cr: CrossrefClient | None,
        *,
        refresh: bool = False,
        limit: int | None = None,
        dry: bool = False,
    ) -> None:
        self.cache, self.ol, self.cr = cache, ol, cr
        self.refresh, self.limit, self.dry = refresh, limit, dry
        self.done: dict[tuple[str, str], str] = {}
        self.alt_possible: set[str] = set()
        self.stats: dict[str, Any] = {
            "documents": 0, "fetched": 0, "would_fetch": 0, "cached": 0, "hit": 0, "miss": 0, "error": 0,
            "invalid": 0, "invalid_id": 0, "kept_on_error": 0, "kept_on_refresh_miss": 0, "skipped_limit": 0, "skipped_breaker": 0,
            "alternates_possible": 0, "breaker_open": [], "isbn_resolved_docs": 0, "doi_resolved_docs": 0,
        }

    def _note_breaker(self, client: Any) -> None:
        if client is not None and client.breaker_open and client.service not in self.stats["breaker_open"]:
            self.stats["breaker_open"].append(client.service)

    def resolve(self, kind: str, key: str) -> str:
        """hit | miss | invalid | error | skipped | unknown (dry run only) for one identifier."""
        st = self.stats
        k = (kind, key)
        if k in self.done:
            return self.done[k]
        cached = self.cache.get(kind, key)
        if cached and cached.get("status") in CACHED_STATUSES and not self.refresh:
            st["cached"] += 1
            self.done[k] = cached["status"]
            return self.done[k]
        client = self.ol if kind == "isbn" else self.cr
        if not self.dry and client is not None and client.breaker_open:
            st["skipped_breaker"] += 1
            self._note_breaker(client)
            return "skipped"
        used = st["would_fetch"] if self.dry else st["fetched"]
        if self.limit is not None and used >= self.limit:
            st["skipped_limit"] += 1
            return "skipped"
        if self.dry:
            st["would_fetch"] += 1
            self.done[k] = "unknown"
            return "unknown"
        st["fetched"] += 1
        try:
            rec = client.lookup_isbn(key) if kind == "isbn" else client.lookup_doi(key)  # type: ignore[union-attr]
        except Exception as exc:  # noqa: BLE001 - failures are recorded, never cached as a miss
            self._note_breaker(client)
            permanent = isinstance(exc, PermanentFailure)
            msg = f"{type(exc).__name__}: {str(exc)[:120]}"
            prior = cached if cached and cached.get("status") in CACHED_STATUSES else None
            if prior is not None:  # refresh must not destroy a good record
                self.cache.put(
                    kind, key,
                    {**prior, "last_error": msg, "last_error_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                )
                st["kept_on_error"] += 1
                self.done[k] = prior["status"]
                return self.done[k]
            if permanent:
                self.cache.put(kind, key, {"status": "invalid", "http_status": exc.status_code, "error": msg})
                st["invalid"] += 1
                self.done[k] = "invalid"
                return "invalid"
            self.cache.put(kind, key, {"status": "error", "error": msg})
            st["error"] += 1
            self.done[k] = "error"
            return "error"
        if rec is None and self.refresh and cached and cached.get("status") == "hit":
            # a refresh must not downgrade a prior hit to a miss
            self.cache.put(
                kind, key,
                {**cached, "last_refresh_miss_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
            )
            st["kept_on_refresh_miss"] += 1
            self.done[k] = "hit"
            return "hit"
        if rec is None:
            self.cache.put(kind, key, {"status": "miss", "source": "openlibrary" if kind == "isbn" else "crossref", "query_key": key})
            st["miss"] += 1
            self.done[k] = "miss"
        else:
            self.cache.put(kind, key, {"status": "hit", **rec})
            st["hit"] += 1
            self.done[k] = "hit"
        return self.done[k]

    def isbn_chain(self, doc: dict[str, Any]) -> dict[str, Any]:
        chain, bad = _plan_isbns(doc)
        self.stats["invalid_id"] += bad
        info: dict[str, Any] = {"resolved": None, "status": None, "chain": []}
        for pos, key in enumerate(chain):
            status = self.resolve("isbn", key)
            info["chain"].append({"isbn": key, "status": status})
            info["status"] = status
            if status == "hit":
                info["resolved"] = key
                self.stats["isbn_resolved_docs"] += 1
                break
            if status in ("miss", "invalid"):
                continue
            if status == "unknown":
                self.alt_possible.update(chain[pos + 1 :])
            break  # error, skipped or unknown: do not spend requests on alternates
        return info

    def doi(self, doc: dict[str, Any]) -> dict[str, Any]:
        raw = doc.get("doi_primary") if doc.get("kind") == "paper" else None
        if not raw:
            return {"doi": None, "status": None}
        d = str(raw).strip().lower()
        if not valid_doi(d):
            self.stats["invalid_id"] += 1
            return {"doi": d[:80], "status": "invalid_id"}
        status = self.resolve("doi", d)
        if status == "hit":
            self.stats["doi_resolved_docs"] += 1
        return {"doi": d, "status": status}

    def finish(self) -> dict[str, Any]:
        planned = {k for (_kind, k) in self.done}
        self.stats["alternates_possible"] = len(self.alt_possible - planned)
        return self.stats


def resolve_isbn_chain(
    doc: dict[str, Any], cache: LookupCache, ol: OpenLibraryClient, *, refresh: bool = False
) -> dict[str, Any]:
    """Resolve one document's ISBN chain: ``{resolved, status, chain: [{isbn, status}]}``."""
    return _Resolver(cache, ol, None, refresh=refresh).isbn_chain(doc)


def resolve_doi(doc: dict[str, Any], cache: LookupCache, cr: CrossrefClient, *, refresh: bool = False) -> dict[str, Any]:
    """Resolve one paper's ``doi_primary``: ``{doi, status}`` (``invalid_id`` when malformed)."""
    return _Resolver(cache, None, cr, refresh=refresh).doi(doc)


def _run(
    candidates: dict[str, Any],
    cache: LookupCache,
    ol: OpenLibraryClient | None,
    cr: CrossrefClient | None,
    *,
    refresh: bool,
    limit: int | None,
    dry: bool,
) -> dict[str, Any]:
    rs = _Resolver(cache, ol, cr, refresh=refresh, limit=limit, dry=dry)
    per_doc: list[dict[str, Any]] = []
    for doc in candidates.get("documents") or []:
        if not isinstance(doc, dict):
            continue
        rs.stats["documents"] += 1
        per_doc.append({
            "source_path": doc.get("source_path"),
            "kb": doc.get("kb"),
            "kind": doc.get("kind"),
            "isbn": rs.isbn_chain(doc),
            "doi": rs.doi(doc),
        })
    out = rs.finish()
    out["per_document"] = per_doc
    return out


def lookup_all(
    candidates: dict[str, Any],
    *,
    cache: LookupCache,
    ol: OpenLibraryClient,
    cr: CrossrefClient,
    refresh: bool = False,
    limit: int | None = None,
) -> dict[str, Any]:
    """Resolve every ISBN (primary, then alternates on a miss) and DOI through the cache.

    Notes are skipped. Hits, misses and permanent 4xx (``invalid``) are cached and not
    re-requested unless ``refresh``; errors are retried next run. ``limit`` caps network fetches.
    Returns statistics plus ``per_document`` (which ID resolved, status, chain tried).
    """
    return _run(candidates, cache, ol, cr, refresh=refresh, limit=limit, dry=False)


def plan_lookups(
    candidates: dict[str, Any], cache: LookupCache, *, refresh: bool = False, limit: int | None = None
) -> dict[str, Any]:
    """Dry run: how many fetches ``lookup_all`` would start (``would_fetch``), no requests made.

    Alternates count only when their primary is already cached as a miss; otherwise the unique
    alternates are reported in ``alternates_possible``.
    """
    return _run(candidates, cache, None, None, refresh=refresh, limit=limit, dry=True)
