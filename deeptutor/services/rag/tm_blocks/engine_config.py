"""OCR engine settings: ``<settings_dir>/ocr_engines.json``.

Holds the cache preference (which cached tm_blocks file wins) and the OCR
engine chain with its substitutes. No credentials. A missing or invalid
file means the code defaults. Loading is cached per path and file stamp, so a
caller that asks once per document does not read the disk each time.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import threading
from typing import Any, ClassVar, Sequence

from deeptutor.services.file_io import PathLock, atomic_write_json

from .page_elements import MANUAL_ENGINE, VENDOR_ENGINES

logger = logging.getLogger(__name__)

ENV_FILE = "DEEPTUTOR_OCR_ENGINES_FILE"
FILE_NAME = "ocr_engines.json"

DEFAULT_CACHE_PREFERENCE: tuple[str, ...] = ("ovisocr", "paddlevl", "mineru")
DEFAULT_OCR_CHAIN: tuple[str, ...] = ("ovisocr3", "mineru-vlm", MANUAL_ENGINE)
DEFAULT_SUBSTITUTES: dict[str, dict[str, Any]] = {
    "mineru-vlm": {"on": ["auth_failed", "unavailable"], "use": "paddleocr-vl-1.6"}
}


class OcrEngineSettings:
    """Immutable view of the settings: tuples, and ``substitutes`` is a fresh copy on every access
    (the loaded object is cached and shared, so callers must not be able to alter it)."""

    _LOCK: ClassVar[threading.Lock] = threading.Lock()
    _CACHE: ClassVar[dict[str, tuple[tuple[int, int] | None, "OcrEngineSettings"]]] = {}

    def __init__(
        self,
        cache_preference: tuple[str, ...] = DEFAULT_CACHE_PREFERENCE,
        ocr_chain: tuple[str, ...] = DEFAULT_OCR_CHAIN,
        substitutes: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._cache_preference = tuple(cache_preference)
        self._ocr_chain = tuple(ocr_chain)
        self._subs_json = json.dumps(DEFAULT_SUBSTITUTES if substitutes is None else substitutes)

    @property
    def cache_preference(self) -> tuple[str, ...]:
        return self._cache_preference

    @property
    def ocr_chain(self) -> tuple[str, ...]:
        return self._ocr_chain

    @property
    def substitutes(self) -> dict[str, dict[str, Any]]:
        return json.loads(self._subs_json)

    # ------------------------------------------------------------------ rules

    @staticmethod
    def validate_chain(chain: list[str] | tuple[str, ...]) -> None:
        """Names must be vendor engines or ``manual``; ``manual`` only last; no repeats."""
        names = list(chain)
        allowed = VENDOR_ENGINES | {MANUAL_ENGINE}
        if len(set(names)) != len(names):
            raise ValueError(f"ocr_chain has duplicate engines: {names}")
        for index, name in enumerate(names):
            if name not in allowed:
                raise ValueError(f"ocr_chain has unknown engine {name!r}")
            if name == MANUAL_ENGINE and index != len(names) - 1:
                raise ValueError("ocr_chain: 'manual' is only allowed at the end")

    @staticmethod
    def _chain_steps(
        chain: Sequence[str], substitutes: dict[str, Any]
    ) -> list[tuple[str, dict[str, Any] | None]]:
        """``(engine, substitute rule)`` pairs a batch builds, in order; ``manual`` is not listed."""
        steps: list[tuple[str, dict[str, Any] | None]] = []
        for name in chain:
            if name == MANUAL_ENGINE:
                continue
            rule = substitutes.get(name) if isinstance(substitutes, dict) else None
            use = rule.get("use") if isinstance(rule, dict) else None
            steps.append(
                (name, rule if use and use not in chain and use != MANUAL_ENGINE else None)
            )
        return steps

    @classmethod
    def effective_chain(cls) -> tuple[str, ...]:
        """The engines a batch actually builds: the configured chain plus every substitute whose
        engine is not itself configured (``paddleocr-vl-1.6`` after ``mineru-vlm``), ``manual`` last.

        Uses the runner's own sources (``load_incremental_chain`` + the ``substitutes`` rule) so
        the admin page reports what runs, not only what was stored.
        """
        from deeptutor.services.ocr_incremental.engines import load_incremental_chain

        names: list[str] = []
        for name, rule in cls._chain_steps(load_incremental_chain(), cls.load().substitutes):
            names.append(name)
            if rule is not None:
                names.append(rule["use"])
        names.append(MANUAL_ENGINE)
        return tuple(names)

    # ---------------------------------------------------------------- loading

    @staticmethod
    def default_path() -> Path:
        override = os.environ.get(ENV_FILE)
        if override:
            return Path(override)
        from deeptutor.services.config.runtime_settings import _global_settings_dir

        return _global_settings_dir() / FILE_NAME

    @classmethod
    def save_ocr_chain(cls, chain: Sequence[str], path: Path | None = None) -> "OcrEngineSettings":
        """Validate and persist ``ocr_chain``, preserving every other key in the file.

        Takes effect for the next dispatched OCR batch: the production runner re-reads the
        chain when it starts a batch (the engine list of a batch already running is left
        alone).  A missing file starts from an empty object; a file that exists but cannot be
        read or does not hold an object raises ``RuntimeError`` and is left untouched (its
        other keys must not be dropped).  An unknown name, ``manual`` anywhere but last, or a
        repeat raises ``ValueError`` and writes nothing.

        The read-modify-write holds the settings file's cross-process lock (the same
        ``<file>.lock`` mechanism as the OCR key store), so a worker saving the chain and a
        worker saving another key cannot drop each other's value.
        """
        names = list(chain)
        cls.validate_chain(names)
        target = Path(path) if path is not None else cls.default_path()
        with PathLock(target).locked():
            if target.exists() and not target.is_file():
                raise RuntimeError(
                    f"OCR engine settings {target} is not a regular file; refusing to overwrite "
                    "it. An administrator must fix or remove it before the chain can be saved."
                )
            if target.is_file():
                try:
                    data = json.loads(target.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise RuntimeError(
                        f"OCR engine settings {target} could not be read ({exc}); refusing to "
                        "overwrite it and drop its other keys. An administrator must fix or "
                        "remove the file before the chain can be saved."
                    ) from exc
                if not isinstance(data, dict):
                    raise RuntimeError(
                        f"OCR engine settings {target} must hold a JSON object; refusing to "
                        "overwrite it. An administrator must fix or remove the file before the "
                        "chain can be saved."
                    )
            else:
                data = {}
            data["ocr_chain"] = names
            atomic_write_json(target, data)
            with cls._LOCK:
                cls._CACHE.pop(str(target), None)
        return cls.load(target)

    @classmethod
    def load(cls, path: Path | None = None) -> "OcrEngineSettings":
        target = Path(path) if path is not None else cls.default_path()
        key = str(target)
        try:
            stat = target.stat()
            stamp: tuple[int, int] | None = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            stamp = None
        with cls._LOCK:
            cached = cls._CACHE.get(key)
            if cached is not None and cached[0] == stamp:
                return cached[1]
        settings = cls._read(target) if stamp is not None else cls()
        with cls._LOCK:
            cls._CACHE[key] = (stamp, settings)
        return settings

    @classmethod
    def _read(cls, path: Path) -> "OcrEngineSettings":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("Invalid OCR engine settings %s; using defaults: %s", path, exc)
            return cls()
        if not isinstance(data, dict):
            logger.warning("OCR engine settings %s must be an object; using defaults", path)
            return cls()
        return cls(
            cache_preference=cls._cache_preference(data.get("cache_preference")),
            ocr_chain=cls._chain(data.get("ocr_chain")),
            substitutes=cls._substitutes(data.get("substitutes")),
        )

    @staticmethod
    def _cache_preference(value: Any) -> tuple[str, ...]:
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            return DEFAULT_CACHE_PREFERENCE
        from .ocr_adapters import OcrAdapterRegistry

        known = OcrAdapterRegistry.classes()
        valid = ", ".join(sorted(known))
        seen: list[str] = []
        for item in value:
            name = item.strip().lower()
            if name not in known:
                raise ValueError(
                    f"Unknown engine {item!r} in cache_preference; valid engines: {valid}"
                )
            if name not in seen:
                seen.append(name)
        return tuple(seen) if seen else DEFAULT_CACHE_PREFERENCE

    @classmethod
    def _chain(cls, value: Any) -> tuple[str, ...]:
        if value is None:
            return DEFAULT_OCR_CHAIN
        try:
            if not isinstance(value, list):
                raise ValueError("ocr_chain must be a list")
            cls.validate_chain(value)
        except ValueError as exc:
            logger.warning("Invalid ocr_chain; using the default: %s", exc)
            return DEFAULT_OCR_CHAIN
        return tuple(value)

    @staticmethod
    def _substitutes(value: Any) -> dict[str, dict[str, Any]]:
        if value is None:
            return json.loads(json.dumps(DEFAULT_SUBSTITUTES))
        if not isinstance(value, dict):
            logger.warning("Invalid substitutes; using the default")
            return json.loads(json.dumps(DEFAULT_SUBSTITUTES))
        out: dict[str, dict[str, Any]] = {}
        for name, rule in value.items():
            if (
                isinstance(rule, dict)
                and isinstance(rule.get("use"), str)
                and isinstance(rule.get("on"), list)
                and all(isinstance(item, str) for item in rule["on"])
            ):
                out[str(name)] = {"on": list(rule["on"]), "use": rule["use"]}
            else:
                logger.warning("Invalid substitute rule for %r ignored", name)
        return out


__all__ = [
    "DEFAULT_CACHE_PREFERENCE",
    "DEFAULT_OCR_CHAIN",
    "DEFAULT_SUBSTITUTES",
    "ENV_FILE",
    "OcrEngineSettings",
]
