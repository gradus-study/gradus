"""Native SQ8 build coverage independent of compiled vector libraries."""

import asyncio
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np
import pytest

from deeptutor.services.rag.hybrid import index as dense
from deeptutor.services.rag.hybrid.client import HybridUnavailable, normalized
from deeptutor.services.rag.hybrid.numpy_dense import NumpySQ8
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage


@pytest.fixture(scope="module")
def native(tmp_path_factory):
    directory = tmp_path_factory.mktemp("native-sq8") / "v-native"
    directory.mkdir()
    rng = np.random.default_rng(678)
    count = 3500
    vectors = rng.standard_normal((count, dense.DIMENSIONS), dtype=np.float32)
    vectors[:, :32] += 2
    connection = storage.create_database(storage.database_path(directory))
    storage.replace_document(
        connection,
        document_key="synthetic",
        chunks=[
            {
                "document_key": "synthetic",
                "source_digest": "a" * 64,
                "file_name": "synthetic.md",
                "page_index": i,
                "page": i + 1,
                "locator_kind": "page",
                "content": f"synthetic vector {i}",
            }
            for i in range(count)
        ],
    )
    connection.commit()
    connection.close()
    storage.LocatorSchema.write_metadata(directory)

    class Embed:
        async def embed(self, texts, **kwargs):
            return vectors[[int(text.rsplit(" ", 1)[1]) for text in texts]]

    manifest = asyncio.run(
        dense.build_index(
            directory,
            Embed(),
            batch_size=73,
            embed_url="http://synthetic.invalid",
            key_env="",
            embed_model="BAAI/bge-m3",
        )
    )
    queries = normalized(
        rng.standard_normal((30, dense.DIMENSIONS), dtype=np.float32), dense.DIMENSIONS
    )
    return directory, manifest, queries


@pytest.fixture(autouse=True)
def default_backend(monkeypatch):
    monkeypatch.delenv("HYBRID_DENSE_BACKEND", raising=False)
    monkeypatch.delenv("DEEPTUTOR_KB_EMBED_MODEL", raising=False)


def test_default_native_load_and_no_rollback_files(native, monkeypatch):
    directory, manifest, queries = native
    assert manifest["source"] == "native"
    assert manifest["format"] == 2
    assert not (directory / "bge_m3.manifest.json").exists()
    assert not list(directory.glob("*.faiss"))
    loaded = dense.load_index(directory)
    assert isinstance(loaded.index, NumpySQ8)
    assert isinstance(loaded.index.codes, np.memmap)
    assert not loaded.index.codes.flags.writeable
    assert len(loaded.search(queries[:1], keep=lambda row: True)) == 100
    monkeypatch.setenv("HYBRID_DENSE_BACKEND", "faiss")
    assert isinstance(dense.load_index(directory).index, NumpySQ8)


def test_defaults_build_and_load_never_import_faiss(native, tmp_path):
    directory, _, _ = native
    copied = tmp_path / directory.name
    copied.mkdir()
    for name in ("meta.json", storage.database_path(directory).name):
        shutil.copyfile(directory / name, copied / name)
    # Use a fresh interpreter so the default path cannot conceal an accidental import.
    probe = """
import asyncio
import json
from pathlib import Path
import sys

assert not any(n == "faiss" or n.startswith("faiss.") for n in sys.modules)
def reject_faiss(event, args):
    if event == "import" and (args[0] == "faiss" or args[0].startswith("faiss.")):
        raise AssertionError("default path attempted to load the retired library")
sys.addaudithook(reject_faiss)
import numpy as np
from deeptutor.services.rag.hybrid import index as dense

class Embed:
    async def embed(self, texts, **kwargs):
        return np.ones((len(texts), 1024), np.float32)

directory = Path(sys.argv[1])
manifest = asyncio.run(dense.build_index(
    directory, Embed(), embed_url="http://synthetic.invalid", key_env=""))
loaded = dense.load_index(directory)
assert len(loaded.search(np.ones((1, 1024), np.float32),
                         keep=lambda row: True, top_k=5)) == 5
assert manifest["source"] == "native"
assert not any(n == "faiss" or n.startswith("faiss.") for n in sys.modules)
print(json.dumps({"backend": type(loaded.index).__name__, "faiss_loaded": False}))
"""
    result = subprocess.run(
        [sys.executable, "-c", probe, str(copied)],
        cwd=Path(__file__).resolve().parents[3],
        env={**os.environ, "DEEPTUTOR_HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    assert json.loads(result.stdout.splitlines()[-1]) == {
        "backend": "NumpySQ8",
        "faiss_loaded": False,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["publish", "stale"])
async def test_failed_native_build_preserves_published_generation(
    native, tmp_path, monkeypatch, failure
):
    original, manifest, _ = native
    directory = tmp_path / original.name
    shutil.copytree(original, directory)
    before = {
        name: (directory / name).read_bytes()
        for name in manifest.values()
        if isinstance(name, str) and (directory / name).is_file()
    }
    pointer = (directory / dense.NUMPY_MANIFEST).read_bytes()
    published = dense.load_index(directory)
    atomic_write = dense.atomic_write_json

    class Embed:
        async def embed(self, texts, **kwargs):
            raise AssertionError("completed checkpoint should not re-embed")

    def fail_publish(path, value):
        if path.name != dense.NUMPY_MANIFEST:
            return atomic_write(path, value)
        # The manifest can become visible only after every array is complete,
        # and the writer must still own the version's lock during publication.
        for key in ("codes", "ids", "parameters", "centroid", "list_order"):
            assert (directory / value[key]).is_file()
        assert np.load(directory / value["codes"], mmap_mode="r").shape == (
            manifest["count"],
            dense.DIMENSIONS,
        )
        with (directory / "bge_m3.build.lock").open("a") as lock:
            with pytest.raises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        raise OSError("synthetic_publish_failure")

    if failure == "stale":
        monkeypatch.setattr(dense, "_fingerprint", lambda *args: "changed")
        error, reason = HybridUnavailable, "^dense_build_stale$"
    else:
        monkeypatch.setattr(dense, "atomic_write_json", fail_publish)
        error, reason = OSError, "^synthetic_publish_failure$"
    with pytest.raises(error, match=reason):
        await dense.build_index(
            directory, Embed(), embed_url="http://synthetic.invalid", key_env=""
        )
    assert (directory / dense.NUMPY_MANIFEST).read_bytes() == pointer
    assert all((directory / name).read_bytes() == data for name, data in before.items())
    assert published.index.ntotal == manifest["count"]
