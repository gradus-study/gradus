# MIT-licensed project file (not derived from DeepTutor sources).
"""The query model picks each round's discipline scope; the scope is a preference.

Each book carries a *main* discipline (``CourseVocabulary.DISCIPLINES``) and a free-text *fine*
label; legacy ``doc_meta`` labels normalize into main (empty when none) + fine. Per round, each
lane returns ``{"queries": [...], "scope": {"main": [...], "fine": [...], "reason": "..."}}``,
united in ``ScopeBoard`` into an in-scope layer and a back-fill layer.

When the caller sends a decided discipline (``source`` course, jev or keyword), ``main``
is given, the writer only picks ``fine`` labels under it, and the book-fit question judges against
it. Source ``none`` or no verdict behaves as before. Nothing here carries book text.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import re
import time
from typing import Any

from .discipline_filter import (
    DOC_META_FILENAME,
    MAIN_DISCIPLINES,
    _read_json_cached,
    additional_label_pairs,
)
from .prompt_pack import LibrarySearchPrompts

logger = logging.getLogger(__name__)

# The writer prompt keeps at most this many fine labels (by book count) and truncates each name.
FINE_PROMPT_LIMIT = 40
FINE_PROMPT_LABEL_CHARS = 40
# The trace keeps one line per lane; a long model reason is cut here.
TRACE_REASON_CHARS = 120

_EXT = re.compile(r"\.(?:pdf|epub|djvu|md|txt|docx|doc|pptx|html|htm|mobi|azw3|chm)$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class BookLabel:
    """The discipline labels and the title of one book (never book text)."""

    main: str = ""
    fine: str = ""
    title: str = ""
    also_labels: tuple[tuple[str, str], ...] = ()

    def pairs(self) -> tuple[tuple[str, str], ...]:
        """Membership pairs; the primary fields remain the labels shown in citations."""
        return tuple(dict.fromkeys(((self.main, self.fine), *self.also_labels)))

    def tag(self) -> str:
        """``main/fine`` for prompts and traces (either part may be missing)."""
        return "/".join(part for part in (self.main, self.fine) if part)


class BookLabels:
    """Construction and loading of the per-book discipline labels."""

    @staticmethod
    def normalize_main(value: Any) -> str:
        """A main discipline for a ``doc_meta`` label, or ``""`` when it has none (reuses the course matcher).

        The course matcher deliberately treats ``other`` as "no course discipline"; a book label still
        needs it, because economics, law and other fields outside the six named disciplines live there.
        """
        text = str(value or "").strip().lower()
        try:
            from deeptutor.learning.course_draft import CandidateMatcher

            normalized = CandidateMatcher.normalize_discipline(value)
        except Exception:  # noqa: BLE001 - an unreadable label has no main discipline
            return text if text in MAIN_DISCIPLINES else ""
        if normalized:
            return normalized
        return "other" if text == "other" else ""

    @staticmethod
    def _title_of(key: str, entry: Mapping[str, Any]) -> str:
        bib = entry.get("bib")
        title = ""
        if isinstance(bib, Mapping):
            title = str(bib.get("display_label") or bib.get("title") or "").strip()
        if not title:
            title = str(key)
        return _EXT.sub("", title).strip()

    @classmethod
    def of(cls, key: str, entry: Any) -> BookLabel:
        """Main and fine label of one ``doc_meta`` entry (new import fields first, then the old label)."""
        if not isinstance(entry, Mapping):
            return BookLabel(title=_EXT.sub("", str(key)))
        raw = str(entry.get("discipline") or "").strip()
        fine = str(entry.get("fine_discipline") or "").strip()
        main = cls.normalize_main(raw)
        if not fine and raw and raw.lower() != main:
            fine = raw  # a label from before the main/fine split is a fine label
        return BookLabel(
            main=main,
            fine=fine,
            title=cls._title_of(str(key), entry),
            also_labels=additional_label_pairs(entry),
        )

    @classmethod
    def load(cls, kb_dir: Path) -> dict[str, BookLabel]:
        """``{document_key: BookLabel}`` from ``doc_meta.json`` (empty without it)."""
        meta = _read_json_cached(Path(kb_dir) / DOC_META_FILENAME)
        if not isinstance(meta, dict):
            return {}
        return {str(key): cls.of(str(key), entry) for key, entry in meta.items()}


@dataclass(frozen=True, slots=True)
class GivenDiscipline:
    """Caller-decided discipline for this turn (``source=none`` or missing means undecided)."""

    main: str = ""
    source: str = "none"

    #: Sources that bind the main; ``none`` means "not decided", the writer chooses as before.
    DECIDED = frozenset({"course", "jev", "keyword"})

    @property
    def decided(self) -> bool:
        return self.source in self.DECIDED and self.main in MAIN_DISCIPLINES

    @classmethod
    def of(cls, raw: Any) -> GivenDiscipline:
        """Build from a wire verdict mapping (already validated at the API edge); anything else is undecided."""
        if not isinstance(raw, Mapping):
            return cls()
        main = str(raw.get("main") or "").strip().lower()
        source = str(raw.get("source") or "none").strip().lower()
        return cls(main=main, source=source) if main in MAIN_DISCIPLINES and source in cls.DECIDED else cls()


@dataclass(frozen=True, slots=True)
class LaneScope:
    """One lane's (or the united) scope: names are valid main disciplines and existing fine labels only."""

    main: tuple[str, ...] = ()
    fine: tuple[str, ...] = ()
    reason: str = ""
    parse_failed: bool = False

    @property
    def empty(self) -> bool:
        return not self.main and not self.fine

    def names(self) -> tuple[str, ...]:
        return (*self.main, *self.fine)

    @classmethod
    def union(cls, scopes: Sequence[LaneScope]) -> LaneScope:
        """The united scope of the lanes (an empty scope states no preference and adds nothing)."""
        main: list[str] = []
        fine: list[str] = []
        for scope in scopes:
            main.extend(name for name in scope.main if name not in main)
            fine.extend(name for name in scope.fine if name not in fine)
        return cls(tuple(main), tuple(fine))

    def same_choice(self, other: LaneScope) -> bool:
        return set(self.main) == set(other.main) and set(self.fine) == set(other.fine)

    def to_trace(self) -> dict[str, list[str]]:
        return {"main": list(self.main), "fine": list(self.fine)}


