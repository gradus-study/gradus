"""The teaching-move vocabulary, read from the published ``tm.learning_event.v3`` schema.

The tutor service owns the vocabulary (``x-move-vocab`` on the ``LearningEvent`` definition). DeepTutor never keeps a copy
of the list: it reads the schema in ``contracts/``. When that file cannot be read the
vocabulary is unavailable and ingest accepts events as if no vocabulary check existed: letting a turn through is
better than dropping every event. The problem is logged as an error once per process.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import logging
from pathlib import Path
import threading
from typing import Any, ClassVar

logger = logging.getLogger(__name__)

class MoveVocabulary:
    """Lookup of the published ``x-move-vocab``; all state is class-level and guarded by a lock."""

    #: ``/app/contracts/...`` in the image (the Dockerfile copies the schemas).
    SCHEMA_PATH: ClassVar[Path] = (
        Path(__file__).resolve().parents[2] / "contracts/tm.learning_event.v3.json"
    )
    _lock: ClassVar[threading.Lock] = threading.Lock()
    _loaded: ClassVar[bool] = False
    _vocab: ClassVar[dict[str, dict[str, Any]] | None] = None

    @classmethod
    def reset_cache(cls) -> None:
        """Forget what was loaded (and that an error was logged); the next lookup reads the file again."""
        with cls._lock:
            cls._loaded = False
            cls._vocab = None

    @classmethod
    def _read(cls) -> dict[str, dict[str, Any]] | None:
        try:
            schema = json.loads(cls.SCHEMA_PATH.read_text(encoding="utf-8"))
            vocab = schema["$defs"]["LearningEvent"]["x-move-vocab"]
            if not isinstance(vocab, dict) or not vocab:
                raise ValueError("x-move-vocab is empty")
            for version, entry in vocab.items():
                moves = entry.get("moves")
                subtypes = entry.get("move_subtypes", {})
                if not isinstance(moves, dict) or not all(isinstance(m, str) for m in moves):
                    raise ValueError(f"x-move-vocab[{version!r}].moves is malformed")
                if not isinstance(subtypes, dict) or not all(
                    isinstance(items, list) and all(isinstance(i, str) for i in items) for items in subtypes.values()
                ):
                    raise ValueError(f"x-move-vocab[{version!r}].move_subtypes is malformed")
            return vocab
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.error(
                "move_vocab: cannot read the move vocabulary at %s (%s: %s); "
                "learning events are accepted without a vocabulary check",
                cls.SCHEMA_PATH,
                type(exc).__name__,
                exc,
            )
            return None

    @classmethod
    def vocabulary(cls) -> dict[str, dict[str, Any]] | None:
        """``{version: {"moves": {...}, "move_subtypes": {...}}}``, or ``None`` when the schema file is unusable."""
        with cls._lock:
            if not cls._loaded:
                cls._vocab = cls._read()
                cls._loaded = True
            return cls._vocab

    @classmethod
    def self_check(cls) -> bool:
        """Startup check: ``True`` when readable; otherwise the error was logged and ingest lets events pass."""
        return cls.vocabulary() is not None

    @classmethod
    def move_is_legal(cls, version: str, move: str) -> bool:
        """``False`` only when the vocabulary is known and does not contain ``move`` under ``version``."""
        vocab = cls.vocabulary()
        if vocab is None:
            return True
        entry = vocab.get(version)
        return entry is not None and move in entry["moves"]

    @classmethod
    def subtype_is_legal(cls, version: str, move: str, subtype: str) -> bool:
        """``False`` only when the vocabulary is known and ``subtype`` does not belong to ``move``."""
        vocab = cls.vocabulary()
        if vocab is None or not subtype:
            return True
        entry = vocab.get(version)
        if entry is None:
            return True
        return subtype in entry.get("move_subtypes", {}).get(move, ())
