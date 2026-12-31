"""Exercise the real configured contracts on synthetic import graphs."""
# MIT-licensed project file (not derived from DeepTutor sources).

import tomllib

import grimp
from importlinter import configuration
from importlinter.domain.helpers import MissingImport
import pytest

from scripts.checks.context_scope import ROOT, context_for_path, load_contexts
from scripts.checks.import_boundaries import ContextForbiddenContract, SessionAcademicContract

pytestmark = pytest.mark.no_account

CONFIG = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"][
    "importlinter"
]
#: The context-boundary rules; the access facade rule
#: shares the contract type but guards a different boundary and has its own tests.
CONTEXT_RULE_IDS = ("academic-to-evidence", "evidence-to-academic", "contexts-to-session")
RULES = [rule for rule in CONFIG["contracts"] if rule.get("id") in CONTEXT_RULE_IDS]
SESSION_RULE = next(
    rule for rule in CONFIG["contracts"] if rule.get("id") == "session-academic-boundary"
)
# Known edges: removals are allowed, new edges require boundary review.
SESSION_BASELINE = {
    "deeptutor.services.session.turns.request_preparer -> deeptutor.learning.session_mode",
    "deeptutor.learning.assessment -> deeptutor.services.session",
    "deeptutor.learning.topic_materials -> deeptutor.services.session",
    "deeptutor.learning.topic_materials -> deeptutor.services.session.source_inventory",
}
CATALOG_RULE = next(
    rule for rule in CONFIG["contracts"] if rule.get("id") == "learning-to-evidence-catalog"
)
configuration.configure()


def graph_for_config():
    """Build only package nodes, without importing or reading product modules."""
    graph = grimp.ImportGraph()
    for rule in [*RULES, CATALOG_RULE, SESSION_RULE]:
        for field in (
            "source_modules",
            "forbidden_modules",
            "excluded_sources",
            "excluded_targets",
            "public_modules",
            "session_modules",
            "academic_modules",
            "academic_exclusions",
            "session_public_modules",
            "academic_public_modules",
        ):
            for module in rule.get(field, []):
                parts = module.split(".")
                for length in range(1, len(parts) + 1):
                    graph.add_module(".".join(parts[:length]))
    return graph


@pytest.mark.parametrize(
    ("source", "target", "allowed"),
    [
        ("deeptutor.learning.new_module", "deeptutor.services.rag.new_internal", False),
        ("deeptutor.services.rag.new_module", "deeptutor.learning.new_internal", False),
        ("deeptutor.learning.qbank.new_module", "deeptutor.learning.new_internal", False),
        (
            "deeptutor.capabilities.mastery.new_module",
            "deeptutor.services.session.new_internal",
            False,
        ),
        ("deeptutor.services.rag.new_module", "deeptutor.services.session.new_internal", False),
        ("deeptutor.learning.new_module", "deeptutor.services.rag", True),
        ("deeptutor.learning.new_module", "deeptutor.services.kb_catalog.books", True),
        ("deeptutor.services.rag.new_module", "deeptutor.learning.service", True),
        ("deeptutor.learning.qbank.new_module", "deeptutor.services.rag.new_internal", True),
        ("deeptutor.learning.new_module", "deeptutor.learning.new_internal", True),
        ("deeptutor.learning.new_module", "deeptutor.services.session", False),
        ("deeptutor.learning.new_module", "deeptutor.services.kb_catalog.books_private", False),
        *[
            (source, target, allowed)
            for adapter in ("learner_record", "learner_record_detail")
            for source, target, allowed in (
                (
                    f"deeptutor.adapters.tm_service.{adapter}",
                    "deeptutor.adapters.tm_service.retrieval_grant",
                    False,
                ),
                (
                    f"deeptutor.adapters.tm_service.{adapter}",
                    "deeptutor.learning.service",
                    True,
                ),
                (
                    "deeptutor.adapters.tm_service.retrieval_endpoint",
                    f"deeptutor.adapters.tm_service.{adapter}",
                    False,
                ),
            )
        ],
    ],
)
def test_configured_boundary(source, target, allowed):
    graph = graph_for_config()
    graph.add_module(source)
    graph.add_module(target)
    graph.add_import(
        importer=source, imported=target, line_number=1, line_contents=f"import {target}"
    )
    checks = []
    for rule in [*RULES, SESSION_RULE]:
        options = {**rule, "allow_indirect_imports": "true", "ignore_imports": []}
        contract_type = (
            SessionAcademicContract
            if rule["type"] == "session-academic"
            else ContextForbiddenContract
        )
        contract = contract_type(rule["name"], {"root_packages": ["deeptutor"]}, options)
        checks.append(contract.check(graph, verbose=False).kept)
    assert all(checks) == allowed


