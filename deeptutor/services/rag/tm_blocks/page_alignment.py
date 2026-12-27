"""Text-layer page alignment for section-located Markdown documents."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
from typing import Any, Iterable, Mapping
import unicodedata

from .adapters import AdapterSource, MarkdownBlockAdapter
from .chunker import TmBlocksChunker
from .page_text import PageText, PageTextBuilder
from .search_view import SearchViewBuilder


class PageAlignmentError(ValueError):
    """The explicit alignment pair or source PDF is not usable."""


@dataclass(frozen=True, slots=True)
class PageAlignmentPair:
    """One explicit Markdown/PDF pair keyed by complete content hashes."""

    markdown_sha256: str
    pdf_sha256: str
    pdf_file_name: str
    pdf_document_key: str | None = None

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> PageAlignmentPair:
        """Build and validate one manifest entry."""
        markdown_hash = str(value.get("markdown_sha256") or "")
        pdf_hash = str(value.get("pdf_sha256") or "")
        pdf_file_name = str(value.get("pdf_file_name") or "")
        if not re.fullmatch(r"[0-9a-f]{64}", markdown_hash):
            raise PageAlignmentError("Pair markdown_sha256 must be a full sha256")
        if not re.fullmatch(r"[0-9a-f]{64}", pdf_hash):
            raise PageAlignmentError("Pair pdf_sha256 must be a full sha256")
        if not pdf_file_name or Path(pdf_file_name).name != pdf_file_name:
            raise PageAlignmentError("Pair pdf_file_name must be one explicit file name")
        return cls(
            markdown_sha256=markdown_hash,
            pdf_sha256=pdf_hash,
            pdf_file_name=pdf_file_name,
            pdf_document_key=(
                str(value["pdf_document_key"])
                if value.get("pdf_document_key") is not None
                else None
            ),
        )

    @staticmethod
    def file_sha256(path: Path) -> str:
        """Return the complete sha256 of one file."""
        digest = hashlib.sha256()
        with Path(path).open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()

    def resolve_pdf(
        self,
        kb_dir: Path,
        source_dir: Path | None = None,
    ) -> Path | None:
        """Find the PDF by hash only under KB raw or an explicit source dir."""
        raw_dir = Path(kb_dir) if Path(kb_dir).name == "raw" else Path(kb_dir) / "raw"
        return self.locate(
            kb_raw_dir=raw_dir,
            sha256=self.pdf_sha256,
            source_dir=source_dir,
        )

    @classmethod
    def locate(
        cls,
        *,
        kb_raw_dir: Path,
        sha256: str,
        source_dir: Path | None = None,
    ) -> Path | None:
        """Locate one file by complete sha256 in the permitted directories."""
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            return None
        directories: list[Path] = []
        for directory in (Path(kb_raw_dir), source_dir):
            if directory is None or directory in directories:
                continue
            directories.append(Path(directory))
        for directory in directories:
            try:
                candidates = sorted(
                    path
                    for path in directory.rglob("*")
                    if path.is_file()
                    and path.suffix.lower() == ".pdf"
                    and not any(part.startswith(".") for part in path.relative_to(directory).parts)
                )
            except OSError:
                continue
            for candidate in candidates:
                try:
                    if cls.file_sha256(candidate) == sha256:
                        return candidate
                except OSError:
                    continue
        return None


class PageAlignmentManifest:
    """Load explicit page-alignment pairs without filename similarity guessing."""

    FILE_NAME = "page_alignment_pairs.json"

    def __init__(self, pairs: Iterable[PageAlignmentPair] = ()) -> None:
        self.pairs = tuple(pairs)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> PageAlignmentManifest:
        """Validate a manifest payload."""
        if value.get("schema_version", 1) != 1:
            raise PageAlignmentError("Unsupported alignment manifest schema_version")
        raw_pairs = value.get("pairs")
        if not isinstance(raw_pairs, list):
            raise PageAlignmentError("Alignment manifest requires a pairs list")
        pairs: list[PageAlignmentPair] = []
        for item in raw_pairs:
            if not isinstance(item, Mapping):
                raise PageAlignmentError("Alignment manifest pairs must be objects")
            pairs.append(PageAlignmentPair.from_mapping(item))
        return cls(pairs)

    @classmethod
    def from_file(cls, path: Path) -> PageAlignmentManifest:
        """Read one explicit JSON manifest."""
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PageAlignmentError(f"Could not read alignment manifest: {exc}") from exc
        if not isinstance(payload, Mapping):
            raise PageAlignmentError("Alignment manifest must be a JSON object")
        return cls.from_mapping(payload)

    @classmethod
    def configured(
        cls,
        *,
        manifest: PageAlignmentManifest | str | Path | None = None,
        kb_dir: Path | None = None,
    ) -> PageAlignmentManifest:
        """Load an injected manifest, else the library's own; without either no pair matches."""
        if isinstance(manifest, cls):
            return manifest
        if manifest is not None:
            return cls.from_file(Path(manifest))
        if kb_dir is not None:
            local = Path(kb_dir) / cls.FILE_NAME
            if local.is_file():
                return cls.from_file(local)
        return cls()

    def match(
        self,
        markdown_sha256: str,
        kb_dir: Path,
        source_dir: Path | None = None,
    ) -> tuple[PageAlignmentPair, Path] | None:
        """Return the explicitly matching pair and verified PDF path."""
        for pair in self.pairs:
            if pair.markdown_sha256 != markdown_sha256:
                continue
            pdf_path = pair.resolve_pdf(Path(kb_dir), source_dir=source_dir)
            if pdf_path is not None:
                return pair, pdf_path
            raise PageAlignmentError(
                f"Aligned PDF {pair.pdf_sha256} not found in KB raw "
                "or the configured source directory"
            )
        return None


