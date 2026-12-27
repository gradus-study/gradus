"""Offline reader checks against independently decoded native format-2 arrays."""

import asyncio
import json
import shutil

import numpy as np
import pytest

from deeptutor.services.rag.hybrid import index as dense
from deeptutor.services.rag.hybrid.client import HybridUnavailable, normalized
from deeptutor.services.rag.hybrid.numpy_dense import NumpySQ8
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.row_scope import RowScope


class FakeEmbed:
    def __init__(self, vectors):
        self.vectors = vectors

    async def embed(self, texts, **kwargs):
        return self.vectors[[int(text.rsplit(" ", 1)[1]) for text in texts]]


async def build(directory, vectors):
    return await dense.build_index(
        directory,
        FakeEmbed(vectors),
        batch_size=257,
        embed_url="http://synthetic.invalid",
        key_env="",
        embed_model="BAAI/bge-m3",
    )


@pytest.fixture(scope="module")
def synthetic(tmp_path_factory):
    directory = tmp_path_factory.mktemp("numpy-reader") / "v-synthetic"
    directory.mkdir()
    count = 3500  # Cross the reader's block boundary, including with multiple workers.
    rng = np.random.default_rng(678)
    vectors = rng.standard_normal((count, dense.DIMENSIONS), dtype=np.float32)
    vectors[:, :32] += 2
    connection = storage.create_database(storage.database_path(directory))
    for offset, document_key in enumerate(("synthetic-a", "synthetic-b")):
        storage.replace_document(
            connection,
            document_key=document_key,
            chunks=[
                {
                    "document_key": document_key,
                    "source_digest": "a" * 64,
                    "file_name": document_key + ".md",
                    "page_index": i,
                    "page": i + 1,
                    "locator_kind": "page",
                    "content": f"synthetic vector {offset * (count // 2) + i}",
                }
                for i in range(count // 2)
            ],
        )
    connection.commit()
    connection.close()
    storage.LocatorSchema.write_metadata(directory)
    manifest = asyncio.run(build(directory, vectors))
    queries = normalized(
        rng.standard_normal((5, dense.DIMENSIONS), dtype=np.float32), dense.DIMENSIONS
    )
    return directory, queries, manifest, vectors


@pytest.fixture(autouse=True)
def numpy_backend(monkeypatch):
    monkeypatch.setenv("HYBRID_DENSE_BACKEND", "numpy")
    monkeypatch.setenv("DEEPTUTOR_KB_EMBED_MODEL", "BAAI/bge-m3")
    monkeypatch.delenv("HYBRID_DENSE_THREADS", raising=False)


def decoded_arrays(directory, manifest):
    codes = np.load(directory / manifest["codes"], allow_pickle=False)
    vmin, vdiff = np.load(directory / manifest["parameters"], allow_pickle=False)
    decoded = vmin + ((codes.astype(np.float32) + np.float32(0.5)) / np.float32(255)) * vdiff
    if manifest["by_residual"]:
        decoded += np.load(directory / manifest["centroid"], allow_pickle=False)
    return decoded


@pytest.mark.parametrize("threads", [None, 1, 4], ids=["default", "one-thread", "four-threads"])
def test_scores_top100_and_decoder(synthetic, monkeypatch, threads):
    directory, queries, manifest, _ = synthetic
    if threads is not None:
        monkeypatch.setenv("HYBRID_DENSE_THREADS", str(threads))
    loaded = dense.load_index(directory)
    assert loaded is dense.load_index(directory)
    assert isinstance(loaded.index.codes, np.memmap)
    assert not loaded.index.codes.flags.writeable
    decoded = decoded_arrays(directory, manifest)
    for query in queries:
        expected_scores = np.einsum("ij,j->i", decoded, query, optimize=False)
        expected_positions = np.argsort(-expected_scores)[:100]
        np.testing.assert_allclose(
            loaded.index.scores(query[None, :]), expected_scores, rtol=0, atol=1e-4
        )
        rows = loaded.search(query[None, :], keep=lambda row: True, top_k=100)
        np.testing.assert_array_equal(
            [row["chunk_id"] for row in rows], loaded.ids[expected_positions]
        )

    # Exercise every byte value in every dimension, independently of the encoder.
    codes = np.broadcast_to(np.arange(256, dtype=np.uint8)[:, None], (256, dense.DIMENSIONS))
    parameters = np.load(directory / manifest["parameters"], allow_pickle=False)
    centroid = np.load(directory / manifest["centroid"], allow_pickle=False)
    for residual_centroid in (None, centroid):
        reader = NumpySQ8(codes, parameters, residual_centroid)
        expected = parameters[0] + (
            (codes.astype(np.float32) + np.float32(0.5)) / np.float32(255)
        ) * parameters[1]
        if residual_centroid is not None:
            expected += residual_centroid
        for query in queries:
            np.testing.assert_allclose(
                reader.scores(query[None, :]),
                np.einsum("ij,j->i", expected, query, optimize=False),
                rtol=0,
                atol=1e-4,
            )


def test_filtered_order_scores_once(synthetic, monkeypatch):
    directory, queries, manifest, _ = synthetic
    loaded = dense.load_index(directory)
    expected_scores = np.einsum(
        "ij,j->i", decoded_arrays(directory, manifest), queries[0], optimize=False
    )
    positions = np.argsort(-expected_scores)
    rows = dense.hydrate(directory, loaded.ids[positions].tolist())
    expected = [
        row["chunk_id"]
        for row in rows
        if row["document_key"] == "synthetic-b"
        and row["page_index"] > 500
        and row["page_index"] % 13 == 0
    ][:60]
    calls, hydrated_ids, kept_ids, depths = [], [], [], []
    score, hydrate = loaded.index.scores, dense.hydrate

    def once(query):
        calls.append(1)
        return score(query)

    def track(*args, **kwargs):
        depths.append(len(args[1]))
        result = hydrate(*args, **kwargs)
        hydrated_ids.extend(row["chunk_id"] for row in result)
        return result

    def keep(row):
        kept_ids.append(row["chunk_id"])
        return row["page_index"] % 13 == 0

    monkeypatch.setattr(loaded.index, "scores", once)
    monkeypatch.setattr(dense, "hydrate", track)
    actual = loaded.search(
        queries[:1],
        keep=keep,
        top_k=60,
        document_keys=["synthetic-b"],
        row_scope=RowScope(exclude_pages={"synthetic-b": ((0, 500),)}),
    )
    assert [row["chunk_id"] for row in actual] == expected
    assert len(actual) == 60
    assert len(calls) == 1
    assert len(depths) > 1
    assert len(hydrated_ids) == len(set(hydrated_ids))
    assert len(kept_ids) == len(set(kept_ids))


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        ("fingerprint", "dense_index_stale"),
        ("model", "dense_index_stale"),
        ("dimensions", "dense_index_stale"),
        ("version", "dense_index_stale"),
        ("format", "dense_index_stale"),
        ("source", "dense_index_missing"),  # an exported version without its format-1 manifest
        ("dtype", "dense_index_invalid"),
        ("shape", "dense_index_invalid"),
        ("ids", "dense_index_invalid"),
        ("parameters", "dense_index_invalid"),
        ("list_order", "dense_index_invalid"),
        ("centroid", "dense_index_invalid"),
        ("path", "dense_index_invalid"),
        ("truncated", "dense_index_invalid"),
        ("count", "dense_index_invalid"),
        ("quantizer", "dense_index_invalid"),
        ("by_residual", "dense_index_invalid"),
        ("missing", "dense_index_missing"),
        ("missing_manifest", "dense_index_missing"),
        ("missing_database", "dense_index_invalid"),
        ("database", "dense_index_stale"),
    ],
)
def test_unavailable(synthetic, tmp_path, damage, reason):
    original, _, _, _ = synthetic
    directory = tmp_path / original.name
    shutil.copytree(original, directory)
    manifest_path = directory / dense.NUMPY_MANIFEST
    manifest = json.loads(manifest_path.read_text())
    if damage in {"fingerprint", "model", "version", "source", "quantizer"}:
        manifest[damage] = "changed"
    elif damage == "format":
        manifest["format"] = 1
    elif damage == "dimensions":
        manifest["dimensions"] = 7
    elif damage == "count":
        manifest["count"] += 1
    elif damage == "by_residual":
        manifest["by_residual"] = "true"
    elif damage in {"dtype", "shape"}:
        codes = np.load(directory / manifest["codes"])
        np.save(
            directory / manifest["codes"],
            codes.astype(np.int8) if damage == "dtype" else codes[:, :-1],
        )
    elif damage == "ids":
        ids = np.load(directory / manifest["ids"])
        np.save(directory / manifest["ids"], ids[::-1])
    elif damage == "parameters":
        np.save(directory / manifest["parameters"], np.zeros((2, dense.DIMENSIONS), np.float64))
    elif damage == "list_order":
        np.save(directory / manifest["list_order"], np.zeros(manifest["count"], np.int64))
    elif damage == "centroid":
        np.save(directory / manifest["centroid"], np.full(dense.DIMENSIONS, np.nan, np.float32))
    elif damage == "path":
        manifest["codes"] = "../outside.npy"
    elif damage == "truncated":
        with (directory / manifest["codes"]).open("r+b") as handle:
            handle.truncate(32)
    elif damage == "missing":
        (directory / manifest["codes"]).unlink()
    elif damage == "missing_manifest":
        manifest_path.unlink()
    elif damage == "missing_database":
        storage.database_path(directory).unlink()
    elif damage == "database":
        connection = storage.connect_database(storage.database_path(directory))
        connection.execute("UPDATE chunks SET content='changed' WHERE id=1")
        connection.commit()
        connection.close()
    if damage != "missing_manifest":
        manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(HybridUnavailable, match=f"^{reason}$"):
        dense.load_index(directory)


