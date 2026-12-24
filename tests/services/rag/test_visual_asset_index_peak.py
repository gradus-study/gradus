"""The first student figure stays well below the old 735 MB peak.

Gated by ``DEEPTUTOR_PERF=1``: it writes a synthetic 73k-record manifest and
measures the child process's own ``ru_maxrss``, which is why it runs in a
subprocess (the parent's fixtures would pollute the high-water mark).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
RECORDS = 73_000
MAX_ABSOLUTE_MB = 128.0
MAX_DELTA_MB = 64.0


class FigurePeakChild:
    """The measured child: stream a large manifest and read one image."""

    SCRIPT = r"""
import hashlib
import io
import json
import resource
import sys
from pathlib import Path

root = Path(sys.argv[1])
assets = root / "visual_assets"
assets.mkdir(parents=True)
total = int(sys.argv[2])

def record(index: int) -> dict:
    asset_id = f"{index:064x}"
    return {
        "asset_id": asset_id,
        "mime_type": "image/png",
        "size": 1,
        "image_sha256": "0" * 64,
        "source_path": f"book-{index % 40}.pdf",
        "page_number": index % 400,
        "caption": "示意图 " + "x" * 400,
        "figure_labels": [],
    }

from PIL import Image
from deeptutor.services.rag.visual_assets import VisualAssetStore

buffer = io.BytesIO()
Image.new("RGB", (8, 8), (1, 2, 3)).save(buffer, "PNG")
data = buffer.getvalue()
digest = hashlib.sha256(data).hexdigest()
(assets / f"{digest}.png").write_bytes(data)

# Written incrementally so the fixture itself never holds the whole manifest.
with (assets / "manifest.json").open("w", encoding="utf-8") as handle:
    handle.write('{"version": 1, "assets": {')
    for index in range(total):
        if index:
            handle.write(", ")
        entry = record(index)
        handle.write(json.dumps(entry["asset_id"]) + ": " + json.dumps(entry, ensure_ascii=False))
    real = {
        "asset_id": digest,
        "mime_type": "image/png",
        "size": len(data),
        "image_sha256": digest,
        "source_path": "book-0.pdf",
        "page_number": 1,
        "caption": "real",
        "figure_labels": [],
    }
    handle.write(", " + json.dumps(digest) + ": " + json.dumps(real, ensure_ascii=False))
    handle.write("}}")

baseline = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
store = VisualAssetStore(root)
result = store.resolve(digest)
assert result.ok, (result.status, result.reason)
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
print(json.dumps({
    "baseline_mb": round(baseline, 1),
    "peak_mb": round(peak, 1),
    "entries": len(store._slim_index()),
}))
"""

    @classmethod
    def measure(cls, kb_dir: Path) -> dict:
        environment = dict(os.environ)
        environment["PYTHONPATH"] = str(ROOT)
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        completed = subprocess.run(
            [sys.executable, "-c", cls.SCRIPT, str(kb_dir), str(RECORDS)],
            capture_output=True,
            text=True,
            env=environment,
            timeout=600,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr[-4000:]
        return json.loads(completed.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(not os.getenv("DEEPTUTOR_PERF"), reason="set DEEPTUTOR_PERF=1 to measure")
def test_first_figure_cold_start_stays_bounded(tmp_path: Path) -> None:
    measured = FigurePeakChild.measure(tmp_path / "kb")
    assert measured["entries"] == RECORDS + 1
    assert measured["peak_mb"] <= MAX_ABSOLUTE_MB, measured
    assert measured["peak_mb"] - measured["baseline_mb"] <= MAX_DELTA_MB, measured