def test_config_covers_every_mapped_python_file():
    contexts = load_contexts(ROOT / "contexts.yml")
    academic, evidence, session = RULES

    def covered(module, roots):
        return any(module == root or module.startswith(root + ".") for root in roots)

    for path in (ROOT / "deeptutor").rglob("*.py"):
        relative = path.relative_to(ROOT).as_posix()
        if "tests" in path.parts:
            continue
        owner = context_for_path(relative, contexts)
        if owner not in ("学务", "证据"):
            continue
        module = relative[:-3].replace("/", ".").removesuffix(".__init__")
        rule = academic if owner == "学务" else evidence
        assert covered(module, rule["source_modules"]), relative
        assert not covered(module, rule.get("excluded_sources", [])), relative
        if owner == "学务":
            assert covered(module, SESSION_RULE["academic_modules"]), relative
            assert not covered(module, SESSION_RULE["academic_exclusions"]), relative
            assert not covered(module, session["source_modules"]), relative
        else:
            assert covered(module, session["source_modules"]), relative
            assert not (
                covered(module, SESSION_RULE["academic_modules"])
                and not covered(module, SESSION_RULE["academic_exclusions"])
            ), relative


def test_baseline_is_exact_dated_and_within_limit():
    content = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    baseline = [edge for rule in RULES for edge in rule.get("ignore_imports", [])]
    assert [len(rule.get("ignore_imports", [])) for rule in RULES] == [4, 9, 0]
    assert len(baseline) == 13
    assert len(baseline) <= 60
    assert not any("*" in edge for edge in baseline)
    for edge in baseline:
        lines = [line for line in content.splitlines() if f'"{edge}"' in line]
        assert lines


@pytest.mark.parametrize(
    ("source", "target", "allowed"),
    [
        ("deeptutor.services.session.new_module", "deeptutor.learning.internal", False),
        ("deeptutor.services.session.new_module", "deeptutor.learning", False),
        ("deeptutor.learning.new_module", "deeptutor.services.session", False),
        ("deeptutor.learning.new_module", "deeptutor.services.session.ports", True),
        ("deeptutor.learning.new_module", "deeptutor.services.session.events", True),
        ("deeptutor.learning.new_module", "deeptutor.services.session.ports.internal", False),
        ("deeptutor.learning.new_module", "deeptutor.services.session.events.internal", False),
        ("deeptutor.services.session.new_module", "deeptutor.learning.turn_hooks", True),
        ("deeptutor.services.session.new_module", "deeptutor.learning.service", True),
        ("deeptutor.services.session.new_module", "deeptutor.adapters.tm_service.snapshot", True),
        ("deeptutor.services.session.new_module", "deeptutor.learning.turn_hooks.internal", False),
        ("deeptutor.services.session.new_module", "deeptutor.learning.service.internal", False),
        ("deeptutor.learning.new_module", "deeptutor.learning.internal", True),
        ("deeptutor.services.session.new_module", "deeptutor.services.session.internal", True),
        # Evidence exclusions apply in both directions; its own rules stay active.
        ("deeptutor.learning.qbank.new_module", "deeptutor.services.session.internal", True),
        ("deeptutor.services.session.new_module", "deeptutor.learning.qbank.internal", True),
        ("deeptutor.learning.tests.test_new", "deeptutor.services.session.internal", True),
        *[
            (source, target, allowed)
            for adapter in ("learner_record", "learner_record_detail")
            for source, target, allowed in (
                (
                    f"deeptutor.adapters.tm_service.{adapter}",
                    "deeptutor.services.session.internal",
                    False,
                ),
                (
                    f"deeptutor.adapters.tm_service.{adapter}",
                    "deeptutor.services.session.ports",
                    True,
                ),
                (
                    "deeptutor.services.session.new_module",
                    f"deeptutor.adapters.tm_service.{adapter}",
                    False,
                ),
            )
        ],
        *[
            (f"deeptutor.api.routers.{router}", "deeptutor.services.session.internal", False)
            for router in (
                "courses",
                "mastery_path",
                "course_map",
                "dashboard",
            )
        ],
    ],
)
def test_session_academic_directions(source, target, allowed):
    graph = graph_for_config()
    graph.add_module(source)
    graph.add_module(target)
    graph.add_import(
        importer=source, imported=target, line_number=1, line_contents=f"import {target}"
    )
    contract = SessionAcademicContract(
        SESSION_RULE["name"],
        {"root_packages": ["deeptutor"]},
        {**SESSION_RULE, "allow_indirect_imports": "true", "ignore_imports": []},
    )
    # The contract must not retain expanded state between invocations.
    assert contract.check(graph, verbose=False).kept == allowed
    assert contract.check(graph, verbose=False).kept == allowed