@pytest.mark.parametrize("key", ["codes", "parameters", "ids", "list_order", "centroid"])
def test_missing_artifacts(synthetic, tmp_path, key):
    original, _, manifest, _ = synthetic
    directory = tmp_path / original.name
    shutil.copytree(original, directory)
    (directory / manifest[key]).unlink()
    with pytest.raises(HybridUnavailable, match="^dense_index_missing$"):
        dense.load_index(directory)


def test_missing_database_file_error_is_invalid(synthetic, monkeypatch):
    directory, _, _, _ = synthetic
    dense._load_numpy.cache_clear()

    def missing(*args, **kwargs):
        raise FileNotFoundError(storage.database_path(directory))

    monkeypatch.setattr(dense, "_read_fingerprint", missing)
    with pytest.raises(HybridUnavailable, match="^dense_index_invalid$"):
        dense.load_index(directory)


@pytest.mark.asyncio
async def test_native_rebuild_invalidates_cached_numpy(synthetic, tmp_path):
    original, queries, previous_manifest, vectors = synthetic
    directory = tmp_path / original.name
    shutil.copytree(original, directory)
    previous = dense.load_index(directory)
    expected = previous.search(queries[:1], keep=lambda row: True, top_k=5)
    assert previous is dense.load_index(directory)
    current_manifest = await build(directory, vectors)
    assert current_manifest["source"] == "native"
    for key in ("codes", "ids", "parameters", "centroid", "list_order"):
        assert current_manifest[key] != previous_manifest[key]
        assert (directory / current_manifest[key]).is_file()
    current = dense.load_index(directory)
    assert current is not previous
    assert current is dense.load_index(directory)
    assert current.search(queries[:1], keep=lambda row: True, top_k=5) == expected