@dataclass(frozen=True, slots=True)
class PdfPageText:
    """One physical PDF page after text extraction and furniture removal."""

    page_index: int
    page_label: str
    text: str


class PdfReadingOrderExtractor:
    """Extract body text from PDF text blocks while excluding page furniture."""

    TOP_MARGIN = 0.085
    BOTTOM_MARGIN = 0.085

    @staticmethod
    def _toc_text(value: str) -> str:
        text, leaders = re.subn(r"(?:\s*\.\s*){3,}", " ", value)
        if leaders:
            text = re.sub(r"\s+\d+\s*$", " ", text)
        return text

    def extract(self, path: Path) -> list[PdfPageText]:
        """Return pages in physical order with stable page labels."""
        from deeptutor.utils import pdf_backend

        values: list[PdfPageText] = []
        try:
            facts, text_blocks = pdf_backend.page_layout_facts(path, text_mode="blocks")
        except pdf_backend.EncryptedPDFError as exc:
            raise PageAlignmentError("Password protected PDFs cannot be aligned") from exc
        for page_index, (label, size, _visuals) in enumerate(facts):
            height = float(size[1])
            blocks = []
            for block in text_blocks[page_index]:
                if len(block) < 5:
                    continue
                y0, y1 = float(block[1]), float(block[3])
                if y1 <= height * self.TOP_MARGIN or y0 >= height * (1.0 - self.BOTTOM_MARGIN):
                    continue
                text = self._toc_text(str(block[4]))
                if text.strip():
                    blocks.append(text)
            values.append(
                PdfPageText(
                    page_index=page_index,
                    page_label=label or str(page_index + 1),
                    text="\n".join(blocks),
                )
            )
        return values


class AlignmentTextNormalizer:
    """Canonicalize Markdown/LaTeX and PDF text into comparable word tokens."""

    _GREEK = {
        chr(0x03B1 + index): name
        for index, name in enumerate(
            (
                "alpha beta gamma delta epsilon zeta eta theta iota kappa "
                "lambda mu nu xi omicron pi rho sigma tau upsilon phi chi psi omega"
            ).split()
        )
    }
    _GREEK.update(
        {
            "Γ": "Gamma",
            "Δ": "Delta",
            "Θ": "Theta",
            "Λ": "Lambda",
            "Ξ": "Xi",
            "Π": "Pi",
            "Σ": "sum",
            "Υ": "Upsilon",
            "Φ": "Phi",
            "Ψ": "Psi",
            "Ω": "Omega",
        }
    )
    _SYMBOLS = {
        "≤": "le",
        "≥": "ge",
        "≠": "ne",
        "∈": "in",
        "∉": "notin",
        "⊂": "subset",
        "⊃": "supset",
        "⊆": "subseteq",
        "⊇": "supseteq",
        "∞": "infinity",
        "∑": "sum",
        "∏": "prod",
        "∂": "partial",
        "∇": "nabla",
        "∧": "wedge",
        "∨": "vee",
        "∆": "Delta",
        "∫": "integral",
        "√": "sqrt",
        "→": "to",
        "↦": "mapsto",
        "∩": "cap",
        "∪": "cup",
        "−": "-",
        "∗": "*",
        "·": "cdot",
        "×": "times",
        "′": "'",
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
    }
    _COMMAND_SYNONYMS = {
        "rightarrow": "to",
        "longrightarrow": "to",
        "leftarrow": "from",
        "longleftarrow": "from",
        "leftrightarrow": "iff",
        "iff": "iff",
        "leq": "le",
        "leqslant": "le",
        "geq": "ge",
        "geqslant": "ge",
        "neq": "ne",
        "infty": "infinity",
        "varepsilon": "epsilon",
        "varphi": "phi",
        "varrho": "rho",
        "varsigma": "sigma",
        "vartheta": "theta",
        "varpi": "pi",
        "int": "integral",
        "cdots": "dots",
        "ldots": "dots",
        "dots": "dots",
        "mid": "given",
        "setminus": "minus",
        "prime": "prime",
        "bar": "bar",
        "overline": "bar",
        "bold": "bold",
        "text": "",
        "mbox": "",
    }
    _LETTER_DIGIT = re.compile(r"(?<=[a-z])(?=[0-9])|(?<=[0-9])(?=[a-z])")
    _NON_TOKEN = re.compile(r"[^a-z0-9]+")
    _HYPHEN_BREAK = re.compile(r"(?<=\w)-\s*\n\s*(?=[a-z])")

    def __init__(self, search_view: SearchViewBuilder | None = None) -> None:
        self.search_view = search_view or SearchViewBuilder()

    def normalize(self, value: str) -> str:
        """Return a lexical text projection used only for alignment."""
        text = unicodedata.normalize("NFKC", str(value or ""))
        text = self._HYPHEN_BREAK.sub("", text)
        text = self.search_view.build(text)
        text = unicodedata.normalize("NFKC", text)
        text = "".join(self._GREEK.get(character, character) for character in text)
        for source, replacement in self._SYMBOLS.items():
            text = text.replace(source, f" {replacement} ")
        text = text.casefold()
        text = re.sub(
            r"\b(?:" + "|".join(sorted(self._COMMAND_SYNONYMS, key=len, reverse=True)) + r")\b",
            lambda match: self._COMMAND_SYNONYMS[match.group(0)],
            text,
        )
        text = self._LETTER_DIGIT.sub(" ", text)
        text = self._NON_TOKEN.sub(" ", text)
        return re.sub(r"\s+", " ", text).strip()

    def tokens(self, value: str) -> list[str]:
        """Return normalized tokens in reading order."""
        normalized = self.normalize(value)
        return normalized.split() if normalized else []


