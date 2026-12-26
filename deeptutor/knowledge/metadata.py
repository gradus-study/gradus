# MIT-licensed project file (not derived from DeepTutor sources).
"""Strict reads of library bookkeeping shared by metadata writers."""

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class MetadataReadError(RuntimeError):
    """Library bookkeeping could not be read safely."""


def read_library_metadata(path: Path) -> dict[str, Any]:
    """Read an object, treating only a missing file as empty.

    Writers must hold ``shared_path_lock(path)`` through the final atomic write.

    Raises:
        MetadataReadError: The file is unreadable or does not contain a JSON object.
    """
    try:
        with open(path, encoding="utf-8") as stream:
            value = json.load(stream)
        if not isinstance(value, dict):
            raise ValueError("Expected a JSON object")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        logger.error("Could not read library metadata at %s: %s", path, error, exc_info=True)
        raise MetadataReadError(
            "Library metadata could not be read. Please try again or contact an administrator."
        ) from error
    return value
