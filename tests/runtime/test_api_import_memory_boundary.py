# Modified by the Gradus project, 2026.
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


def test_api_import_keeps_optional_heavy_dependencies_cold(tmp_path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    probe = """
import json
import sys

import deeptutor.api.main  # noqa: F401

heavy_roots = {
    "anthropic",
    "docx",
    "fitz",
    "graphrag",
    "llama_index",
    "matplotlib",
    "networkx",
    "numpy",
    "openpyxl",
    "pandas",
    "pptx",
    "pypdf",
}
loaded = sorted(name for name in heavy_roots if name in sys.modules)
heavy_internal = {
    "deeptutor.agents.chat.agentic_pipeline",
    "deeptutor.services.embedding.client",
}
loaded_internal = sorted(name for name in heavy_internal if name in sys.modules)
print(json.dumps({"third_party": loaded, "internal": loaded_internal}))
"""

    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=repo_root,
        capture_output=True,
        check=True,
        text=True,
        env={**os.environ, "DEEPTUTOR_HOME": str(tmp_path)},
    )

    assert json.loads(result.stdout.splitlines()[-1]) == {"third_party": [], "internal": []}
