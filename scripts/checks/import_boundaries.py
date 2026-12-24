"""Extend forbidden contracts with exact package exclusions for mixed contexts."""

from __future__ import annotations

import ast
from pathlib import Path

from grimp import ImportGraph
from importlinter.application import contract_utils, output
from importlinter.contracts.forbidden import ForbiddenContract
from importlinter.domain import fields
from importlinter.domain.contract import Contract, ContractCheck
from importlinter.domain.helpers import module_expressions_to_modules
from importlinter.domain.imports import ModuleExpression


class ContextForbiddenContract(ForbiddenContract):
    """Hold a forbidden contract's exclusions without hiding internal imports."""

    # Import-linter discovers fields on the concrete class, not its parents.
    source_modules = ForbiddenContract.source_modules
    forbidden_modules = ForbiddenContract.forbidden_modules
    ignore_imports = ForbiddenContract.ignore_imports
    allow_indirect_imports = ForbiddenContract.allow_indirect_imports
    unmatched_ignore_imports_alerting = ForbiddenContract.unmatched_ignore_imports_alerting
    as_packages = ForbiddenContract.as_packages
    broken_contract_guidance = ForbiddenContract.broken_contract_guidance
    excluded_sources = fields.SetField(subfield=fields.ModuleExpressionField(), required=False)
    excluded_targets = fields.SetField(subfield=fields.ModuleExpressionField(), required=False)
    public_modules = fields.SetField(subfield=fields.ModuleExpressionField(), required=False)

    def check(self, graph: ImportGraph, verbose: bool) -> ContractCheck:
        """Expand packages, subtract explicit exceptions, then check direct edges."""
        sources = module_expressions_to_modules(graph, self.source_modules, as_packages=True)
        forbidden = module_expressions_to_modules(graph, self.forbidden_modules, as_packages=True)
        excluded = module_expressions_to_modules(
            graph, self.excluded_sources or (), as_packages=True
        )
        public = module_expressions_to_modules(graph, self.public_modules or ())
        excluded_targets = module_expressions_to_modules(
            graph, self.excluded_targets or (), as_packages=True
        )
        original = self.source_modules, self.forbidden_modules, self.as_packages
        try:
            self.source_modules = {ModuleExpression(m.name) for m in sources - excluded}
            self.forbidden_modules = {
                ModuleExpression(m.name) for m in forbidden - public - excluded_targets
            }
            self.as_packages = False
            return super().check(graph, verbose)
        finally:
            self.source_modules, self.forbidden_modules, self.as_packages = original


class SessionAcademicContract(Contract):
    """Check both context directions while keeping public modules exact."""

    session_modules = fields.SetField(subfield=fields.ModuleExpressionField())
    academic_modules = fields.SetField(subfield=fields.ModuleExpressionField())
    academic_exclusions = fields.SetField(subfield=fields.ModuleExpressionField(), required=False)
    session_public_modules = fields.SetField(subfield=fields.ModuleExpressionField())
    academic_public_modules = fields.SetField(subfield=fields.ModuleExpressionField())
    ignore_imports = ForbiddenContract.ignore_imports
    allow_indirect_imports = ForbiddenContract.allow_indirect_imports
    unmatched_ignore_imports_alerting = ForbiddenContract.unmatched_ignore_imports_alerting
    broken_contract_guidance = ForbiddenContract.broken_contract_guidance

    def check(self, graph: ImportGraph, verbose: bool) -> ContractCheck:
        """Remove the shared baseline once so stale edges fail in either direction."""
        removal = contract_utils.remove_ignored_imports_and_report(
            graph=graph,
            ignore_imports=self.ignore_imports,
            unmatched_alerting=self.unmatched_ignore_imports_alerting,
        )
        options = self.contract_options
        directions = (
            ("academic_modules", "session_modules", "excluded_sources", "session_public_modules"),
            ("session_modules", "academic_modules", "excluded_targets", "academic_public_modules"),
        )
        checks = []
        for source, target, exclusions, public in directions:
            contract = ContextForbiddenContract(
                self.name,
                self.session_options,
                {
                    "source_modules": options[source],
                    "forbidden_modules": options[target],
                    exclusions: options.get("academic_exclusions", []),
                    "public_modules": options[public],
                    "allow_indirect_imports": str(self.allow_indirect_imports).lower(),
                },
            )
            checks.append(contract.check(graph, verbose))
        return ContractCheck(
            kept=all(check.kept for check in checks),
            metadata={
                "invalid_chains": [
                    chain for check in checks for chain in check.metadata["invalid_chains"]
                ]
            },
            warnings=list(removal.warnings),
            ignored_import_count=removal.ignored_import_count,
        )

    render_broken_contract = ForbiddenContract.render_broken_contract


