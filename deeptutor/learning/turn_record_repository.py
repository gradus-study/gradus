"""Connection-bound pointers to learner records actually issued in one turn."""

from __future__ import annotations

from collections.abc import Iterable
import math
import sqlite3
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Identifier = Annotated[str, Field(min_length=1, pattern=r"\S", strict=True)]


class TurnRecordRef(BaseModel):
    """An issued ref and its source identity, never a copy of source text."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    ref: Annotated[str, Field(pattern=r"^[mtc][0-9]{1,3}$")]
    kind: Literal["mastery", "trait", "conversation"]
    path_id: Identifier | None = None
    kp_id: Identifier | None = None
    conditions_version: Identifier | None = None
    condition_id: Identifier | None = None
    trait_id: Identifier | None = None
    source_session_id: Identifier | None = None

    @model_validator(mode="after")
    def source_matches_kind(self) -> Self:
        if self.ref[0] != {"mastery": "m", "trait": "t", "conversation": "c"}[self.kind]:
            raise ValueError("record ref prefix must match kind")
        mastery = (self.path_id, self.kp_id, self.conditions_version)
        if self.kind == "mastery":
            valid = all(mastery) and self.trait_id is None and self.source_session_id is None
        elif self.kind == "trait":
            valid = (
                not any(mastery)
                and self.condition_id is None
                and self.trait_id is not None
                and self.source_session_id is None
            )
        else:
            valid = (
                not any(mastery)
                and self.condition_id is None
                and self.trait_id is None
                and self.source_session_id is not None
            )
        if not valid:
            raise ValueError("record pointer fields must match kind")
        return self


class TurnRecordRepository:
    """Borrow a connection; callers own transactions and source authorization."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @staticmethod
    def _finite_time(value: float) -> None:
        if not math.isfinite(value):
            raise ValueError("time must be finite")

    def replace(
        self,
        *,
        user_id: str,
        session_id: str,
        turn_id: str,
        entries: Iterable[TurnRecordRef],
        expires_at: float,
        now: float,
    ) -> None:
        """Replace this turn's entire whitelist with the final, trimmed entries.

        Call inside a write transaction and let database errors abort it. Invalid
        input is rejected before deleting anything. An empty batch revokes all
        refs for this turn. The caller must authorize the owner and obey the
        student-model switch; registration does not authorize reading a source.
        """
        self._require_transaction()
        if not all(value.strip() for value in (user_id, session_id, turn_id)):
            raise ValueError("turn identity must be nonempty")
        self._finite_time(now)
        self._finite_time(expires_at)
        if expires_at <= now:
            raise ValueError("expiry must be later than now")
        final = [TurnRecordRef.model_validate(entry) for entry in entries]
        if len({entry.ref for entry in final}) != len(final):
            raise ValueError("record refs must be unique within the turn")
        self.purge_expired(now=now)
        self._connection.execute(
            "DELETE FROM turn_record_refs WHERE user_id=? AND session_id=? AND turn_id=?",
            (user_id, session_id, turn_id),
        )
        self._connection.executemany(
            """INSERT INTO turn_record_refs
               (user_id,session_id,turn_id,ref,kind,path_id,kp_id,conditions_version,
                condition_id,trait_id,source_session_id,expires_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            [
                (
                    user_id,
                    session_id,
                    turn_id,
                    entry.ref,
                    entry.kind,
                    entry.path_id,
                    entry.kp_id,
                    entry.conditions_version,
                    entry.condition_id,
                    entry.trait_id,
                    entry.source_session_id,
                    expires_at,
                )
                for entry in final
            ],
        )

    def lookup(
        self, *, user_id: str, session_id: str, turn_id: str, ref: str, now: float
    ) -> TurnRecordRef | None:
        """Return an unexpired issued pointer, or None for every kind of miss.

        This is not source retrieval: the detail reader must recheck ownership,
        source existence, deletion and the current conditions version.
        """
        self._finite_time(now)
        row = self._connection.execute(
            """SELECT ref,kind,path_id,kp_id,conditions_version,condition_id,trait_id,
                      source_session_id
               FROM turn_record_refs
               WHERE user_id=? AND session_id=? AND turn_id=? AND ref=? AND expires_at>?""",
            (user_id, session_id, turn_id, ref, now),
        ).fetchone()
        return None if row is None else TurnRecordRef.model_validate(dict(row))

    def issued(
        self, *, user_id: str, session_id: str, turn_id: str, now: float
    ) -> list[TurnRecordRef]:
        """Read the live whitelist, including conversation links for evidence."""
        self._finite_time(now)
        rows = self._connection.execute(
            """SELECT ref,kind,path_id,kp_id,conditions_version,condition_id,trait_id,
                      source_session_id FROM turn_record_refs
               WHERE user_id=? AND session_id=? AND turn_id=? AND expires_at>?
               ORDER BY ref""",
            (user_id, session_id, turn_id, now),
        )
        return [TurnRecordRef.model_validate(dict(row)) for row in rows]

    def purge_expired(self, *, now: float) -> int:
        """Delete all expired pointers in the caller's transaction; return count."""
        self._require_transaction()
        self._finite_time(now)
        return self._connection.execute(
            "DELETE FROM turn_record_refs WHERE expires_at<=?", (now,)
        ).rowcount

    def _require_transaction(self) -> None:
        if not self._connection.in_transaction:
            raise RuntimeError("turn record writes require a caller-owned transaction")
