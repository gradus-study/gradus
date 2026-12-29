"""Full-text recall and the unchanged Python BM25 scorer."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
from time import perf_counter, perf_counter_ns
from typing import TYPE_CHECKING, Any
import unicodedata

from library_search_service.storage.bm25_cache import (
    VOCABULARY_CACHE,
    IndexConnection,
    Postings,
    _numpy,
)
from library_search_service.storage.tokenizer import fts_expression, tokenize

if TYPE_CHECKING:
    import numpy as np

BM25_K1 = 1.2
BM25_B_DEFAULT = 0.3
BM25_B_ENV = "LIBRARY_SEARCH_BM25_B"
BM25_IDF_FLOOR = 1e-6
BUSY_TIMEOUT_MS = 5000
_U61_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
logger = logging.getLogger(__name__)
score_logger = logger.getChild("score")


class FtsStorageError(RuntimeError):
    """A storage failure must never become an empty search result."""


def assert_current_schema(connection: sqlite3.Connection) -> None:
    if connection.execute("PRAGMA user_version").fetchone()[0] != 9:
        raise FtsStorageError("Full-text schema is incompatible.")


def bm25_b_from_env(environ: Mapping[str, str] | None = None) -> float:
    """Read BM25 ``b``; unset, empty or non-numeric is the default (0.3).

    A finite value outside [0, 1] also falls back to the default, with one
    WARNING (no clamping).
    """
    source = os.environ if environ is None else environ
    raw = source.get(BM25_B_ENV)
    if raw is None or not str(raw).strip():
        return BM25_B_DEFAULT
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return BM25_B_DEFAULT
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        logger.warning(
            "%s=%r is outside [0, 1]; using the default b=%s",
            BM25_B_ENV,
            raw,
            BM25_B_DEFAULT,
        )
        return BM25_B_DEFAULT
    return value


def connect_database(
    path: Path, *, read_only: bool = False, immutable: bool = False
) -> sqlite3.Connection:
    """Open an FTS connection with explicit contention and durability settings.

    ``immutable`` (read-only only) promises the database file will not change
    while the connection is open. SQLite then reads it without the journal
    sidecars a WAL database otherwise creates (``-wal``/``-shm``), so a
    diagnostic reader leaves the index directory exactly as it found it. It is
    off by default: live readers must still see a writer's WAL.
    """
    target = Path(path)
    original_identity = None
    if target.exists():
        stat = target.stat()
        original_identity = (stat.st_dev, stat.st_ino)
    connection: sqlite3.Connection | None = None
    try:
        if read_only:
            query = "mode=ro&immutable=1" if immutable else "mode=ro"
            connection = sqlite3.connect(
                f"{target.resolve().as_uri()}?{query}",
                uri=True,
                timeout=5,
                factory=IndexConnection,
            )
        else:
            connection = sqlite3.connect(target, timeout=5, factory=IndexConnection)
        connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        if not read_only:
            mode = connection.execute("PRAGMA journal_mode=DELETE").fetchone()
            if not mode or str(mode[0]).lower() != "delete":
                raise FtsStorageError(f"Could not enable SQLite rollback journal for {target}.")
        # Force SQLite to open the file before associating it with a cache identity.
        connection.execute("PRAGMA data_version").fetchone()
        stat = target.stat()
        if not immutable and (
            original_identity is None or original_identity == (stat.st_dev, stat.st_ino)
        ):
            connection.index_identity = (str(target.resolve()), stat.st_dev, stat.st_ino)
        return connection
    except sqlite3.Error as exc:
        if connection is not None:
            connection.close()
        raise FtsStorageError(f"Could not open fulltext_index database {target}: {exc}") from exc
    except FtsStorageError:
        if connection is not None:
            connection.close()
        raise


def _unicode61_tokens(text: str) -> list[str]:
    """Approximate FTS5 ``unicode61`` tokens of already-normalized text.

    Letters and numbers are token characters; everything else separates.
    Text reaching FTS is ``tokenize`` output (ASCII words casefolded, CJK
    bigrams), so only diacritic removal is applied beyond the split.
    """
    tokens = []
    for token in _U61_TOKEN.findall(str(text or "")):
        if not token.isascii():
            decomposed = unicodedata.normalize("NFD", token)
            token = "".join(
                character for character in decomposed if not unicodedata.combining(character)
            )
        tokens.append(token.casefold())
    return tokens


def _varint(buffer: bytes, position: int) -> tuple[int, int]:
    """Read one SQLite/FTS5 varint (big-endian, 7 bits per byte, 9 bytes max)."""
    value = 0
    for _ in range(8):
        byte = buffer[position]
        position += 1
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            return value, position
    value = (value << 8) | buffer[position]
    return value, position + 1


def _unpack_counts(packed: str | None) -> Postings:
    """Decode the interleaved doc,tf columns without materializing Python integers."""
    np = _numpy()
    values = _unpack_integers(packed).reshape(-1, 2)
    if np.any(values[1:, 0] <= values[:-1, 0]):
        raise ValueError("packed postings must have unique, sorted document ids")
    return Postings(values[:, 0], values[:, 1])


_PACKED_INTEGER_CHARACTERS = str.maketrans("", "", "0123456789,")


def _unpack_integers(packed: str | None) -> np.ndarray:
    np = _numpy()
    # Older NumPy versions silently accept a valid prefix of malformed input.
    # Validate the entire string while keeping the integer parsing outside Python.
    if not packed:
        return np.empty(0, dtype=np.int64)
    # The usual nonnegative pack avoids a backtracking regex on 100k+ candidates.
    valid = (
        re.fullmatch(r"-?[0-9]+(?:,-?[0-9]+)*", packed) is not None
        if "-" in packed
        else not packed.translate(_PACKED_INTEGER_CHARACTERS)
        and packed[0] != ","
        and packed[-1] != ","
        and ",," not in packed
    )
    if not valid:
        raise ValueError("malformed packed integers")
    values = np.fromstring(packed, dtype=np.int64, sep=",")
    if len(values) != packed.count(",") + 1:
        raise ValueError("incomplete packed integers")
    return values


# Python's sqlite3 releases and retakes the GIL for every row it steps,
# so a few thousand (term, doc) rows per lookup turned into a GIL hand-off storm
# under 4-6 request threads (17x median latency). Packed queries return one row
# per term or phrase; the row-wise queries stay as the fallback.
_PACKING_ERRORS = (sqlite3.DataError, sqlite3.OperationalError, ValueError)


def _varints(buffer: bytes) -> list[int]:
    values: list[int] = []
    position = 0
    while position < len(buffer):
        value, position = _varint(buffer, position)
        values.append(value)
    return values


class Bm25Scorer:
    """FTS5 ``bm25()`` recomputed in Python with an adjustable ``b``.

    Same formula as FTS5: for each query phrase ``t``,
    ``idf(t) * tf * (k1 + 1) / (tf + k1 * (1 - b + b * dl / avgdl))`` with
    ``idf(t) = max(1e-6, ln((N - n + 0.5) / (n + 0.5)))``. ``N`` and the token
    total come from the FTS5 averages record, ``dl`` from the docsize table.
    ``tf`` and ``n`` per phrase come from an ``fts5vocab`` instance table
    (exact positions, so multi-token phrases such as ``2.41`` count like FTS5
    does); if that table is unavailable or disagrees with FTS5's own MATCH
    count, the row text is tokenized instead. Scores are positive (FTS5's sign
    reversed).
    """

    VOCAB_TABLE = "temp.fulltext_index_bm25_vocab"
    # Rows stepped by the last vocabulary lookup (logged; per-row reads are the slow path).
    rows_read = 0

    def __init__(
        self,
        connection: sqlite3.Connection,
        tokens: Sequence[str],
        *,
        b: float,
        k1: float = BM25_K1,
    ) -> None:
        self.connection = connection
        self.b = float(b)
        self.k1 = float(k1)
        self.tokens = list(tokens)
        # One phrase per query token, as FTS5 parses '"t1" AND "t2"'.
        self.phrases = [_unicode61_tokens(token) for token in self.tokens]
        # Existing transactions may contain private writes or an older WAL snapshot.
        owns_snapshot = not connection.in_transaction
        self._cache_version = VOCABULARY_CACHE.version(connection) if owns_snapshot else None
        if owns_snapshot:
            connection.execute("BEGIN")
        try:
            self.row_count, self.average = self._averages()
            if self._cache_version != VOCABULARY_CACHE.version(connection):
                self._cache_version = None
            self._hits: dict[str, int] = {}
            self.frequencies = self._vocab_frequencies()
            if self.frequencies is None and not self._hits:
                self._hits = self._match_counts(self.tokens)
            self.idf = [self._idf(index) for index in range(len(self.tokens))]
            # A frequent term already guarantees a broad OR fill. Load before competing
            # lookup threads start more SQLite work; selective queries can still defer.
            self.lengths = (
                VOCABULARY_CACHE.lengths(
                    self._cache_version,
                    self._read_lengths,
                    row_count=self.row_count,
                    candidate_count=max(map(len, self.frequencies), default=0),
                )
                if self.frequencies is not None
                else None
            )
        finally:
            if owns_snapshot:
                connection.rollback()

    def _read_lengths(self) -> Postings | None:
        """Keep sparse rowids: deleting a book leaves gaps in the docsize table."""
        np = _numpy()
        if self._cache_version != VOCABULARY_CACHE.version(self.connection):
            return None

        # Stepping 130k SQLite rows under concurrent requests recreates the GIL
        # hand-off storm even when the resulting array is cached. Pack the cold scan too.
        found = self.connection.execute(
            "SELECT group_concat(id), group_concat(hex(sz)) FROM "
            "(SELECT id, sz FROM chunks_fts_docsize ORDER BY id)"
        ).fetchone()
        docs = _unpack_integers(found[0])

        def lengths():
            for size in found[1].split(",") if found[1] is not None else []:
                try:
                    yield sum(_varints(bytes.fromhex(size)))
                except (IndexError, TypeError):
                    yield 0

        counts = np.fromiter(lengths(), dtype=np.int64)
        if len(docs) != self.row_count or len(counts) != self.row_count:
            return None
        # A commit during this deferred scan must not publish a different snapshot.
        if self._cache_version != VOCABULARY_CACHE.version(self.connection):
            return None
        return Postings(docs, counts)

    def _averages(self) -> tuple[int, float]:
        found = self.connection.execute("SELECT block FROM chunks_fts_data WHERE id=1").fetchone()
        try:
            values = _varints(bytes(found[0])) if found is not None else []
        except (IndexError, TypeError):
            values = []
        if values:
            rows = int(values[0])
            total = sum(int(value) for value in values[1:])
        else:  # pragma: no cover -- FTS5 always writes the averages record
            rows = int(self.connection.execute("SELECT count(*) FROM chunks_fts").fetchone()[0])
            total = sum(
                len(_unicode61_tokens(str(text or "")))
                for (text,) in self.connection.execute("SELECT search_text FROM chunks_fts")
            )
        average = (total / rows) if rows > 0 and total > 0 else 1.0
        return rows, average

    def _match_count(self, token: str) -> int:
        return int(
            self.connection.execute(
                "SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                (fts_expression([token]),),
            ).fetchone()[0]
        )

    def _match_counts(self, tokens: list[str]) -> dict[str, int]:
        """Pack the guard into a single SQLite step, below the compound SELECT limit."""
        if len(tokens) == 1:
            return {tokens[0]: self._match_count(tokens[0])}
        counts = {}
        for start in range(0, len(tokens), 256):
            batch = tokens[start : start + 256]
            statement = " UNION ALL ".join(
                f"SELECT {index} AS i, count(*) AS n FROM chunks_fts WHERE chunks_fts MATCH ?"
                for index in range(len(batch))
            )
            packed = self.connection.execute(
                f"SELECT group_concat(i || ':' || n) FROM ({statement})",
                [fts_expression([token]) for token in batch],
            ).fetchone()[0]
            indexed = dict(tuple(map(int, item.split(":"))) for item in packed.split(","))
            if set(indexed) != set(range(len(batch))):
                raise ValueError("packed match counts do not cover the requested tokens")
            counts.update((token, indexed[index]) for index, token in enumerate(batch))
        return counts

    def _vocab_frequencies(self) -> list[Mapping[int, int]] | None:
        """Per phrase ``{rowid: tf}`` from fts5vocab, or ``None`` to use row text."""
        started = perf_counter()
        self.rows_read = 0
        cached = {token: VOCABULARY_CACHE.get(self._cache_version, token) for token in self.tokens}
        try:
            return self._lookup_vocab_frequencies(cached)
        finally:
            duration_ms = (perf_counter() - started) * 1000
            hits = sum(counts is not None for counts in cached.values())
            identity = getattr(self.connection, "index_identity", None)
            fields = {
                "duration_ms": duration_ms,
                "term_count": len(cached),
                "cache_hits": hits,
                "cache_misses": len(cached) - hits,
                "rows_read": self.rows_read,
                "index_id": f"{identity[1]}:{identity[2]}" if identity else "unknown",
            }
            logger.info(
                "fulltext_index_bm25_vocab_lookup duration_ms=%(duration_ms).3f "
                "term_count=%(term_count)d cache_hits=%(cache_hits)d "
                "cache_misses=%(cache_misses)d rows_read=%(rows_read)d index_id=%(index_id)s",
                fields,
                extra=fields,
            )

    def _lookup_vocab_frequencies(
        self, cached: dict[str, Mapping[int, int] | None]
    ) -> list[Mapping[int, int]] | None:
        if all(counts is not None for counts in cached.values()):
            return [cached[token] for token in self.tokens]
        try:
            self.connection.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS {self.VOCAB_TABLE} "
                "USING fts5vocab(main, chunks_fts, instance)"
            )
        except sqlite3.Error:
            return None
        # UNION ALL batches indexed term seeks without a cross-term grouping sort.
        missing_terms = list(
            dict.fromkeys(
                phrase[0]
                for token, phrase in zip(self.tokens, self.phrases, strict=True)
                if cached[token] is None and len(phrase) == 1
            )
        )
        single_counts: dict[str, Mapping[int, int]] = {}
        for start in range(0, len(missing_terms), 256):
            terms = missing_terms[start : start + 256]
            try:
                single_counts.update(self._packed_term_counts(terms))
            except _PACKING_ERRORS:
                single_counts.update(self._row_term_counts(terms))
        frequencies: list[Mapping[int, int]] = []
        fresh: dict[str, Mapping[int, int]] = {}
        self._hits = self._match_counts([token for token in cached if cached[token] is None])
        for token, phrase in zip(self.tokens, self.phrases, strict=True):
            if cached[token] is not None:
                frequencies.append(cached[token])
                continue
            if len(phrase) == 1:
                counts = single_counts[phrase[0]]
            else:
                counts = self._phrase_counts(phrase)
            if len(counts) != self._hits[token]:
                # The emulated unicode61 terms disagree with FTS5 (for
                # example an unusual diacritic): score from row text instead.
                self._hits.update(
                    {key: len(value) for key, value in cached.items() if value is not None}
                )
                return None
            frequencies.append(counts)
            fresh[token] = counts
        if self._cache_version is not None and self._cache_version == VOCABULARY_CACHE.version(
            self.connection
        ):
            for token, counts in fresh.items():
                VOCABULARY_CACHE.put(self._cache_version, token, counts)
        return frequencies

    def _packed_term_counts(self, terms: list[str]) -> dict[str, Postings]:
        """One ``(term, packed)`` row per term; raises a packing error to fall back."""
        # UNION ALL batches indexed term seeks without a cross-term grouping sort.
        statement = " UNION ALL ".join(
            "SELECT ?, group_concat(doc || ',' || n) FROM "
            f"(SELECT doc, count(*) AS n FROM {self.VOCAB_TABLE} WHERE term=? GROUP BY doc ORDER BY doc)"
            for _ in terms
        )
        rows = self.connection.execute(
            statement, [value for term in terms for value in (term, term)]
        ).fetchall()
        self.rows_read += len(rows)
        counts = {str(term): _unpack_counts(packed) for term, packed in rows}
        if len(rows) != len(terms) or set(counts) != set(terms):
            raise ValueError("packed vocabulary rows do not cover the requested terms")
        return counts

    def _row_term_counts(self, terms: list[str]) -> dict[str, dict[int, int]]:
        """Row-wise fallback: one ``(term, doc, tf)`` row per posting."""
        counts: dict[str, dict[int, int]] = {term: {} for term in terms}
        statement = " UNION ALL ".join(
            f"SELECT ?, doc, count(*) FROM {self.VOCAB_TABLE} WHERE term=? GROUP BY doc"
            for _ in terms
        )
        for term, doc, count in self.connection.execute(
            statement, [value for term in terms for value in (term, term)]
        ):
            self.rows_read += 1
            counts[str(term)][int(doc)] = int(count)
        return counts

    def _phrase_counts(self, phrase: list[str]) -> Mapping[int, int]:
        """Per-row ``tf`` of a multi-token phrase (consecutive offsets in one column)."""
        try:
            return self._packed_phrase_counts(phrase)
        except _PACKING_ERRORS:
            return self._row_phrase_counts(phrase)

    def _packed_phrase_counts(self, phrase: list[str]) -> Postings:
        # Each (term, doc, col, offset) instance is unique, so the join yields one
        # row per phrase start, the same starts the row-wise path counts.
        ctes = ", ".join(
            f"p{index} AS MATERIALIZED "
            f"(SELECT doc, col, offset FROM {self.VOCAB_TABLE} WHERE term=?)"
            for index in range(len(phrase))
        )
        joins = " ".join(
            f"JOIN p{index} ON p{index}.doc = p0.doc AND p{index}.col = p0.col "
            f"AND p{index}.offset = p0.offset + {index}"
            for index in range(1, len(phrase))
        )
        found = self.connection.execute(
            "SELECT group_concat(doc || ',' || n) FROM "
            f"(WITH {ctes} SELECT p0.doc AS doc, count(*) AS n FROM p0 {joins} "
            "GROUP BY p0.doc ORDER BY p0.doc)",
            phrase,
        ).fetchone()
        self.rows_read += 1
        return _unpack_counts(found[0] if found is not None else None)

    def _row_phrase_counts(self, phrase: list[str]) -> dict[int, int]:
        positions: list[dict[tuple[int, int], set[int]]] = []
        for term in phrase:
            found: dict[tuple[int, int], set[int]] = {}
            for doc, column, offset in self.connection.execute(
                f"SELECT doc, col, offset FROM {self.VOCAB_TABLE} WHERE term=?",
                (term,),
            ):
                self.rows_read += 1
                found.setdefault((int(doc), str(column)), set()).add(int(offset))
            positions.append(found)
        counts: dict[int, int] = {}
        for (doc, column), starts in positions[0].items():
            hits = sum(
                1
                for start in starts
                if all(
                    start + index in positions[index].get((doc, column), ())
                    for index in range(1, len(phrase))
                )
            )
            if hits:
                counts[doc] = counts.get(doc, 0) + hits
        return counts

    def _idf(self, index: int) -> float:
        if self.frequencies is not None:
            hits = len(self.frequencies[index])
        else:
            hits = self._hits[self.tokens[index]]
        value = math.log((self.row_count - hits + 0.5) / (hits + 0.5))
        return value if value > 0.0 else BM25_IDF_FLOOR

    @staticmethod
    def _text_frequency(document: list[str], phrase: list[str]) -> int:
        size = len(phrase)
        if size == 0:
            return 0
        if size == 1:
            return document.count(phrase[0])
        first = phrase[0]
        return sum(
            1
            for index in range(len(document) - size + 1)
            if document[index] == first and document[index : index + size] == phrase
        )

    def score(self, rowid: int, size: bytes | None, text: str | None = None) -> float:
        """BM25 of one row; ``text`` is needed only on the row-text path."""
        document = _unicode61_tokens(text or "") if self.frequencies is None else None
        length: float | None = None
        if size is not None:
            try:
                length = float(sum(_varints(bytes(size))))
            except (IndexError, TypeError):
                length = None
        if length is None:
            if document is None:
                document = _unicode61_tokens(text or "")
            length = float(len(document))
        norm = self.k1 * (1.0 - self.b + self.b * length / self.average)
        total = 0.0
        for index, (phrase, idf) in enumerate(zip(self.phrases, self.idf, strict=True)):
            if self.frequencies is not None:
                frequency = self.frequencies[index].get(rowid, 0)
            else:
                frequency = self._text_frequency(document or [], phrase)
            if frequency:
                total += idf * (frequency * (self.k1 + 1.0)) / (frequency + norm)
        return total

    def ranked(
        self,
        expression: str,
        *,
        limit: int,
        document_keys: list[str] | None,
        excluded: set[int],
        doc_weights: Mapping[str, float] | None = None,
    ) -> list[tuple[int, float]]:
        """All MATCH rows scored, best first (ties by rowid), at most ``limit``.

        ``doc_weights`` multiplies each row's score by its document's
        factor before sorting, so the factor decides who survives the ``limit`` cut.
        """
        clauses = ["chunks_fts MATCH ?"]
        params: list[Any] = [expression]
        if document_keys:
            clauses.append(f"document_key IN ({','.join('?' for _ in document_keys)})")
            params.extend(document_keys)
        if excluded:
            clauses.append(f"rowid NOT IN ({','.join('?' for _ in excluded)})")
            params.extend(sorted(excluded))
        if (
            self.frequencies is not None
            and self._cache_version is not None
            and not self.connection.in_transaction
        ):
            try:
                docs, keys = self._packed_match_rows(clauses, params, with_keys=bool(doc_weights))
                if not len(docs):
                    return []
                if self.lengths is None:
                    self.lengths = (
                        VOCABULARY_CACHE.lengths(
                            self._cache_version,
                            self._read_lengths,
                            row_count=self.row_count,
                            candidate_count=len(docs),
                        )
                        if self._cache_version == VOCABULARY_CACHE.version(self.connection)
                        else None
                    )
            except _PACKING_ERRORS:
                pass
            else:
                if self.lengths is not None:
                    return self._ranked_arrays(docs, keys, limit=limit, doc_weights=doc_weights)
        text_column = "m.search_text" if self.frequencies is None else "NULL"
        rows = self.connection.execute(
            f"""
            SELECT m.rowid, d.sz, {text_column}, m.document_key
            FROM (
                SELECT rowid, search_text, document_key FROM chunks_fts
                WHERE {" AND ".join(clauses)}
            ) AS m
            LEFT JOIN chunks_fts_docsize AS d ON d.id = m.rowid
            """,
            params,
        ).fetchall()
        scored = [
            (
                int(rowid),
                self.score(int(rowid), size, text)
                * (doc_weights.get(str(key), 1.0) if doc_weights else 1.0),
            )
            for rowid, size, text, key in rows
        ]
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[: max(0, int(limit))]

    def _ranked_arrays(
        self,
        docs: np.ndarray,
        keys: list[str],
        *,
        limit: int,
        doc_weights: Mapping[str, float] | None,
    ) -> list[tuple[int, float]]:
        np = _numpy()
        started = perf_counter_ns()
        scores = self._scores(docs)
        if doc_weights:
            scores *= np.fromiter((doc_weights.get(key, 1.0) for key in keys), dtype=np.float64)
        order = np.lexsort((docs, -scores))[: max(0, int(limit))]
        score_ms = (perf_counter_ns() - started) / 1_000_000
        score_logger.info(
            "fulltext_index_bm25_score score_ms=%.3f candidate_count=%d",
            score_ms,
            len(docs),
            extra={"score_ms": score_ms, "candidate_count": len(docs)},
        )
        return [(int(docs[index]), float(scores[index])) for index in order]

    def _scores(self, docs: np.ndarray) -> np.ndarray:
        """Keep scalar operation and phrase order so near ties sort identically."""
        np = _numpy()
        assert self.lengths is not None and self.frequencies is not None
        order = None if np.all(docs[1:] > docs[:-1]) else np.argsort(docs)
        if order is not None:
            docs = docs[order]
        lengths = self.lengths.gather(docs)
        norm = self.k1 * (1.0 - self.b + self.b * lengths / self.average)
        scores = np.zeros(len(docs), dtype=np.float64)
        for counts, idf in zip(self.frequencies, self.idf, strict=True):
            if not counts:
                continue
            postings = counts if isinstance(counts, Postings) else Postings.from_counts(counts)
            if len(postings) < len(docs):
                # Seek rare postings into the OR candidates instead of looking up
                # every candidate for each term; keep the same floating-point order.
                positions = docs.searchsorted(postings.docs).clip(max=len(docs) - 1)
                valid = (docs[positions] == postings.docs) & (postings.counts != 0)
                matched = positions[valid]
                frequency = postings.counts[valid].astype(np.float64)
            else:
                values = postings.gather(docs)
                matched = np.flatnonzero(values)
                frequency = values[matched]
            scores[matched] += idf * (frequency * (self.k1 + 1.0)) / (frequency + norm[matched])
        if order is None:
            return scores
        result = np.empty_like(scores)
        result[order] = scores
        return result

    def _packed_match_rows(
        self, clauses: list[str], params: list[Any], *, with_keys: bool
    ) -> tuple[np.ndarray, list[str]]:
        """Pack candidate ids and optional keys, avoiding per-candidate docsize decoding."""
        key_column = ", group_concat(hex(document_key), ';')" if with_keys else ""
        found = self.connection.execute(
            f"""
            SELECT count(rowid), group_concat(rowid){key_column}
            FROM chunks_fts WHERE {" AND ".join(clauses)}
            """,
            params,
        ).fetchone()
        count, packed = (int(found[0]), found[1]) if found is not None else (0, None)
        docs = _unpack_integers(packed)
        keys = (
            [bytes.fromhex(key).decode("utf-8") for key in found[2].split(";")]
            if with_keys and count
            else []
        )
        if len(docs) != count or (with_keys and len(keys) != count):
            raise ValueError("packed match rows do not cover every matching row")
        return docs, keys


def _candidate_rows(
    scorer: Bm25Scorer,
    expression: str,
    *,
    limit: int,
    document_keys: list[str] | None,
    excluded: set[int],
    doc_weights: Mapping[str, float] | None = None,
) -> list[tuple[int, float]]:
    """``(rowid, raw)`` with FTS5's sign convention (more negative is better)."""
    return [
        (rowid, -score)
        for rowid, score in scorer.ranked(
            expression,
            limit=limit,
            document_keys=document_keys,
            excluded=excluded,
            doc_weights=doc_weights,
        )
    ]