# Symbol checks complement module boundaries: legacy APIs share these modules.
_METADATA_OWNERS = {
    "metadata_candidates": {
        "deeptutor.knowledge.manager",
        "deeptutor.services.workspace.knowledge",
    },
    "knowledge_metadata_candidates": {"deeptutor.services.workspace.knowledge"},
    "mcp_metadata_candidates": {"deeptutor.services.workspace.resources"},
    "tool_metadata_candidates": {"deeptutor.services.mcp.manager"},
    "read_metadata": {"deeptutor.services.config.model_catalog"},
    "skill_metadata_sources": {"deeptutor.services.skill.runtime"},
}
_STRICT_OWNERS = {
    "list_skills": {"deeptutor.services.skill.service"},
    "list_personas": {"deeptutor.services.persona.service"},
    "load_mcp_config": {
        "deeptutor.services.mcp.config",
        "deeptutor.services.workspace.resources",
    },
}


def metadata_boundary_violations(source: str, module: str) -> list[tuple[int, str]]:
    """Find permission-free API references outside the access and owner modules."""
    if (
        module == "deeptutor.access"
        or module.startswith("deeptutor.access.")
        or module == "tests"
        or module.startswith("tests.")
        or ".tests." in module
        or module.endswith(".tests")
    ):
        return []
    tree = ast.parse(source)
    aliases = {}

    def symbol(node):
        if isinstance(node, ast.Attribute):
            return node.attr
        if isinstance(node, ast.Name):
            return aliases.get(node.id, node.id)
        return ""

    # Resolve import and bound-method aliases before checking calls/references.
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                aliases[alias.asname or alias.name] = alias.name
    assignments = [node for node in ast.walk(tree) if isinstance(node, ast.Assign)]
    for _ in range(len(assignments) + 1):
        changed = False
        for node in assignments:
            name = symbol(node.value)
            for target in node.targets:
                if isinstance(target, ast.Name) and name and aliases.get(target.id) != name:
                    aliases[target.id] = name
                    changed = True
        if not changed:
            break

    violations = set()
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.ImportFrom):
            names = [alias.name for alias in node.names]
            if any(alias.name == "*" for alias in node.names) and node.module in {
                owner for owners in _METADATA_OWNERS.values() for owner in owners
            }:
                violations.add((node.lineno, "wildcard metadata import"))
        elif isinstance(node, (ast.Attribute, ast.Name)) and isinstance(node.ctx, ast.Load):
            names = [symbol(node)]
        for name in names:
            if name in _METADATA_OWNERS or name.endswith("_metadata_candidates"):
                if module not in _METADATA_OWNERS.get(name, set()):
                    violations.add((node.lineno, name))
        if isinstance(node, ast.Call):
            name = symbol(node.func)
            if (
                name in _STRICT_OWNERS
                and any(
                    kw.arg == "strict"
                    and not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
                    for kw in node.keywords
                )
                and module not in _STRICT_OWNERS[name]
            ):
                violations.add((node.lineno, f"{name}(strict=...)"))
    return sorted(violations)


class OwnerMetadataContract(Contract):
    """Restrict permission-free owner catalogs while preserving legacy imports."""

    def check(self, graph: ImportGraph, verbose: bool) -> ContractCheck:
        root = Path(__file__).resolve().parents[2]
        violations = []
        for module in sorted(graph.modules):
            path = root.joinpath(*module.split(".")).with_suffix(".py")
            if not path.is_file():
                path = root.joinpath(*module.split("."), "__init__.py")
            if not path.is_file():
                continue
            for line, name in metadata_boundary_violations(
                path.read_text(encoding="utf-8"), module
            ):
                violations.append(f"{module}:{line}: {name}")
        return ContractCheck(kept=not violations, metadata={"violations": violations})

    def render_broken_contract(self, check: ContractCheck) -> None:
        for violation in check.metadata["violations"]:
            output.print(f"{violation}: use deeptutor.access instead")
