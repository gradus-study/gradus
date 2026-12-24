# Modified by the Gradus project, 2026.
"""Scientific workflows: actual paper pixels, pinned code and abstention."""

import asyncio
import json

import httpx
import pytest

from deeptutor.services.research.primitives import ResearchError, arxiv_id, read_pdf
from deeptutor.tools.research_tools import (
    PreprintTool,
    ResearchAuditTool,
    audit_checks,
    literature,
)
from tests._support.pdf_fixtures import PDFBuilder
from tests.services.search.conftest import clock, web  # noqa: F401 - fixtures

ONE_PAPER = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/1706.03762v3</id><title>Known paper</title><summary>Primary author abstract.</summary><author><name>Known Author</name></author><published>2017-06-12</published><updated>2017-06-13</updated></entry></feed>"""


@pytest.fixture
def sources(web, monkeypatch):  # noqa: F811
    monkeypatch.setattr("deeptutor.tools.research_tools.WebServiceFacade", web.service)
    document = PDFBuilder()
    for number in range(3):
        page = document.add_page()
        page.text(
            (40, 802), f"Page {number + 1}: dropout = 0.1. Figure {number + 1}: source diagram."
        )
        page.rectangle((40, 70, 180, 120), color=(0, 0, 1))
    pdf = document.to_bytes()
    sha = "a" * 40

    def handler(request):
        if request.url.host == "export.arxiv.org":
            return httpx.Response(200, content=ONE_PAPER)
        if request.url.host == "arxiv.org":
            return httpx.Response(200, content=pdf)
        if "/commits/" in request.url.path:
            return httpx.Response(200, json={"sha": sha})
        if "/git/trees/" in request.url.path:
            return httpx.Response(
                200, json={"tree": [{"type": "blob", "mode": "100644", "path": "model.py"}]}
            )
        if "/contents/" in request.url.path:
            return httpx.Response(200, content=b"dropout = 0.2\n# Static source only\n")
        return httpx.Response(404)

    web.handler = handler
    return web, pdf


@pytest.mark.asyncio
async def test_audit_compares_real_quotes_against_pinned_code_and_never_claims_reproduction(
    sources,
):
    result = await ResearchAuditTool().execute(
        paper="1706.03762v3",
        repository="https://github.com/owner/repo",
        files=["model.py"],
        checks=[
            {
                "claim": "dropout default",
                "paper_quote": "dropout = 0.1",
                "file": "model.py",
                "code_quote": "dropout = 0.2",
                "expected": "0.1",
                "implemented": "0.2",
            },
            {
                "claim": "invented value",
                "paper_quote": "dropout = 0.9",
                "file": "model.py",
                "code_quote": "dropout = 0.2",
                "expected": "0.9",
                "implemented": "0.2",
            },
        ],
    )
    assert result.success
    data = json.loads(result.content)
    assert data["implementation"]["commit"] == "a" * 40
    assert data["implementation"]["execution"] == "not_run"
    assert data["checks"][0]["status"] == "candidate_discrepancy"
    assert data["checks"][1]["status"] == "unverified"
    assert any("ref=" + "a" * 40 in str(request.url) for request in sources[0].requests)


@pytest.mark.asyncio
async def test_figures_attach_actual_selected_pages_only_to_private_model_context(sources):
    result = await PreprintTool().execute(
        paper="1706.03762", action="figures", pages=[2, 3], _vision_supported=True
    )
    assert result.success
    data = json.loads(result.content)
    assert data["arxiv_id"] == "1706.03762v3"
    assert data["rendered_pages"] == [2, 3]
    assert result.model_message["content"][1]["image_url"]["url"].startswith(
        "data:image/png;base64,"
    )
    assert "base64" not in result.content and "base64" not in json.dumps(result.metadata)
    assert data["source_page_links"][0]["url"].endswith("1706.03762v3#page=2")
    without_vision = await PreprintTool().execute(paper="1706.03762", action="figures", pages=[2])
    assert without_vision.model_message is None
    assert "do not claim" in json.loads(without_vision.content)["visual_inspection"]


@pytest.mark.asyncio
async def test_recursive_literature_deduplicates_and_leaves_abstract_consensus_unverified(sources):
    result = await literature("attention", ["attention counterexample"])
    assert len(result["searches"]) == 2
    assert len(result["papers"]) == 1
    assert result["comparative_matrix"][0]["agreement"] == "requires_full_text_comparison"
    assert result["comparative_matrix"][0]["contention"] == "requires_full_text_comparison"


@pytest.mark.parametrize(
    "value",
    [
        "https://arxiv.org.evil.test/abs/1706.03762",
        "https://arxiv.org/abs/1706.03762?token=secret",
        "../../paper.pdf",
        "https://127.0.0.1/abs/1706.03762",
    ],
)
def test_preprint_identifiers_reject_noncanonical_targets(value):
    with pytest.raises(ResearchError):
        arxiv_id(value)


def test_version_and_legacy_archive_identity_is_preserved():
    assert arxiv_id("https://arxiv.org/pdf/hep-th/9901001v2.pdf") == "hep-th/9901001v2"


def test_pdf_page_budget_rejects_invalid_or_huge_selections(sources):
    with pytest.raises(ResearchError):
        read_pdf(sources[1], [0], True)
    with pytest.raises(ResearchError):
        read_pdf(sources[1], [1] * 21, True)


def test_numeric_comparison_preserves_semantic_uncertainty():
    paper = {"pages": [{"page": 1, "text": "weight 0.1"}]}
    code = {
        "files": [
            {
                "path": "a.py",
                "status": "read",
                "text": "weight = 1e-1",
                "url": "https://example.test/a",
            }
        ]
    }
    row = audit_checks(
        paper,
        code,
        [
            {
                "paper_quote": "weight 0.1",
                "file": "a.py",
                "code_quote": "weight = 1e-1",
                "expected": "0.1",
                "implemented": "1e-1",
            }
        ],
    )[0]
    assert row["status"] == "values_match"
    assert "units" in row["interpretation"]


def test_figure_discovery_prefers_caption_pages_and_blank_text_stays_unknown():
    document = PDFBuilder()
    document.add_page().text((40, 802), "Introduction without a figure.")
    document.add_page().text((40, 802), "Figure 1: original vector diagram.")
    document.add_page()
    data, images = read_pdf(document.to_bytes(), None, True)
    assert data["rendered_pages"] == [2]
    assert len(images) == 1
    blank, _ = read_pdf(document.to_bytes(), [3], False)
    assert blank["text_status"] == "no_extractable_text" and blank["partial"]


def test_damaged_pdf_cannot_be_reported_as_primary_page_evidence():
    with pytest.raises(ResearchError, match="unreadable"):
        read_pdf(b"%PDF-1.7 damaged", [1], False)


def test_other_accounts_do_not_borrow_deployment_github_credentials(
    web,  # noqa: F811
    monkeypatch,
    make_user,
):
    from deeptutor.access.account import account_context

    monkeypatch.setattr("deeptutor.tools.research_tools.WebServiceFacade", web.service)
    monkeypatch.setenv("GITHUB_TOKEN", "deployment-private-token")
    document = PDFBuilder()
    document.add_page().text((40, 802), "Text.")
    web.handler = lambda request: (
        httpx.Response(200, content=ONE_PAPER)
        if request.url.path == "/api/query"
        else httpx.Response(200, content=document.to_bytes())
        if request.url.host == "arxiv.org"
        else httpx.Response(500)
    )
    sent = {}
    for role in ("user", "admin"):
        web.requests.clear()
        with account_context(make_user(f"research-{role}", role=role).id):
            result = asyncio.run(
                ResearchAuditTool().execute(
                    paper="1706.03762", repository="https://github.com/owner/repo"
                )
            )
        assert result.success is False and "deployment-private-token" not in result.content
        sent[role] = [(r.url.host, r.headers.get("authorization")) for r in web.requests]
    assert sent["user"][-1] == ("api.github.com", None)
    assert sent["admin"][-1] == ("api.github.com", "Bearer deployment-private-token")
    assert {token for host, token in sent["admin"] if host != "api.github.com"} == {None}
