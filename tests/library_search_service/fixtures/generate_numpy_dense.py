"""Generate the golden produced by the pre-move backend implementation.

Keep this script and its output as the reference after that backend code is
deleted. Run from the repository root with the backend dependencies installed;
regeneration requires the original numpy_dense training, encoding and search.
"""

import json
from pathlib import Path

import numpy as np

from deeptutor.services.rag.hybrid.numpy_dense import NumpySQ8, encode_sq8, train_sq8


def main() -> None:
    """Freeze synthetic exports and top-100 results, including boundary ties."""
    cases = []
    for seed in (4217, 8539):
        rng = np.random.default_rng(seed)
        vectors = rng.normal(size=(160, 16)).astype(np.float32)
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        # Axis queries have partial ties spanning the selection boundary.
        vectors[:, 0] = np.repeat(np.asarray([-0.5, 0, 0.5, 1], np.float32), 40)
        centroid, parameters = train_sq8(vectors)
        codes = encode_sq8(vectors, centroid, parameters)
        order = rng.permutation(len(vectors)).astype(np.int64)
        dense = NumpySQ8(codes, parameters, centroid, order)
        batches = [
            rng.normal(size=(3, 16)).astype(np.float32),
            np.eye(16, dtype=np.float32)[:1],
            np.concatenate((-np.eye(16, dtype=np.float32)[:1], np.zeros((1, 16), np.float32))),
        ]
        expected_batches = []
        boundary_ties = 0
        for queries in batches:
            expected = []
            for query in queries:
                scores = dense.scores(query[None, :])
                positions = next(dense.candidates(query[None, :], 100))
                threshold = scores[positions[-1]]
                if np.count_nonzero(scores >= threshold) > 100:
                    boundary_ties += 1
                expected.append(
                    [[int(position) + 1, float(scores[position])] for position in positions]
                )
            expected_batches.append({"queries": queries.tolist(), "expected": expected})
        assert boundary_ties >= 3
        cases.append(
            {
                "seed": seed,
                "codes": codes.tolist(),
                "parameters": parameters.tolist(),
                "centroid": centroid.tolist(),
                "ids": list(range(1, 161)),
                "list_order": order.tolist(),
                "batches": expected_batches,
            }
        )
    Path(__file__).with_name("numpy_dense_top100.json").write_text(
        json.dumps({"rtol": 1e-5, "atol": 1e-5, "cases": cases}, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