class PdfNgramIndex:
    """Store rare 3- and 5-token PDF anchors and page token statistics."""

    SIZES = (5, 3)
    MAX_OCCURRENCES = 3

    def __init__(
        self,
        pages: list[PdfPageText],
        normalizer: AlignmentTextNormalizer,
    ) -> None:
        self.pages = pages
        self.normalizer = normalizer
        self.page_tokens: list[Counter[str]] = []
        self.page_token_positions: list[list[int]] = []
        flat: list[str] = []
        flat_pages: list[int] = []
        for page in pages:
            tokens = normalizer.tokens(page.text)
            self.page_tokens.append(Counter(tokens))
            positions = list(range(len(flat), len(flat) + len(tokens)))
            self.page_token_positions.append(positions)
            flat.extend(tokens)
            flat_pages.extend([page.page_index] * len(tokens))
        self.flat_tokens = flat
        self.flat_pages = flat_pages
        self.token_positions: dict[str, list[int]] = defaultdict(list)
        for position, token in enumerate(flat):
            self.token_positions[token].append(position)
        self.page_count = len(pages)
        page_frequency = Counter(token for page in self.page_tokens for token in page)
        self.idf = {
            token: math.log((self.page_count + 1) / (count + 1)) + 1.0
            for token, count in page_frequency.items()
        }
        self.ngrams: dict[int, dict[tuple[str, ...], list[tuple[int, int]]]] = {}
        for size in self.SIZES:
            positions: dict[
                tuple[str, ...],
                list[tuple[int, int]],
            ] = defaultdict(list)
            for index in range(max(0, len(flat) - size + 1)):
                value = tuple(flat[index : index + size])
                positions[value].append((flat_pages[index], index))
            self.ngrams[size] = dict(positions)

    def lookup(self, size: int, value: tuple[str, ...]) -> list[tuple[int, int]]:
        """Return direct PDF positions for one exact n-gram."""
        return self.ngrams[size].get(value, [])

    def lookup_sequence(self, value: tuple[str, ...]) -> list[tuple[int, int]]:
        """Return direct PDF positions for one short exact token sequence."""
        if not value:
            return []
        if len(value) in self.ngrams:
            return self.lookup(len(value), value)
        positions: list[tuple[int, int]] = []
        size = len(value)
        for start in self.token_positions.get(value[0], []):
            if tuple(self.flat_tokens[start : start + size]) == value:
                positions.append((self.flat_pages[start], start))
        return positions

    def page_local_position(self, page_index: int, position: int) -> int:
        """Return a flat token position's offset within one page."""
        if not 0 <= page_index < len(self.page_token_positions):
            return position
        positions = self.page_token_positions[page_index]
        if not positions:
            return position
        return max(0, position - positions[0])

    def midpoint_page(self, tokens: list[str]) -> int | None:
        """Return the PDF page containing the direct match midpoint."""
        if not tokens or not self.flat_pages:
            return None
        exact = self.lookup_sequence(tuple(tokens))
        if 1 <= len(exact) <= 12:
            _page, position = exact[0]
            midpoint = position + len(tokens) // 2
            if 0 <= midpoint < len(self.flat_pages):
                return int(self.flat_pages[midpoint])
        offset_weights: Counter[int] = Counter()
        for size in self.SIZES:
            seen: set[tuple[str, ...]] = set()
            for start in range(max(0, len(tokens) - size + 1)):
                value = tuple(tokens[start : start + size])
                if value in seen:
                    continue
                seen.add(value)
                positions = self.lookup(size, value)
                if not positions or len(positions) > self.MAX_OCCURRENCES:
                    continue
                token_weight = sum(self.idf.get(token, 5.0) for token in value)
                per_offset = Counter(position - start for _page, position in positions)
                for offset, occurrences in per_offset.items():
                    offset_weights[offset] += size * token_weight * occurrences / len(positions)
        if not offset_weights:
            return None
        offset = max(offset_weights, key=lambda value: offset_weights[value])
        midpoint = offset + len(tokens) // 2
        if not 0 <= midpoint < len(self.flat_pages):
            return None
        return int(self.flat_pages[midpoint])

    def bag_coverage(self, page_index: int, counts: Counter[str]) -> float:
        """Return the IDF-weighted fraction covered by one PDF page."""
        total = sum(self.idf.get(token, 5.0) * count for token, count in counts.items())
        if total <= 0:
            return 0.0
        page = self.page_tokens[page_index]
        matched = sum(
            min(count, page.get(token, 0)) * self.idf.get(token, 5.0)
            for token, count in counts.items()
        )
        return matched / total

    def matched_tokens(self, page_index: int, counts: Counter[str]) -> int:
        """Count directly present token occurrences on one page."""
        page = self.page_tokens[page_index]
        return sum(min(count, page.get(token, 0)) for token, count in counts.items())