def test_session_baseline_is_exact_dated_and_shrink_only():
    assert SESSION_RULE["session_modules"] == ["deeptutor.services.session"]
    assert set(SESSION_RULE["academic_modules"]) == set(RULES[0]["source_modules"]) | {
        f"deeptutor.api.routers.{router}"
        for router in (
            "courses",
            "mastery_path",
            "course_map",
            "dashboard",
        )
    }
    assert SESSION_RULE["academic_exclusions"] == RULES[0]["excluded_sources"]
    assert SESSION_RULE["session_public_modules"] == [
        "deeptutor.services.session.events",
        "deeptutor.services.session.ports",
    ]
    assert SESSION_RULE["academic_public_modules"] == [
        "deeptutor.learning.turn_hooks",
        "deeptutor.learning.service",
        "deeptutor.adapters.tm_service.snapshot",
    ]
    baseline = SESSION_RULE["ignore_imports"]
    assert len(baseline) == len(set(baseline)) == 4
    assert set(baseline) <= SESSION_BASELINE
    content = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for edge in baseline:
        assert not any(char in edge for char in "*?")
        assert any(f'"{edge}"' in line and "# missing " in line for line in content.splitlines())
    # Old rule preserves all evidence sources and has no academic exemption.
    assert set(RULES[2]["source_modules"]) == set(RULES[1]["source_modules"])
    assert not RULES[2].get("excluded_sources")
    assert not RULES[2]["ignore_imports"]


def test_session_baseline_ignores_both_directions_and_reports_stale_edges():
    graph = graph_for_config()
    for edge in SESSION_RULE["ignore_imports"]:
        source, target = edge.split(" -> ")
        graph.add_module(source)
        graph.add_module(target)
        graph.add_import(
            importer=source, imported=target, line_number=1, line_contents=f"import {target}"
        )
    contract = SessionAcademicContract(
        SESSION_RULE["name"],
        {"root_packages": ["deeptutor"]},
        {**SESSION_RULE, "allow_indirect_imports": "true"},
    )
    check = contract.check(graph, verbose=False)
    assert check.kept
    assert check.ignored_import_count == 4
    # An approved caller still cannot acquire a different session operation.
    unapproved = graph_for_config()
    for source, target in (
        ("deeptutor.learning.topic_materials", "deeptutor.services.session.new_internal"),
        ("deeptutor.services.session.new_module", "deeptutor.learning.internal"),
    ):
        unapproved.add_module(source)
        unapproved.add_module(target)
        unapproved.add_import(
            importer=source, imported=target, line_number=1, line_contents=f"import {target}"
        )
    strict = SessionAcademicContract(
        SESSION_RULE["name"],
        {"root_packages": ["deeptutor"]},
        {**SESSION_RULE, "ignore_imports": [], "allow_indirect_imports": "true"},
    )
    broken = strict.check(unapproved, verbose=False)
    assert not broken.kept
    assert len(broken.metadata["invalid_chains"]) == 2
    # A stale exact exemption fails rather than silently remaining available.
    with pytest.raises(MissingImport, match="No matches for ignored import"):
        contract.check(graph, verbose=False)


@pytest.mark.parametrize(
    ("source", "target", "allowed"),
    [
        ("deeptutor.learning.course_books", "deeptutor.evidence.catalog", True),
        ("deeptutor.learning.course_draft", "deeptutor.evidence.catalog", True),
        ("deeptutor.learning.new_module", "deeptutor.evidence.catalog.private", False),
        ("deeptutor.learning.new_module", "deeptutor.evidence", False),
        ("deeptutor.learning.new_module", "deeptutor.services.kb_catalog.books", False),
        ("deeptutor.learning.new_module", "deeptutor.services.rag", False),
        ("deeptutor.learning.new_module", "deeptutor.tools.rag_tool", False),
        (
            "deeptutor.learning.new_module",
            "deeptutor.adapters.tm_service.retrieval_endpoint",
            False,
        ),
        ("deeptutor.learning.new_module", "deeptutor.knowledge.new_internal", False),
        ("deeptutor.learning.new_module", "deeptutor.services.parsing.new_internal", False),
        ("deeptutor.learning.new_module", "deeptutor.services.ocr_incremental.new_internal", False),
        ("deeptutor.learning.course_draft", "deeptutor.services.rag.new_internal", False),
        ("deeptutor.learning.qbank.new_module", "deeptutor.services.rag.new_internal", True),
        ("deeptutor.learning.exercise_index", "deeptutor.services.rag.new_internal", True),
        ("deeptutor.learning.lesson_evidence", "deeptutor.services.rag.new_internal", True),
    ],
)
def test_learning_catalog_boundary(source, target, allowed):
    graph = graph_for_config()
    graph.add_module(source)
    graph.add_module(target)
    graph.add_import(
        importer=source, imported=target, line_number=1, line_contents=f"import {target}"
    )
    options = {**CATALOG_RULE, "allow_indirect_imports": "true", "ignore_imports": []}
    contract = ContextForbiddenContract(
        CATALOG_RULE["name"], {"root_packages": ["deeptutor"]}, options
    )
    assert contract.check(graph, verbose=False).kept == allowed


def test_catalog_baseline_is_empty():
    """Academic affairs reads evidence only through the public catalog."""
    assert CATALOG_RULE["ignore_imports"] == []