class ScopeCatalog:
    """The books of one KB by label: what the writer may choose from and which keys a scope selects."""

    def __init__(self, labels: Mapping[str, BookLabel]) -> None:
        self.labels = dict(labels)
        self.main_counts: dict[str, int] = {}
        self.fine_counts: dict[str, int] = {}
        for label in self.labels.values():
            for main in {main for main, _ in label.pairs() if main}:
                self.main_counts[main] = self.main_counts.get(main, 0) + 1
            for fine in {fine for _, fine in label.pairs() if fine}:
                self.fine_counts[fine] = self.fine_counts.get(fine, 0) + 1

    @property
    def total(self) -> int:
        return len(self.labels)

    def usable(self, given: GivenDiscipline | None = None) -> bool:
        """Two label groups make a scope useful; one group is enough when a given main is decided."""
        groups = len(self.main_counts) + len(self.fine_counts)
        return groups >= 2 or (groups == 1 and given is not None and given.decided)

    def keys_for(self, scope: LaneScope) -> list[str]:
        """Books whose main discipline or fine label is named by ``scope`` (sorted)."""
        if scope.empty:
            return []
        main, fine = set(scope.main), set(scope.fine)
        return sorted(
            key
            for key, label in self.labels.items()
            if any(m in main or f in fine for m, f in label.pairs())
        )

    def secondary_keys_for(self, scope: LaneScope) -> list[str]:
        """Books selected by an additional pair while neither primary label matches ``scope``."""
        if scope.empty:
            return []
        main, fine = set(scope.main), set(scope.fine)
        return sorted(
            key
            for key, label in self.labels.items()
            if label.main not in main
            and label.fine not in fine
            and any(m in main or f in fine for m, f in label.pairs())
        )

    def raw_names(self, keys: Iterable[str]) -> list[str]:
        """The labels of the given books (fine, else main), without duplicates; for the figure route."""
        names: dict[str, None] = {}
        for key in keys:
            label = self.labels.get(key)
            if label is None:
                continue
            for name in (label.fine, label.main):
                if name:
                    names.setdefault(name, None)
        return list(names)

    def fine_counts_under(self, main: str) -> dict[str, int]:
        """Fine labels of the books whose main discipline is ``main`` (the writer picks fine under it)."""
        counts: dict[str, int] = {}
        for label in self.labels.values():
            for fine in {f for m, f in label.pairs() if m == main and f}:
                counts[fine] = counts.get(fine, 0) + 1
        return counts

    def prompt_lines(self, given: GivenDiscipline | None = None) -> list[str]:
        prompts = LibrarySearchPrompts.section("discipline_scope")
        mains = ", ".join(f"{name} ({self.main_counts[name]} books)" for name in MAIN_DISCIPLINES if name in self.main_counts)
        return [
            LibrarySearchPrompts.render(prompts["main_allowed"], mains=", ".join(MAIN_DISCIPLINES)),
            LibrarySearchPrompts.render(prompts["main_present"], present=mains or "none"),
            self._fine_line(prompts, self.fine_counts) + ".",
        ]

    @staticmethod
    def _fine_line(prompts: Mapping[str, str], counts: Mapping[str, int]) -> str:
        ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:FINE_PROMPT_LIMIT]
        fines = ", ".join(
            f"{' '.join(str(name).split())[:FINE_PROMPT_LABEL_CHARS]} ({count})" for name, count in ranked
        )
        hidden = len(counts) - len(ranked)
        fine_line = LibrarySearchPrompts.render(prompts["fine_present"], fine=fines or "none")
        if hidden:
            fine_line += " " + LibrarySearchPrompts.render(prompts["fine_hidden"], hidden=hidden)
        return fine_line

    def parse(self, raw: Any) -> LaneScope:
        """Valid names of a model's ``scope`` object; a missing or malformed object is ``parse_failed``."""
        if not isinstance(raw, Mapping):
            return LaneScope(parse_failed=True)
        main = self._names(raw.get("main"), lambda name: name in MAIN_DISCIPLINES)
        fine = self._names(raw.get("fine"), lambda name: name in self.fine_counts)
        reason = " ".join(str(raw.get("reason") or "").split())[:300]
        return LaneScope(tuple(main), tuple(fine), reason)

    @staticmethod
    def _names(value: Any, valid: Callable[[str], bool]) -> list[str]:
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, (list, tuple)):
            return []
        out: list[str] = []
        for item in value:
            name = item.strip() if isinstance(item, str) else ""
            if name and valid(name) and name not in out:
                out.append(name)
        return out


