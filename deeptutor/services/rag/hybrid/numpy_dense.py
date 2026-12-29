"""SQ8 quantizer training and encoding for derived dense artifacts."""

import numpy as np

MANIFEST = "bge_m3.numpy.manifest.json"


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
