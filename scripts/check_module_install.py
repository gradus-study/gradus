# Modified by the Gradus project, 2026.
"""Check real core/Research wheel installation and data-preserving removal."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import venv

ROOT = Path(__file__).resolve().parents[1]


def find_core_wheel(wheelhouse: Path) -> Path:
    core = list(wheelhouse.glob("deeptutor-*-py3-none-any.whl"))
    if len(core) != 1:
        raise ValueError("Wheelhouse must contain exactly one core version")
    return core[0]


def data_snapshot(home: Path) -> dict[Path, str]:
    return {
        p.relative_to(home): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in home.rglob("*")
        if p.is_file()
        and p.name != "modules.json"
        and p.suffix in {".json", ".sqlite3", ".db", ".docx", ".xlsx"}
    }


def ensure_data_preserved(name: str, before: dict[Path, str], after: dict[Path, str]) -> None:
    if before != after:
        raise RuntimeError(f"Removing {name} changed application data")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheelhouse", required=True, type=Path)
    parser.add_argument(
        "--extended",
        action="store_true",
        help="Also check Parsing, Research and Calendar isolation",
    )
    args = parser.parse_args()
    wheelhouse = args.wheelhouse.resolve()
    with tempfile.TemporaryDirectory(prefix="deeptutor-module-check-") as directory:
        scratch = Path(directory)
        environment = scratch / "venv"
        venv.create(environment, with_pip=True)
        python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        home = scratch / "home"
        env = {**os.environ, "DEEPTUTOR_HOME": str(home)}
        env.pop("PYTHONPATH", None)

        def run(*argv):
            subprocess.run([str(python), *map(str, argv)], cwd=scratch, env=env, check=True)

        core = find_core_wheel(wheelhouse)
        run("-m", "pip", "install", core)

        def module(action, name="research"):
            run(
                "-c",
                "import sys; from pathlib import Path; "
                "from deeptutor.modules.lifecycle import change; "
                "change(sys.argv[1], sys.argv[2], wheelhouse=Path(sys.argv[3]))",
                action, name, wheelhouse,
            )

        def smoke(capability="chat"):
            run(
                ROOT / "scripts/check_minimal_install.py",
                "--home",
                home,
                "--capability",
                capability,
            )

        smoke()
        run(
            "-c",
            """
from deeptutor.runtime.home import get_runtime_home
from docx import Document
from openpyxl import Workbook, load_workbook
root = get_runtime_home()
document = Document()
document.add_paragraph("Core document creation")
document.save(root / "core.docx")
assert Document(root / "core.docx").paragraphs[0].text == "Core document creation"
workbook = Workbook()
workbook.active["A1"] = "Core spreadsheet creation"
workbook.save(root / "core.xlsx")
assert load_workbook(root / "core.xlsx").active["A1"].value == "Core spreadsheet creation"
""",
        )
        module("install")
        smoke("deep_research")

        before = data_snapshot(home)
        assert before
        module("uninstall")
        ensure_data_preserved("research", before, data_snapshot(home))
        smoke()
        module("install")
        smoke("deep_research")
        if args.extended:
            for name in ("parsing", "research", "calendar"):
                module("install", name)
            run(
                "-c",
                """
import asyncio
from datetime import datetime, timedelta, timezone
from deeptutor.modules.catalog import installed
assert not installed("knowledge") and not installed("mastery")
from deeptutor.runtime.home import get_runtime_home
from deeptutor.services.parsing import get_parse_service
source = get_runtime_home() / "isolated-parser.txt"
source.write_text("Parsing independently of knowledge.")
for _ in range(2):
    assert "independently" in get_parse_service().parse(source, engine="text_only").markdown
from deeptutor.tools.research_tools import ResearchAuditTool
assert ResearchAuditTool().get_definition().name == "research_audit"
from deeptutor.services.calendar import layers
layers.owner_key = lambda: "chat:fixture"
start = datetime.now(timezone.utc)
assert not layers.read_layers("fixture", start, start + timedelta(days=7), "UTC").reviews
""",
            )
            for name in ("research", "calendar", "parsing"):
                preserved = data_snapshot(home)
                module("uninstall", name)
                ensure_data_preserved(name, preserved, data_snapshot(home))
                smoke()
            run(
                "-c",
                """
from deeptutor.runtime.home import get_runtime_home
from docx import Document
from openpyxl import load_workbook
root = get_runtime_home()
assert Document(root / "core.docx").paragraphs[0].text == "Core document creation"
assert load_workbook(root / "core.xlsx").active["A1"].value == "Core spreadsheet creation"
""",
            )
        run("-m", "pip", "check")
        print("Core/Research install, run, replay, uninstall, retained data, reinstall: OK")


if __name__ == "__main__":
    main()
