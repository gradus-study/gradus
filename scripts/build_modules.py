#!/usr/bin/env python3
# Modified by the Gradus project, 2026.
"""Build disjoint official wheels from one source revision.

Run with --output dist/modules. Optional --module selects individual wheels;
the default builds core and all modules.
This prepares local artifacts only; it never uploads or installs packages.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from build_metadata import optional_dependencies, project_version, requires_python
from build_support import owner


def module_plan(root: Path, name: str) -> dict[str, object]:
    """Return the offline part of a module build without invoking pip."""
    manifests = {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in (root / "deeptutor/modules/manifests").glob("*.json")
    }
    if name not in manifests:
        raise ValueError(f"Unknown module: {name}")
    files = [
        path
        for base in ("deeptutor", "deeptutor_web")
        for path in (root / base).rglob("*")
        if path.is_file()
        and "__pycache__" not in path.parts
        and "tests" not in path.parts
        and path.suffix not in {".pyc", ".pyo"}
        and owner(path.relative_to(root).as_posix()) == name
    ]
    module = manifests[name]
    dependencies = list(module["requirements"])
    if name != "core":
        version = project_version(root)
        dependencies += [f"deeptutor=={version}"]
        dependencies += [
            f"{manifests[dep]['distribution']}=={version}"
            for dep in module["requires"]
        ]
    return {
        "files": sorted(path.relative_to(root).as_posix() for path in files),
        "requirements": dependencies,
        "distribution": module["distribution"],
        "requires": module["requires"],
    }


def build(output: Path, selected: list[str]) -> list[Path]:
    modules = {
        path.stem: json.loads(path.read_text())
        for path in (ROOT / "deeptutor/modules/manifests").glob("*.json")
    }
    version = project_version(ROOT)
    names = selected or list(modules)
    output.mkdir(parents=True, exist_ok=True)
    built = []
    for name in names:
        plan = module_plan(ROOT, name)
        with tempfile.TemporaryDirectory(prefix=f"deeptutor-build-{name}-") as directory:
            stage = Path(directory)
            module = modules[name]
            package_name = plan["distribution"]
            for relative in plan["files"]:
                source = ROOT / relative
                dest = stage / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest)
            dependencies = plan["requirements"]
            config = f"""[build-system]
requires = ["setuptools>=61", "wheel"]
build-backend = "setuptools.build_meta"
[project]
name = {json.dumps(package_name)}
version = {json.dumps(version)}
description = {json.dumps("DeepTutor " + name + " module")}
requires-python = {json.dumps(requires_python(ROOT))}
dependencies = {json.dumps(dependencies)}
[tool.setuptools.packages.find]
where = ["."]
include = ["deeptutor*", "deeptutor_web*"]
namespaces = true
[tool.setuptools.package-data]
"deeptutor_web" = ["**/*", ".next/**/*"]
"*" = ["*.json", "*.yaml", "*.yml", "*.md", "*.sh", "*.j2", "*.jinja", "*.ts", "*.tsx", "*.mjs", "*.js", "*.css", "*.html", "*.svg", "*.png", "*.woff2"]
"""
            if name == "core":
                config += "\n[project.optional-dependencies]\n"
                for key, values in optional_dependencies(ROOT).items():
                    config += f"{json.dumps(key)} = {json.dumps(values)}\n"
            for group, entries in module.get("entry_points", {}).items():
                config += f"\n[project.entry-points.{json.dumps(group)}]\n"
                for key, value in entries.items():
                    config += f"{json.dumps(key)} = {json.dumps(value)}\n"
            (stage / "MANIFEST.in").write_text(
                "recursive-include deeptutor_web *\nrecursive-include deeptutor_web/.next *\n"
            )
            (stage / "pyproject.toml").write_text(config)
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "wheel",
                    "--no-deps",
                    "--no-build-isolation",
                    "--wheel-dir",
                    str(output.resolve()),
                    str(stage),
                ],
                text=True,
                capture_output=True,
            )
            if result.returncode:
                raise RuntimeError(result.stdout + result.stderr)
            wheel = output / f"{package_name.replace('-', '_')}-{version}-py3-none-any.whl"
            if not wheel.is_file():
                raise RuntimeError(f"Expected wheel missing: {wheel}")
            built.append(wheel)
            print(wheel.name, flush=True)
    ensure_no_overlap(built)
    return built


def ensure_no_overlap(wheels: list[Path]) -> None:
    """Raise when two wheels install the same file; each file has one owner."""
    owners = {}
    for wheel in wheels:
        with zipfile.ZipFile(wheel) as archive:
            for path in archive.namelist():
                if ".dist-info/" in path or path.endswith("/"):
                    continue
                if path in owners:
                    raise RuntimeError(f"Wheel overlap: {path} in {owners[path]} and {wheel.name}")
                owners[path] = wheel.name


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/modules")
    parser.add_argument("--module", action="append", default=[])
    parser.add_argument(
        "--plan",
        action="store_true",
        help="print source ownership and dependencies without building wheels",
    )
    args = parser.parse_args()
    if args.plan:
        names = args.module or [
            path.stem for path in (ROOT / "deeptutor/modules/manifests").glob("*.json")
        ]
        for name in names:
            print(json.dumps(module_plan(ROOT, name), sort_keys=True))
    else:
        build(args.output, args.module)
