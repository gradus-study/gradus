"""Coordinate derived-record cleanup inside the source mutation's transaction."""

import sqlite3

from deeptutor.learning.condition_pair_repository import ConditionPairRepository
from deeptutor.learning.turn_record_repository import TurnRecordRepository


class RecordCleanup:
    """Bind derived-record cleanup to the source mutation's borrowed connection."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._pairs = ConditionPairRepository(connection)
        self._records = TurnRecordRepository(connection)

    def prune_sources(self, *, user_id: str, path_id: str | None = None) -> None:
        """Remove invalid pairs and mastery pointers in a caller-owned transaction.

        Retained mastery is unchanged. Database errors propagate so the caller
        can roll back both the source mutation and cleanup together.
        """
        self._pairs.prune_invalid(user_id=user_id, path_id=path_id)
        self._records.prune_mastery(user_id=user_id, path_id=path_id)
