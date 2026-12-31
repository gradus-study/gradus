"""Vector validation retained for dense-index migration."""

from typing import Any

import numpy as np


class HybridUnavailable(RuntimeError):
    """A text-free diagnostic code; never wrap provider exception messages."""


def normalized(values: Any, dimensions: int | None = None) -> np.ndarray:
    matrix = np.asarray(values, dtype=np.float32)
    if (
        matrix.ndim != 2
        or not matrix.shape[1]
        or (dimensions is not None and matrix.shape[1] != dimensions)
        or not np.isfinite(matrix).all()
    ):
        raise HybridUnavailable("embedding_invalid")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or np.any(norms <= 0):
        raise HybridUnavailable("embedding_invalid")
    return np.ascontiguousarray(matrix / norms)