@dataclass(frozen=True, slots=True)
class ChunkPageEvidence:
    """Direct page evidence for one production chunk."""

    page_index: int
    score: float
    anchor_count: int
    matched_tokens: int


@dataclass(frozen=True, slots=True)
class ChunkPageLocator:
    """The aligned physical page of one chunk."""

    page_index: int
    page_label: str
    score: float
    method: str = "text_alignment"

    def chunk_fields(self) -> dict[str, Any]:
        """Return locator columns suitable for one FTS chunk row."""
        return {
            "page_index": self.page_index,
            "page": self.page_index + 1,
            "page_label": self.page_label,
            "page_source": "aligned",
            "alignment_score": round(float(self.score), 6),
            "alignment_method": self.method,
        }

    def report_fields(self) -> dict[str, Any]:
        """Return the frozen alignment-report field subset."""
        return {
            "page_index": self.page_index,
            "page_label": self.page_label,
            "score": round(float(self.score), 6),
        }


class ChunkPageScorer:
    """Score direct rare-anchor and bag evidence for one chunk."""

    CANDIDATE_LIMIT = 12
    MIN_SCORE = 0.30
    MIN_GENERAL_MATCHES = 8
    MIN_FORMULA_SCORE = 0.30
    _STOP = frozenset(
        "the of and to in a is that for on with as by be this are from it at "
        "an or if then which we can not".split()
    )

    def __init__(self, index: PdfNgramIndex) -> None:
        self.index = index

    @classmethod
    def _strong(cls, value: tuple[str, ...]) -> bool:
        return any(
            token.isdigit() or (len(token) >= 4 and token not in cls._STOP) for token in value
        )

    def score(self, tokens: list[str]) -> list[ChunkPageEvidence]:
        """Return direct page candidates ordered by evidence strength."""
        if not tokens:
            return []
        counts = Counter(tokens)
        votes: Counter[int] = Counter()
        anchors = 0
        chapter_key: tuple[str, ...] | None = None
        if len(tokens) == 1 and tokens[0].isdigit():
            chapter_key = ("chapter", tokens[0])
        elif tokens[:1] == ["chapter"] and len(tokens) <= 16:
            chapter_key = tuple(token for token in tokens if not token.isdigit())
        if chapter_key is not None:
            chapter_positions = self.index.lookup_sequence(chapter_key)
            if 1 <= len(chapter_positions) <= 12:
                chapter_pages: Counter[int] = Counter()
                for page, position in chapter_positions:
                    chapter_pages[page] += (
                        1000.0 if self.index.page_local_position(page, position) < 8 else 1.0
                    )
                for page_index, occurrences in chapter_pages.items():
                    votes[page_index] += 1000.0 * occurrences / len(chapter_positions)
                anchors += 1
        for size in self.index.SIZES:
            seen: set[tuple[str, ...]] = set()
            for start in range(max(0, len(tokens) - size + 1)):
                value = tuple(tokens[start : start + size])
                if value in seen or not self._strong(value):
                    continue
                seen.add(value)
                positions = self.index.lookup(size, value)
                if not positions or len(positions) > self.index.MAX_OCCURRENCES:
                    continue
                token_weight = sum(self.index.idf.get(token, 5.0) for token in value)
                per_page = Counter(page for page, _position in positions)
                for page_index, occurrences in per_page.items():
                    votes[page_index] += size * token_weight * occurrences / len(positions)
                anchors += 1
        if len(tokens) <= 16:
            exact_positions = self.index.lookup_sequence(tuple(tokens))
            if 1 <= len(exact_positions) <= 12:
                exact_pages = Counter(page for page, _position in exact_positions)
                for page_index, occurrences in exact_pages.items():
                    votes[page_index] += 1000.0 * occurrences / len(exact_positions)
                anchors += 1
        if not votes:
            return []
        total_vote = sum(votes.values())
        candidates: list[ChunkPageEvidence] = []
        for page_index, vote in votes.most_common(self.CANDIDATE_LIMIT):
            bag = self.index.bag_coverage(page_index, counts)
            matched = self.index.matched_tokens(page_index, counts)
            vote_share = vote / total_vote if total_vote else 0.0
            anchor_share = min(1.0, anchors / max(1, len(tokens) // 5))
            score = 0.55 * bag + 0.30 * vote_share + 0.15 * anchor_share
            candidates.append(
                ChunkPageEvidence(
                    page_index=page_index,
                    score=score,
                    anchor_count=anchors,
                    matched_tokens=matched,
                )
            )
        formula_like = len(tokens) <= 8
        accepted = [
            evidence
            for evidence in candidates
            if evidence.score >= self.MIN_SCORE
            and (
                (formula_like and evidence.score >= self.MIN_FORMULA_SCORE)
                or evidence.matched_tokens >= self.MIN_GENERAL_MATCHES
            )
        ]
        accepted.sort(key=lambda item: (-item.score, item.page_index))
        return accepted


class ChunkPageCandidatePolicy:
    """Apply one ambiguity and cross-page midpoint policy to every path."""

    AMBIGUITY_RATIO = 0.85

    @staticmethod
    def deduplicate(
        candidates: list[ChunkPageEvidence],
    ) -> list[ChunkPageEvidence]:
        """Keep the strongest evidence for each physical page."""
        if not candidates:
            return []
        by_page: dict[int, ChunkPageEvidence] = {}
        for evidence in candidates:
            existing = by_page.get(evidence.page_index)
            if existing is None or (
                evidence.score,
                evidence.matched_tokens,
            ) > (
                existing.score,
                existing.matched_tokens,
            ):
                by_page[evidence.page_index] = evidence
        ordered = sorted(
            by_page.values(),
            key=lambda item: (-item.score, item.page_index),
        )
        return ordered

    @classmethod
    def is_ambiguous(
        cls,
        candidates: list[ChunkPageEvidence],
    ) -> bool:
        """Apply the frozen non-adjacent-page ambiguity rule."""
        if len(candidates) > 1:
            top, second = candidates[:2]
            if (
                abs(top.page_index - second.page_index) > 1
                and second.score >= top.score * cls.AMBIGUITY_RATIO
            ):
                return True
        return False

    @staticmethod
    def in_context(
        candidates: list[ChunkPageEvidence],
        *,
        lower_page: int | None,
        upper_page: int | None,
    ) -> list[ChunkPageEvidence]:
        """Remove candidates outside already-determined neighbor bounds."""
        return [
            evidence
            for evidence in candidates
            if (lower_page is None or evidence.page_index >= lower_page)
            and (upper_page is None or evidence.page_index <= upper_page)
        ]

    @classmethod
    def baseline(
        cls,
        index: PdfNgramIndex,
        tokens: list[str],
        candidates: list[ChunkPageEvidence],
    ) -> list[ChunkPageEvidence]:
        """Return unambiguous candidates used only to anchor neighbors."""
        ordered = cls.deduplicate(candidates)
        if cls.is_ambiguous(ordered):
            return []
        return cls.prefer_midpoint(index, tokens, ordered)

    @classmethod
    def finalize(
        cls,
        index: PdfNgramIndex,
        tokens: list[str],
        candidates: list[ChunkPageEvidence],
        *,
        lower_page: int | None = None,
        upper_page: int | None = None,
    ) -> list[ChunkPageEvidence]:
        """Apply context exclusions, ambiguity, then midpoint selection."""
        ordered = cls.in_context(
            cls.deduplicate(candidates),
            lower_page=lower_page,
            upper_page=upper_page,
        )
        if cls.is_ambiguous(ordered):
            return []
        return cls.prefer_midpoint(index, tokens, ordered)

    @staticmethod
    def prefer_midpoint(
        index: PdfNgramIndex,
        tokens: list[str],
        ordered: list[ChunkPageEvidence],
    ) -> list[ChunkPageEvidence]:
        """Collapse an unambiguous span to its midpoint page."""
        if not ordered:
            return []
        midpoint_page = index.midpoint_page(tokens)
        if midpoint_page is not None:
            midpoint = next(
                (evidence for evidence in ordered if evidence.page_index == midpoint_page),
                None,
            )
            if midpoint is not None:
                return [midpoint]
        return ordered


@dataclass(frozen=True, slots=True)
class _AlignmentNode:
    chunk_index: int
    evidence: ChunkPageEvidence
    previous: _AlignmentNode | None


@dataclass(frozen=True, slots=True)
class _AlignmentState:
    last_page: int
    total_score: float
    aligned_count: int
    node: _AlignmentNode | None


class MonotonicPageSelector:
    """Select a maximum-evidence nondecreasing page sequence."""

    @staticmethod
    def select(
        candidates: list[list[ChunkPageEvidence]],
    ) -> list[ChunkPageEvidence | None]:
        """Choose only directly evidenced pages and leave conflicts null."""
        states: dict[int, _AlignmentState] = {-1: _AlignmentState(-1, 0.0, 0, None)}
        for chunk_index, evidence_values in enumerate(candidates):
            previous_states = tuple(states.values())
            for evidence in evidence_values:
                for state in previous_states:
                    if evidence.page_index < state.last_page:
                        continue
                    candidate_state = _AlignmentState(
                        last_page=evidence.page_index,
                        total_score=state.total_score + evidence.score,
                        aligned_count=state.aligned_count + 1,
                        node=_AlignmentNode(
                            chunk_index=chunk_index,
                            evidence=evidence,
                            previous=state.node,
                        ),
                    )
                    existing = states.get(evidence.page_index)
                    if existing is None or (
                        candidate_state.total_score,
                        candidate_state.aligned_count,
                    ) > (existing.total_score, existing.aligned_count):
                        states[evidence.page_index] = candidate_state
        best = max(
            states.values(),
            key=lambda state: (state.total_score, state.aligned_count),
        )
        selected: list[ChunkPageEvidence | None] = [None] * len(candidates)
        node = best.node
        while node is not None:
            selected[node.chunk_index] = node.evidence
            node = node.previous
        return selected


@dataclass(frozen=True, slots=True)
class MarkdownChunkRecord:
    """One production chunk plus its pre-alignment identity."""

    page_index: int
    content: str
    chunk_key: str
    tokens: tuple[str, ...]


class AlignmentChunkKey:
    """Compute the chunk identity before page alignment."""

    @staticmethod
    def of(metadata: Mapping[str, Any], content: str) -> str:
        """Return document|locator|page-slot|section|sha256-prefix."""
        page_index = metadata.get("page_index")
        page_slot = "" if page_index is None else str(page_index)
        section = str(metadata.get("section") or "")
        digest = hashlib.sha256(str(content).encode("utf-8", "replace")).hexdigest()
        return "|".join(
            (
                str(metadata.get("document_key") or ""),
                str(metadata.get("locator_kind") or "section"),
                page_slot,
                section,
                digest[:16],
            )
        )


class MarkdownChunkInventory:
    """Build the exact production chunk inventory from PageText values."""

    def __init__(
        self,
        chunker: TmBlocksChunker | None = None,
        normalizer: AlignmentTextNormalizer | None = None,
    ) -> None:
        self.chunker = chunker or TmBlocksChunker()
        self.normalizer = normalizer or AlignmentTextNormalizer()

    def build(self, pages: Iterable[PageText]) -> list[MarkdownChunkRecord]:
        """Return every production chunk in Markdown order."""
        records: list[MarkdownChunkRecord] = []
        for page in pages:
            metadata = dict(page.metadata)
            if metadata.get("locator_kind") != "section":
                continue
            for content, _block_ids in self.chunker.chunks(page):
                records.append(
                    MarkdownChunkRecord(
                        page_index=page.page_index,
                        content=content,
                        chunk_key=AlignmentChunkKey.of(metadata, content),
                        tokens=tuple(self.normalizer.tokens(content)),
                    )
                )
        return records


class MarkdownPageAligner:
    """Align a production Markdown chunk inventory to explicit PDF pages."""

    version = "text_alignment_v1"

    @staticmethod
    def chunk_signature() -> str:
        """Return the cache signature derived from the active chunk config."""
        from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

        return f"{storage.CHUNK_SIZE}_{storage.CHUNK_OVERLAP}_v1"

    def __init__(
        self,
        *,
        extractor: PdfReadingOrderExtractor | None = None,
        normalizer: AlignmentTextNormalizer | None = None,
        inventory: MarkdownChunkInventory | None = None,
    ) -> None:
        self.extractor = extractor or PdfReadingOrderExtractor()
        self.normalizer = normalizer or AlignmentTextNormalizer()
        self.inventory = inventory or MarkdownChunkInventory(normalizer=self.normalizer)

    @staticmethod
    def build_pages(
        markdown_path: Path,
        markdown: str,
        document_key: str,
    ) -> list[PageText]:
        """Build section pages through the production Markdown adapter path."""
        source = AdapterSource(
            path=markdown_path,
            kb_dir=markdown_path.parent,
            document_key=document_key,
            source_digest=PageAlignmentPair.file_sha256(markdown_path),
            parsed=SimpleNamespace(
                markdown=markdown,
                parser_signature="",
                engine="markdown",
            ),
        )
        document = MarkdownBlockAdapter().convert(source)
        return PageTextBuilder(markdown_path, document_key=document_key).build(document)

    def align(
        self,
        *,
        markdown_path: Path,
        pdf_path: Path,
        pages: list[PageText],
    ) -> dict[int, dict[str, ChunkPageLocator]]:
        """Return locators keyed by synthetic section page and chunk key."""
        pdf_pages = self.extractor.extract(pdf_path)
        records = self.inventory.build(pages)
        selected, pdf_pages = self.select_evidence(records, pdf_pages)
        by_page: dict[int, dict[str, ChunkPageLocator]] = defaultdict(dict)
        labels = {page.page_index: page.page_label for page in pdf_pages}
        for record, evidence in zip(records, selected, strict=True):
            if evidence is None:
                continue
            locator = ChunkPageLocator(
                page_index=evidence.page_index,
                page_label=labels[evidence.page_index],
                score=evidence.score,
            )
            by_page[record.page_index][record.chunk_key] = locator
        return dict(by_page)

    def select_evidence(
        self,
        records: list[MarkdownChunkRecord],
        pdf_pages: list[PdfPageText],
    ) -> tuple[list[ChunkPageEvidence | None], list[PdfPageText]]:
        """Select final evidence after direct local-window refinement."""
        index = PdfNgramIndex(pdf_pages, self.normalizer)
        scorer = ChunkPageScorer(index)
        scored = [scorer.score(list(record.tokens)) for record in records]
        baseline_candidates = [
            ChunkPageCandidatePolicy.baseline(
                index,
                list(record.tokens),
                candidates,
            )
            for record, candidates in zip(records, scored, strict=True)
        ]
        baseline = MonotonicPageSelector.select(baseline_candidates)
        contextual = self._contextualize(
            index,
            records,
            scored,
            baseline,
        )
        selected = MonotonicPageSelector.select(contextual)
        refined = self._refine_local_window(index, records, selected, contextual)
        refined = self._contextualize(
            index,
            records,
            refined,
            selected,
        )
        selected = MonotonicPageSelector.select(refined)
        return selected, pdf_pages

    @staticmethod
    def _contextualize(
        index: PdfNgramIndex,
        records: list[MarkdownChunkRecord],
        candidates: list[list[ChunkPageEvidence]],
        neighbors: list[ChunkPageEvidence | None],
    ) -> list[list[ChunkPageEvidence]]:
        """Filter ambiguity candidates using already-determined neighbors."""
        normalized: list[list[ChunkPageEvidence]] = []
        for chunk_index, (record, values) in enumerate(zip(records, candidates, strict=True)):
            previous_page = next(
                (
                    neighbors[position].page_index
                    for position in range(chunk_index - 1, -1, -1)
                    if neighbors[position] is not None
                ),
                None,
            )
            next_page = next(
                (
                    neighbors[position].page_index
                    for position in range(chunk_index + 1, len(neighbors))
                    if neighbors[position] is not None
                ),
                None,
            )
            normalized.append(
                ChunkPageCandidatePolicy.finalize(
                    index,
                    list(record.tokens),
                    values,
                    lower_page=previous_page,
                    upper_page=next_page,
                )
            )
        return normalized

    @staticmethod
    def _refine_local_window(
        index: PdfNgramIndex,
        records: list[MarkdownChunkRecord],
        selected: list[ChunkPageEvidence | None],
        candidates: list[list[ChunkPageEvidence]],
    ) -> list[list[ChunkPageEvidence]]:
        """Add direct bag evidence inside the nearest monotonic page window."""
        aligned_indexes = [position for position, value in enumerate(selected) if value is not None]
        refined = [list(values) for values in candidates]
        for chunk_index, evidence in enumerate(selected):
            if evidence is not None or len(records[chunk_index].tokens) < 5:
                continue
            previous_page = next(
                (
                    selected[position].page_index
                    for position in reversed(aligned_indexes)
                    if position < chunk_index and selected[position] is not None
                ),
                None,
            )
            next_page = next(
                (
                    selected[position].page_index
                    for position in aligned_indexes
                    if position > chunk_index and selected[position] is not None
                ),
                None,
            )
            if previous_page is None or next_page is None:
                continue
            counts = Counter(records[chunk_index].tokens)
            local: list[ChunkPageEvidence] = []
            for page_index in range(
                max(0, previous_page - 1),
                min(index.page_count, next_page + 2),
            ):
                matched = index.matched_tokens(page_index, counts)
                bag = index.bag_coverage(page_index, counts)
                if matched >= 5 and bag >= 0.35:
                    local.append(
                        ChunkPageEvidence(
                            page_index=page_index,
                            score=bag,
                            anchor_count=0,
                            matched_tokens=matched,
                        )
                    )
            local.sort(key=lambda item: (-item.score, item.page_index))
            refined[chunk_index].extend(local[:3])
        return refined


class PageAlignmentCache:
    """Atomic sidecar cache for versioned Markdown page alignments."""

    def __init__(self, cache_root: Path) -> None:
        self.cache_root = Path(cache_root)

    @staticmethod
    def pdf_engine_version() -> str:
        """Return the PDFium engine identity used for text extraction."""
        from deeptutor.utils import pdf_backend

        return pdf_backend.engine_identity()

    def path(
        self,
        markdown_sha256: str,
        pdf_sha256: str,
        *,
        markdown_adapter_version: str = MarkdownBlockAdapter.version,
        aligner_version: str = MarkdownPageAligner.version,
        chunk_signature: str | None = None,
        search_view_version: str = SearchViewBuilder.version,
        pdf_engine_version: str | None = None,
    ) -> Path:
        """Return the complete cache key path."""
        chunk_signature = chunk_signature or MarkdownPageAligner.chunk_signature()
        pdf_engine_version = pdf_engine_version or self.pdf_engine_version()
        return (
            self.cache_root
            / "tm_blocks"
            / markdown_sha256
            / "alignments"
            / aligner_version
            / pdf_sha256
            / search_view_version
            / pdf_engine_version
            / f"{markdown_adapter_version}__{chunk_signature}.json"
        )

    def load(
        self,
        markdown_sha256: str,
        pdf_sha256: str,
        *,
        document_key: str,
    ) -> dict[int, dict[str, ChunkPageLocator]] | None:
        """Load a complete cache entry or return a miss."""
        target = self.path(markdown_sha256, pdf_sha256)
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(payload, Mapping):
                return None
            if (
                payload.get("schema_version") != 1
                or payload.get("markdown_sha256") != markdown_sha256
                or payload.get("pdf_sha256") != pdf_sha256
                or payload.get("document_key") != document_key
                or payload.get("markdown_adapter_version") != MarkdownBlockAdapter.version
                or payload.get("aligner_version") != MarkdownPageAligner.version
                or payload.get("chunk_signature") != MarkdownPageAligner.chunk_signature()
                or payload.get("search_view_version") != SearchViewBuilder.version
                or payload.get("pdf_engine_version") != self.pdf_engine_version()
            ):
                return None
            raw_pages = payload.get("pages")
            if not isinstance(raw_pages, dict):
                return None
            result: dict[int, dict[str, ChunkPageLocator]] = {}
            for raw_page, raw_records in raw_pages.items():
                if not isinstance(raw_records, dict):
                    continue
                page_index = int(raw_page)
                result[page_index] = {}
                for chunk_key, raw in raw_records.items():
                    if not isinstance(raw, dict):
                        continue
                    page = raw.get("page_index")
                    score = raw.get("score")
                    label = raw.get("page_label")
                    if (
                        type(page) is not int
                        or page < 0
                        or not isinstance(label, str)
                        or not isinstance(score, (int, float))
                    ):
                        continue
                    result[page_index][str(chunk_key)] = ChunkPageLocator(
                        page_index=page,
                        page_label=label,
                        score=float(score),
                    )
            return result
        except (OSError, TypeError, ValueError):
            return None

    def store(
        self,
        markdown_sha256: str,
        pdf_sha256: str,
        document_key: str,
        alignments: dict[int, dict[str, ChunkPageLocator]],
    ) -> Path:
        """Atomically store a complete alignment sidecar."""
        target = self.path(markdown_sha256, pdf_sha256)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 1,
            "markdown_sha256": markdown_sha256,
            "pdf_sha256": pdf_sha256,
            "document_key": document_key,
            "markdown_adapter_version": MarkdownBlockAdapter.version,
            "aligner_version": MarkdownPageAligner.version,
            "chunk_signature": MarkdownPageAligner.chunk_signature(),
            "search_view_version": SearchViewBuilder.version,
            "pdf_engine_version": self.pdf_engine_version(),
            "pages": {
                str(page_index): {
                    chunk_key: {
                        "page_index": locator.page_index,
                        "page_label": locator.page_label,
                        "score": round(float(locator.score), 6),
                    }
                    for chunk_key, locator in records.items()
                }
                for page_index, records in alignments.items()
            },
        }
        temporary: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary = handle.name
                handle.write(
                    json.dumps(
                        payload,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
            temporary = None
            return target
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)


class PageAlignmentResolver:
    """Apply explicit pairings and cached alignment records to PageText values."""

    def __init__(
        self,
        *,
        cache_root: Path,
        manifest: PageAlignmentManifest | str | Path | None = None,
        source_dir: str | Path | None = None,
    ) -> None:
        self.cache_root = Path(cache_root)
        self.manifest_value = manifest
        self.source_dir = Path(source_dir) if source_dir else None
        self.aligner = MarkdownPageAligner()

    def resolve(
        self,
        markdown_path: Path,
        kb_dir: Path,
        pages: list[PageText],
    ) -> list[PageText]:
        """Return pages with per-chunk locators when an explicit pair matches."""
        markdown_sha256 = PageAlignmentPair.file_sha256(markdown_path)
        manifest = PageAlignmentManifest.configured(
            manifest=self.manifest_value,
            kb_dir=kb_dir,
        )
        matched = manifest.match(
            markdown_sha256,
            kb_dir,
            source_dir=self.source_dir,
        )
        if matched is None:
            return pages
        pair, pdf_path = matched
        document_key = str(
            (pages[0].metadata if pages else {}).get("document_key") or markdown_path.name
        )
        cache = PageAlignmentCache(self.cache_root)
        alignments = cache.load(
            markdown_sha256,
            pair.pdf_sha256,
            document_key=document_key,
        )
        if alignments is None:
            alignments = self.aligner.align(
                markdown_path=markdown_path,
                pdf_path=pdf_path,
                pages=pages,
            )
            cache.store(
                markdown_sha256,
                pair.pdf_sha256,
                document_key,
                alignments,
            )
        return [
            replace(
                page,
                chunk_locators=dict(alignments.get(page.page_index, {})),
            )
            for page in pages
        ]


class AlignmentReportWriter:
    """Write the stable external alignment report."""

    @staticmethod
    def write(
        target: Path,
        chunks: list[MarkdownChunkRecord],
        selected: list[ChunkPageEvidence | None],
        labels: Mapping[int, str],
    ) -> dict[str, Any]:
        """Write and return the report payload."""
        values: list[dict[str, Any]] = []
        for record, evidence in zip(chunks, selected, strict=True):
            item = {"chunk_key": record.chunk_key}
            if evidence is None:
                item.update({"page_index": None, "page_label": None, "score": None})
            else:
                item.update(
                    ChunkPageLocator(
                        page_index=evidence.page_index,
                        page_label=labels[evidence.page_index],
                        score=evidence.score,
                    ).report_fields()
                )
            values.append(item)
        payload = {
            "chunks": values,
            "aligned": sum(item["page_index"] is not None for item in values),
            "total": len(values),
        }
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.tmp")
        temporary.write_text(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, target)
        return payload


__all__ = [
    "AlignmentChunkKey",
    "AlignmentReportWriter",
    "AlignmentTextNormalizer",
    "ChunkPageLocator",
    "MarkdownChunkInventory",
    "MarkdownChunkRecord",
    "MarkdownPageAligner",
    "PageAlignmentCache",
    "PageAlignmentError",
    "PageAlignmentManifest",
    "PageAlignmentPair",
    "PageAlignmentResolver",
    "PdfNgramIndex",
    "PdfPageText",
    "PdfReadingOrderExtractor",
]
