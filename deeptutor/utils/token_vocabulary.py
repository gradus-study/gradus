# MIT-licensed project file (not derived from DeepTutor sources).
"""The token vocabulary, read from local disk only.

``tiktoken.get_encoding`` downloads a missing vocabulary with a blocking request.
Token counts are taken on the event loop, so that download would stop every
request in the process. The image ships the file (see the ``token-vocabulary``
stage of the Dockerfile) and names its directory in ``TIKTOKEN_CACHE_DIR``.
"""

from __future__ import annotations

from functools import lru_cache
import hashlib
import logging
import os
from pathlib import Path
import tempfile
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tiktoken import Encoding

logger = logging.getLogger(__name__)

ENCODING = "cl100k_base"
# tiktoken names a cached file by the SHA-1 of its download address and checks
# its SHA-256; a file that fails the check is downloaded again.
CACHE_FILE = "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"


def _cache_directory() -> Path:
    """The directory tiktoken itself looks in."""
    for name in ("TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        if name in os.environ:
            return Path(os.environ[name])
    return Path(tempfile.gettempdir()) / "data-gym-cache"


@lru_cache(maxsize=1)
def local_encoding() -> Encoding | None:
    """The tokenizer, or ``None`` when its vocabulary is not on this machine.

    Never uses the network. The answer is kept for the life of the process.
    """
    try:
        import tiktoken

        data = (_cache_directory() / CACHE_FILE).read_bytes()
        if hashlib.sha256(data).hexdigest() == SHA256:
            return tiktoken.get_encoding(ENCODING)
        reason = "checksum mismatch"
    except Exception as exc:  # noqa: BLE001 - callers fall back to an estimate
        reason = type(exc).__name__
    logger.warning("No local %s vocabulary (%s); token counts are estimates", ENCODING, reason)
    return None


__all__ = ["CACHE_FILE", "ENCODING", "SHA256", "local_encoding"]