def _snippet(content: str, tokens: list[str], *, radius: int = 120) -> str:
    folded = content.casefold()
    positions = [folded.find(token.casefold()) for token in tokens]
    positions = [position for position in positions if position >= 0]
    center = min(positions) if positions else 0
    start = max(0, center - radius)
    end = min(len(content), center + radius)
    value = re.sub(r"\s+", " ", content[start:end]).strip()
    return ("…" if start else "") + value + ("…" if end < len(content) else "")


def search_database(
    db_path: Path,
    query: str,
    *,
    top_k: int,
    document_keys: list[str] | None = None,
    bm25_b: float | None = None,
    doc_weights: Mapping[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Search candidates first, then hydrate only the selected rows.

    Matching is AND first, then OR to fill ``top_k``.
    Every matching row is scored by ``Bm25Scorer`` with ``bm25_b`` (``None``
    reads ``bm25_b_from_env()``); at b=0.75 the order equals FTS5 ``bm25()``.
    ``doc_weights`` maps document_key to a score multiplier applied
    before the top-k cut; ``None`` or empty keeps the order and scores unchanged.
    """
    if not tokenize(query) or top_k <= 0:
        return []
    connection = connect_database(db_path, read_only=True)
    try:
        assert_current_schema(connection)
        return search_connection(
            connection,
            query,
            top_k=top_k,
            document_keys=document_keys,
            bm25_b=bm25_b,
            doc_weights=doc_weights,
        )
    finally:
        connection.close()


def search_connection(
    connection: sqlite3.Connection,
    query: str,
    *,
    top_k: int,
    document_keys: list[str] | None = None,
    bm25_b: float | None = None,
    doc_weights: Mapping[str, float] | None = None,
) -> list[dict[str, Any]]:
    """:func:`search_database` on an open index, which the caller closes."""
    tokens = list(dict.fromkeys(tokenize(query)))
    if not tokens or top_k <= 0:
        return []
    b = bm25_b_from_env() if bm25_b is None else float(bm25_b)
    scorer = Bm25Scorer(connection, tokens, b=b)
    candidates = _candidate_rows(
        scorer,
        fts_expression(tokens),
        limit=top_k,
        document_keys=document_keys,
        excluded=set(),
        doc_weights=doc_weights,
    )
    and_count = len(candidates)
    if len(candidates) < top_k:
        existing = {rowid for rowid, _ in candidates}
        candidates.extend(
            _candidate_rows(
                scorer,
                fts_expression(tokens, any_term=True),
                limit=top_k - len(candidates),
                document_keys=document_keys,
                excluded=existing,
                doc_weights=doc_weights,
            )
        )
    if not candidates:
        return []
    ids = [rowid for rowid, _ in candidates]
    placeholders = ",".join("?" for _ in ids)
    rows = {
        int(row[0]): row
        for row in connection.execute(
            f"""
            SELECT {_PASSAGE_COLUMNS}
            FROM chunks
            WHERE id IN ({placeholders})
            """,
            ids,
        )
    }

    results: list[dict[str, Any]] = []
    for position, (rowid, raw_score) in enumerate(candidates):
        row = rows.get(rowid)
        if row is None:
            continue
        weight = float(doc_weights.get(str(row[2]), 1.0)) if doc_weights else None
        results.append(
            {
                **_passage(row),
                "snippet": _snippet(row[9], tokens),
                "score": round(-raw_score, 6),
                # AND rows (every term matched) rank before OR-fill rows.
                "match_stage": "AND" if position < and_count else "OR",
                **(
                    {
                        # The unweighted BM25 beside the weighted score.
                        "bm25_raw": round(-raw_score / weight, 6) if weight else None,
                        "doc_weight": weight,
                    }
                    if weight is not None
                    else {}
                ),
            }
        )
    return results


_PASSAGE_COLUMNS = """id, file_name, document_key, source_digest, page, page_label, page_index,
    section, locator_kind, content, block_ids, page_source, alignment_score, alignment_method,
    reference_text"""


def _passage(row: Sequence[Any]) -> dict[str, Any]:
    """One row of ``_PASSAGE_COLUMNS`` as search results carry it."""
    try:
        block_ids = json.loads(row[10])
    except (TypeError, ValueError):
        block_ids = []
    if not isinstance(block_ids, list):
        block_ids = []
    return {
        "chunk_id": int(row[0]),
        "file_name": row[1],
        "document_key": row[2],
        "source_digest": row[3],
        "page": row[4],
        "page_label": row[5],
        "page_index": row[6],
        "section": row[7],
        "locator_kind": row[8],
        "content": row[9],
        "block_ids": [str(block_id) for block_id in block_ids],
        "page_source": row[11],
        "alignment_score": row[12],
        "alignment_method": row[13],
        "reference_text": row[14],
    }