def _as_exported(directory, manifest):
    """Turn a native generation into the shape the retired exporter published: the format-2
    manifest reads its ids from a retained format-1 id map named in ``bge_m3.manifest.json``."""
    tag = manifest["version"]
    format1 = {"index": f"bge_m3.{tag}.faiss", "ids": f"bge_m3.{tag}.ids.npy"}
    (directory / format1["index"]).write_bytes(b"synthetic retained FAISS bytes")
    shutil.copyfile(directory / manifest["ids"], directory / format1["ids"])
    (directory / dense.MANIFEST).write_text(json.dumps(format1))
    exported = {
        **manifest,
        "source": "exported",
        "ids": format1["ids"],
        "source_index": format1["index"],
        "source_ids": format1["ids"],
    }
    (directory / dense.NUMPY_MANIFEST).write_text(json.dumps(exported))
    dense._load_numpy.cache_clear()
    return format1, exported


@pytest.mark.asyncio
async def test_exported_version_loads_and_a_native_rebuild_keeps_format1_files(
    synthetic, tmp_path
):
    """Production serves exported versions (copied from staging); a later native rebuild must
    leave the format-1 index, id map and manifest in place for the previous image tag."""
    original, queries, manifest, vectors = synthetic
    directory = tmp_path / original.name
    shutil.copytree(original, directory)
    expected = dense.load_index(directory).search(queries[:1], keep=lambda row: True, top_k=5)
    format1, _ = _as_exported(directory, manifest)

    exported = dense.load_index(directory)
    assert exported.search(queries[:1], keep=lambda row: True, top_k=5) == expected

    (directory / dense.MANIFEST).write_text(json.dumps({**format1, "ids": "other.ids.npy"}))
    dense._load_numpy.cache_clear()
    with pytest.raises(HybridUnavailable, match="^dense_index_stale$"):
        dense.load_index(directory)
    (directory / dense.MANIFEST).write_text(json.dumps(format1))

    rebuilt = await build(directory, vectors)
    assert rebuilt["source"] == "native"
    for name in (format1["index"], format1["ids"], dense.MANIFEST):
        assert (directory / name).is_file(), name
    assert dense.load_index(directory).search(queries[:1], keep=lambda row: True, top_k=5) == (
        expected
    )


@pytest.mark.parametrize(
    ("first", "expected"),
    [(3, [5, 4, 3]), (4, [5, 4, 3, 2]), (5, [5, 4, 3, 2, 1])],
)
def test_threshold_ties_follow_the_heap_replacement_order(first, expected):
    """At a tied cutoff the reader keeps FAISS's strict-comparison heap result.

    Rows 0-3 tie; rows 4 and 5 score higher and are scanned last, so they evict the
    smallest (score, position) heap entries rather than the last-scanned ties.
    """
    count, dim = 6, dense.DIMENSIONS
    codes = np.zeros((count, dim), np.uint8)
    codes[:4] = 10
    codes[4] = 50
    codes[5] = 60
    parameters = np.stack((np.zeros(dim, np.float32), np.ones(dim, np.float32)))
    reader = NumpySQ8(codes, parameters, None, np.array([3, 1, 0, 2, 4, 5], np.int64))
    query = (np.ones((1, dim)) / np.sqrt(dim)).astype(np.float32)
    assert next(iter(reader.candidates(query, first))).tolist() == expected
