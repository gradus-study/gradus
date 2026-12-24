"""Keep the access-facade import baseline exact across namespace packages."""

import ast
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN = {
    f"deeptutor.multi_user.{name}"
    for name in (
        "context",
        "grants",
        "knowledge_access",
        "model_access",
        "skill_access",
        "tool_access",
    )
}
SEARCH_ROOTS = ("deeptutor", "deeptutor_web", "scripts", "tests")
EXCLUDED_IMPORTERS = {"deeptutor.access", "tests.access"}


def _module_for(path: Path) -> str:
    return path.relative_to(ROOT).with_suffix("").as_posix().replace("/", ".").removesuffix(
        ".__init__"
    )


def _resolve_from(module: str | None, importer: str, level: int, is_package: bool) -> str:
    if level == 0:
        return module or ""
    package = importer if is_package else importer.rpartition(".")[0]
    parts = package.split(".") if package else []
    prefix = ".".join(parts[: max(0, len(parts) - level + 1)])
    return ".".join(part for part in (prefix, module or "") if part)


def _forbidden_edges() -> set[tuple[str, str]]:
    edges = set()
    for root in SEARCH_ROOTS:
        for path in (ROOT / root).rglob("*.py"):
            importer = _module_for(path)
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            targets = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    targets.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    base = _resolve_from(
                        node.module,
                        importer,
                        node.level,
                        path.name == "__init__.py",
                    )
                    targets.append(base)
                    targets.extend(
                        f"{base}.{alias.name}" for alias in node.names if alias.name != "*"
                    )
            for target in targets:
                for forbidden in FORBIDDEN:
                    if target == forbidden or target.startswith(forbidden + "."):
                        if not any(
                            importer == excluded or importer.startswith(excluded + ".")
                            for excluded in EXCLUDED_IMPORTERS
                        ):
                            edges.add((importer, forbidden))
    return edges


def test_ast_import_edges_match_the_exact_pyproject_baseline():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    contract = next(
        item
        for item in config["tool"]["importlinter"]["contracts"]
        if item.get("id") == "access-facade-boundary"
    )
    baseline = {
        tuple(edge.split(" -> ", maxsplit=1))
        for edge in contract.get("ignore_imports", [])
    }

    assert contract.get("excluded_sources") == ["deeptutor.access", "tests.access"]
    assert _forbidden_edges() == baseline
