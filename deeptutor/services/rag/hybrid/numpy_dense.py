"""Read-only SQ8 codes with a bounded-memory, exhaustive inner-product scan."""

from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import heapq
import os
from typing import Iterator

import numpy as np

MANIFEST = "bge_m3.numpy.manifest.json"
BLOCK_ROWS = 2048


def train_sq8(sample: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Train the single spherical IVF centroid and residual RS_minmax ranges."""
    # IVF inner-product clustering defaults to spherical=True, seed=1234 and
    # max_points_per_centroid=256. Reproduce rand_perm's forward Fisher-Yates
    # prefix with MT19937 uint32 draws, without loading FAISS.
    training = sample
    if len(sample) > 256:
        order = np.arange(len(sample))
        draws = np.random.RandomState(1234).randint(0, 2**32, size=256, dtype=np.uint32)
        for i, draw in enumerate(draws):
            j = i + int(draw) % (len(sample) - i)
            order[i], order[j] = order[j], order[i]
        training = sample[order[:256]]
    centroid = training.sum(axis=0) * np.float32(1 / len(training))
    norm_squared = np.sum(centroid * centroid)
    if norm_squared > 0:
        # FAISS renormalizes by multiplying the reciprocal, not dividing each
        # component; the rounding difference can move codes at bin boundaries.
        centroid *= np.float32(1) / np.sqrt(norm_squared)
    # SQ8 trains on the full caller sample, independently of centroid subsampling.
    residuals = sample - centroid
    vmin = residuals.min(axis=0)
    parameters = np.stack((vmin, residuals.max(axis=0) - vmin))
    return centroid, parameters


def encode_sq8(vectors: np.ndarray, centroid: np.ndarray, parameters: np.ndarray) -> np.ndarray:
    # QuantizerTemplate clamps the unit interval before Codec8bit truncates
    # 255*x. A constant dimension has no information and gets code zero.
    unit = vectors - centroid
    unit -= parameters[0]
    np.divide(unit, parameters[1], out=unit, where=parameters[1] != 0)
    unit[:, parameters[1] == 0] = 0
    np.clip(unit, 0, 1, out=unit)
    unit *= np.float32(255)
    return unit.astype(np.uint8)


def thread_count() -> int:
    try:
        value = int(os.environ.get("HYBRID_DENSE_THREADS", "4"))
        return value if 1 <= value <= 32 else 4
    except ValueError:
        return 4


@lru_cache(maxsize=32)
def _pool(threads: int) -> ThreadPoolExecutor:
    return ThreadPoolExecutor(max_workers=threads, thread_name_prefix="dense-numpy")


class NumpySQ8:
    def __init__(
        self,
        codes: np.ndarray,
        parameters: np.ndarray,
        centroid: np.ndarray | None,
        list_order: np.ndarray | None = None,
    ) -> None:
        self.codes = codes
        self.vmin, self.vdiff = parameters
        self.centroid = centroid
        self.ntotal = len(codes)
        self.list_order = list_order if list_order is not None else np.arange(self.ntotal)

    def scores(self, query: np.ndarray) -> np.ndarray:
        # FAISS Codec8bit::decode_component returns (code + 0.5) / 255;
        # QuantizerTemplate NON_UNIFORM uses trained[:d] and trained[d:2*d].
        # See faiss/impl/ScalarQuantizer.cpp (Codec8bit, QuantizerTemplate);
        # newer FAISS splits these into impl/scalar_quantizer/{codecs,quantizers}.h.
        # IVF's IP scanner adds q.centroid only when by_residual is enabled.
        q = query[0]
        weights = (q * self.vdiff) / np.float32(255)
        bias = np.dot(q, self.vmin) + np.float32(0.5) * weights.sum()
        if self.centroid is not None:
            bias += np.dot(q, self.centroid)
        scores = np.empty(self.ntotal, dtype=np.float32)

        def scan(worker: int) -> None:
            # Each worker owns disjoint blocks. einsum casts in its bounded iterator,
            # avoiding a BLAS thread pool and a full float32 copy of the code matrix.
            for start in range(worker * BLOCK_ROWS, self.ntotal, threads * BLOCK_ROWS):
                stop = min(start + BLOCK_ROWS, self.ntotal)
                np.einsum(
                    "ij,j->i",
                    self.codes[start:stop],
                    weights,
                    dtype=np.float32,
                    out=scores[start:stop],
                    optimize=False,
                )
                scores[start:stop] += bias

        threads = thread_count()
        if threads == 1:
            scan(0)
        else:
            # At most `threads` tasks per query; queued work never owns block buffers.
            list(_pool(threads).map(scan, range(threads)))
        return scores

    def candidates(self, query: np.ndarray, first: int) -> Iterator[np.ndarray]:
        scores = self.scores(query)
        count = min(self.ntotal, first)
        while count:
            if count == self.ntotal:
                positions = np.arange(self.ntotal)
            else:
                positions = np.argpartition(scores, self.ntotal - count)[-count:]
                threshold = scores[positions].min()
                above = np.flatnonzero(scores > threshold)
                tied = self.list_order[scores[self.list_order] == threshold]
                if len(tied) > count - len(above):
                    # Higher scores can evict earlier threshold ties. Replaying only
                    # eligible codes reproduces FAISS's strict score comparison and
                    # (score, id) min-heap without rescanning the code matrix.
                    heap: list[tuple[float, int]] = []
                    eligible = self.list_order[scores[self.list_order] >= threshold]
                    for position in eligible:
                        item = (float(scores[position]), int(position))
                        if len(heap) < count:
                            heapq.heappush(heap, item)
                        elif item[0] > heap[0][0]:
                            heapq.heapreplace(heap, item)
                    positions = np.array([item[1] for item in heap], dtype=np.int64)
                else:
                    positions = np.concatenate((above, tied))
            # heap_reorder returns equal scores in descending internal-id order.
            positions = positions[np.lexsort((-positions, -scores[positions]))]
            yield positions
            if count == self.ntotal:
                return
            count = min(self.ntotal, count * 2)