@dataclass(slots=True)
class RoundRecord:
    """One round of the scope board; becomes one ``retrieval.discipline_rounds[]`` entry."""

    round_no: int
    scopes: dict[str, LaneScope] = field(default_factory=dict)
    union: LaneScope = field(default_factory=LaneScope)
    queries_n: int = 0
    sufficient: bool | None = None
    evidence_signature: tuple[Any, ...] = ()
    n_in_scope: int = 0
    n_backfill: int = 0
    n_secondary: int = 0
    usage: dict[str, Any] | None = None
    # The book-fit verdicts asked this round (``document_key``, probability, fit); labels only
    book_fit: list[dict[str, Any]] = field(default_factory=list)
    # No book fit, so the best available sources were kept and marked ``discipline_fallback``
    fallback: bool = False

    def to_trace(self) -> dict[str, Any]:
        reasons = {
            lang: scope.reason[:TRACE_REASON_CHARS]
            for lang, scope in self.scopes.items()
            if scope.reason
        }
        failed = sorted(lang for lang, scope in self.scopes.items() if scope.parse_failed)
        entry: dict[str, Any] = {
            "round": self.round_no,
            "scope": self.union.to_trace(),
            "reason": reasons,
            "queries_n": self.queries_n,
            "sufficient": self.sufficient,
            "n_in_scope": self.n_in_scope,
            "n_backfill": self.n_backfill,
            "n_secondary": self.n_secondary,
            "usage": dict(self.usage) if self.usage else None,
            "book_fit": [dict(item) for item in self.book_fit],
            "fallback": self.fallback,
        }
        if failed:
            entry["scope_parse_failed"] = failed
        return entry


class ScopeBoard:
    """Per request: the catalog and learner hint for the writers, the lanes' scopes per round, and the trace.

    Both lanes post their scope after writing their queries and wait for each other before the first
    FTS query of the round, so every query of a round runs under the same united scope. ``on_scope`` is
    called once per round with the union (the executor applies it).
    """

    def __init__(
        self,
        catalog: ScopeCatalog,
        learner_hint: Mapping[str, Any] | None = None,
        *,
        on_scope: Callable[[LaneScope], None] | None = None,
        given: GivenDiscipline | None = None,
    ) -> None:
        self.catalog = catalog
        self.learner_hint = dict(learner_hint) if learner_hint else None
        # A decided discipline from the caller; the writers only choose fine labels under its main.
        self.given = given if given is not None and given.decided else None
        self.on_scope = on_scope
        self.rounds: list[RoundRecord] = []
        self._expected: dict[int, set[str]] = {}
        self._events: dict[int, asyncio.Event] = {}
        self._settled: set[int] = set()
        self.best_lines: list[str] = []
        # Without a learner hint the course is the round-one scope mains for the whole request.
        self._frozen_mains: tuple[str, ...] | None = None

    # ---- round bookkeeping ---------------------------------------------

    def record(self, round_no: int) -> RoundRecord:
        for record in self.rounds:
            if record.round_no == round_no:
                return record
        record = RoundRecord(round_no)
        self.rounds.append(record)
        return record

    def begin_round(self, round_no: int, languages: Iterable[str]) -> None:
        self._expected[round_no] = set(languages)
        self._events[round_no] = asyncio.Event()
        self.record(round_no)
        if not self._expected[round_no]:
            self._events[round_no].set()

    def post(self, round_no: int, language: str, scope: LaneScope | None) -> None:
        record = self.record(round_no)
        if language in record.scopes or round_no in self._settled:
            return
        record.scopes[language] = self._with_given_main(scope if scope is not None else LaneScope())
        expected = self._expected.get(round_no, set())
        if expected and expected.issubset(record.scopes):
            self._finish(round_no, record)

    def _with_given_main(self, scope: LaneScope) -> LaneScope:
        """Keep ``given.main``; allow at most 1 extra valid main when ``reason`` is given."""
        if self.given is None:
            return scope
        mains = [self.given.main]
        extra_mains = [
            name for name in scope.main if name in MAIN_DISCIPLINES and name != self.given.main
        ]
        if extra_mains:
            if scope.reason.strip():
                mains.append(extra_mains[0])
                if len(extra_mains) > 1:
                    logger.debug(
                        "dropped extra cross-discipline mains beyond limit for given=%s: %s",
                        self.given.main,
                        extra_mains[1:],
                    )
            else:
                logger.debug(
                    "dropped extra cross-discipline mains without reason for given=%s: %s",
                    self.given.main,
                    extra_mains,
                )
        adopted_mains = tuple(mains)
        allowed_fine = self._fine_under(adopted_mains)
        kept_fine = tuple(name for name in scope.fine if name in allowed_fine)
        dropped_fine = [name for name in scope.fine if name not in allowed_fine]
        if dropped_fine:
            logger.debug(
                "dropped out-of-main fine labels for mains=%s: %s",
                adopted_mains,
                dropped_fine,
            )
        return LaneScope(adopted_mains, kept_fine, scope.reason, scope.parse_failed)

    def _fine_under(self, mains: Iterable[str]) -> set[str]:
        fine: set[str] = set()
        for main in mains:
            fine.update(self.catalog.fine_counts_under(main))
        return fine

    def _rank_mains(self, scopes: Sequence[LaneScope], *, exclude: str | None = None) -> list[str]:
        """Rank proposed valid main disciplines by lane votes, catalog book count, then name."""
        votes: dict[str, int] = {}
        for scope in scopes:
            for name in dict.fromkeys(scope.main):
                if name in MAIN_DISCIPLINES and name != exclude:
                    votes[name] = votes.get(name, 0) + 1
        return sorted(
            votes,
            key=lambda name: (-votes[name], -self.catalog.main_counts.get(name, 0), name),
        )

    def _finish(self, round_no: int, record: RoundRecord) -> None:
        if round_no in self._settled:
            return
        self._settled.add(round_no)
        ordered_scopes = [record.scopes[lang] for lang in sorted(record.scopes)]
        union = LaneScope.union(ordered_scopes)
        if self.given is not None:
            ranked = self._rank_mains(ordered_scopes, exclude=self.given.main)
            adopted_mains = (self.given.main, ranked[0]) if ranked else (self.given.main,)
            if len(ranked) > 1:
                logger.debug(
                    "capped merged cross-discipline mains for given=%s: dropped %s",
                    self.given.main,
                    ranked[1:],
                )
            allowed_fine = self._fine_under(adopted_mains)
            kept_fine = tuple(name for name in union.fine if name in allowed_fine)
        else:
            ranked = self._rank_mains(ordered_scopes)
            adopted_mains = tuple(ranked[:2])
            dropped_mains = ranked[2:]
            if dropped_mains:
                logger.debug(
                    "capped merged mains without given: kept %s, dropped %s",
                    adopted_mains,
                    dropped_mains,
                )
                dropped_fine = self._fine_under(dropped_mains) - self._fine_under(adopted_mains)
                kept_fine = tuple(name for name in union.fine if name not in dropped_fine)
            else:
                kept_fine = union.fine
        union = LaneScope(adopted_mains, kept_fine)
        record.union = union
        if self.on_scope is not None:
            self.on_scope(record.union)
        self._events[round_no].set()

    async def settle(self, round_no: int, deadline: float | None = None) -> LaneScope:
        """Wait until every expected lane posted; the united scope of the round.

        With a deadline the wait is bounded to a quarter of the remaining budget, so the searches
        keep the rest. A lane that was cancelled before it could post is treated as undecided: the
        round continues with the scopes that were posted.
        """
        event = self._events.get(round_no)
        if event is not None and not event.is_set():
            if deadline is None:
                await event.wait()
            else:
                remaining = max(0.0, float(deadline) - time.monotonic())
                try:
                    await asyncio.wait_for(event.wait(), timeout=remaining * 0.25)
                except TimeoutError:
                    self._finish(round_no, self.record(round_no))
        return self.record(round_no).union

    # ---- prompt ---------------------------------------------------------

    def prompt_lines(self, round_no: int) -> list[str]:
        prompts = LibrarySearchPrompts.section("discipline_scope")
        if self.given is not None:
            lines = [
                prompts["intro_fine"],
                LibrarySearchPrompts.render(prompts["main_given"], main=self.given.main),
                *self.catalog.prompt_lines(self.given),
            ]
        else:
            lines = [
                prompts["intro"],
                *self.catalog.prompt_lines(),
            ]
        hint = self.learner_hint
        learned = list(hint.get("learned_disciplines") or []) if hint else []
        if learned and self.given is None:
            lines.append(
                LibrarySearchPrompts.render(
                    prompts["learner_hint"],
                    hint=json.dumps(
                        {"learned_disciplines": learned},
                        ensure_ascii=False,
                    ),
                )
            )
        lines.append(
            LibrarySearchPrompts.render(prompts["json_only_fine"], main=self.given.main)
            if self.given is not None
            else prompts["json_only"]
        )
        previous = next(
            (record for record in reversed(self.rounds) if record.round_no < round_no), None
        )
        if previous is not None:
            if previous.sufficient is False:
                status = prompts["previous_status_insufficient"]
            elif previous.sufficient is True:
                status = prompts["previous_status_qgate_failed"]
            else:
                status = prompts["previous_status_unknown"]
            lines.append(
                LibrarySearchPrompts.render(
                    prompts["previous"],
                    scope=json.dumps(previous.union.to_trace(), ensure_ascii=False),
                    status=status,
                    best=json.dumps(self.best_lines, ensure_ascii=False),
                )
            )
        return lines

    def course_mains(self) -> list[str]:
        """The course's main discipline(s) for the book-fit question.

        A decided given discipline pins the default main and includes any adopted
        cross-discipline main; otherwise round-one scope mains are frozen for the
        whole request. With neither, there is no fit check.
        """
        if self.given is not None:
            mains = list(self.final_scope().main)
            return mains if mains else [self.given.main]
        if self._frozen_mains is None:
            first = next((record for record in self.rounds if record.round_no == 1), None)
            if first is None or not first.scopes:
                return []
            self._frozen_mains = tuple(first.union.main)
        return list(self._frozen_mains)

    def course_discipline(self) -> str:
        return "/".join(self.course_mains())

    def has_fixed_course(self) -> bool:
        """True when a given discipline pins the course main for every round."""
        return self.given is not None

    # ---- result ---------------------------------------------------------

    def no_progress(self, round_no: int) -> bool:
        """The judge's sufficiency verdict, united scope, and evidence all equal the previous round's."""
        current = self.record(round_no)
        earlier = [record for record in self.rounds if record.round_no < round_no]
        if not earlier:
            return False
        previous = earlier[-1]
        return (
            current.sufficient == previous.sufficient
            and current.union.same_choice(previous.union)
            and current.evidence_signature == previous.evidence_signature
        )

    def parse_failed_languages(self) -> list[str]:
        return sorted({lang for record in self.rounds for lang, scope in record.scopes.items() if scope.parse_failed})

    def to_trace(self) -> list[dict[str, Any]]:
        entries = [record.to_trace() for record in sorted(self.rounds, key=lambda r: r.round_no)]
        if self.given is not None:
            for entry in entries:
                entry["main_given"] = self.given.main
        return entries

    def final_scope(self) -> LaneScope:
        for record in reversed(self.rounds):
            if record.scopes:
                return record.union
        return LaneScope()


__all__ = [
    "FINE_PROMPT_LABEL_CHARS",
    "FINE_PROMPT_LIMIT",
    "MAIN_DISCIPLINES",
    "TRACE_REASON_CHARS",
    "BookLabel",
    "BookLabels",
    "GivenDiscipline",
    "LaneScope",
    "RoundRecord",
    "ScopeBoard",
    "ScopeCatalog",
]
