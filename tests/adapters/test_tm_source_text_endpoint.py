"""Synthetic parser artifacts -> published retrieval index -> real HTTP endpoint."""

from io import BytesIO
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from deeptutor.adapters.tm_service import source_text
from deeptutor.adapters.tm_service.retrieval_endpoint import mount_tm_retrieval
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantSigner
from deeptutor.core.errors import AccessError
from deeptutor.multi_user.models import KnowledgeResource
from deeptutor.services.parsing import cache
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.fulltext_index.storage import (
    write_parse_signatures,
)
from deeptutor.services.rag.source_pages import parse_artifacts_dir, source_digest
from tests._support.library_seed import seed_library
from tests._support.pdf_fixtures import PDFBuilder

SECRET = "synthetic-source-text-secret-0123456789"
TOKEN = "synthetic-source-text-token-0123456789"
ROUTE = "/internal/tm/source/text"


@pytest.fixture
def endpoint(tmp_path, monkeypatch, explicit_account, library_search):
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    cache_root = tmp_path / "parse_cache"
    documents = (
        ("short.pdf", 3),
        ("long.pdf", 21),
        ("figures.pdf", 3),
        ("empty-pages.pdf", 5),
        ("duplicate-headings.pdf", 3),
    )
    image = BytesIO()
    Image.new("RGB", (16, 16), "blue").save(image, format="PNG")
    for name, count in documents:
        path = raw / name
        with PDFBuilder() as pdf:
            for index in range(count):
                page = pdf.add_page()
                if name == "empty-pages.pdf":
                    if index in (1, 4):
                        continue
                    if index == 2:
                        page.image((72, 72, 172, 172), stream=image.getvalue())
                        continue
                page.text((72, 72), f"Synthetic {name} page {index}")
            pdf.write(path)
        digest = cache.source_hash_from_path(path)
        work = cache.signature_dir(cache_root, digest, "synthetic-signature")
        work.mkdir(parents=True)
        (work / "images").mkdir()
        (work / "images" / "synthetic.png").write_bytes(image.getvalue())
        blocks = []
        for index in range(count):
            if name == "empty-pages.pdf":
                if index in (1, 4):
                    # Blank physical pages have no parser records.
                    continue
                if index == 2:
                    blocks.append(
                        dict(
                            page_idx=index,
                            type="image",
                            img_path="images/synthetic.png",
                            bbox=[72, 72, 172, 172],
                            image_caption=[],
                            image_footnote=[],
                        )
                    )
                    continue
            blocks.extend(
                [
                    {
                        "page_idx": index,
                        "type": "text",
                        "text": (
                            "Repeated section"
                            if name == "duplicate-headings.pdf" and index in (0, 2)
                            else f"Section {index}"
                        ),
                        "text_level": 2 if index == 2 else 1,
                    },
                    {
                        "page_idx": index,
                        "type": "text",
                        "text": f"Complete page {index}: $x={index}$.",
                    },
                ]
            )
            if name == "figures.pdf":
                blocks.append(
                    dict(
                        page_idx=index,
                        type="image",
                        img_path="images/synthetic.png",
                        bbox=[72, 72, 172, 172],
                        image_caption=[f"Figure {index}"],
                        image_footnote=[],
                    )
                )
        (work / "doc.md").write_text("Synthetic parse")
        (work / "doc_content_list.json").write_text(json.dumps(blocks))
        cache.write_manifest(
            work, dict(engine="mineru", signature="synthetic-signature", source_hash=digest)
        )
    pdfs = {name: (raw / name).read_bytes() for name, _count in documents}
    seed_library(
        base / "books",
        library_search.fresh_label(),
        {name: "Synthetic service registration" for name, _count in documents},
    )
    for name, content in pdfs.items():
        (raw / name).write_bytes(content)
    converter = FulltextIndex(str(base), cache_root=cache_root)
    for name, _count in documents:
        assert converter._load_mineru_pages(raw / name, base / "books") is not None
    write_parse_signatures(
        parse_artifacts_dir(base / "books"),
        {
            name: {
                "source_digest": source_digest(raw / name),
                "engine": "mineru",
                "parser_signature": "synthetic-signature",
            }
            for name, _count in documents
        },
    )
    resource = KnowledgeResource(id="admin:kb:books", name="books", base_dir=base, source="admin")
    monkeypatch.setattr(source_text, "resolve_kb", lambda name: resource)
    app = FastAPI()
    assert mount_tm_retrieval(
        app,
        {
            "TM_RETRIEVAL_SECRET": SECRET,
            "TM_RETRIEVAL_TOKEN": TOKEN,
        },
    )
    grant = RetrievalGrantSigner(SECRET).issue(explicit_account.id, "", ["books"], "turn", 300)
    body = dict(
        schema_version="dt.source_text.v2",
        turn_id="turn",
        user_id=explicit_account.id,
        grant=grant,
        material=dict(kind="library", kb_name="books", document_key="short.pdf"),
        range=dict(kind="all"),
    )
    with TestClient(app) as client:
        yield client, body


def post(endpoint, **patch):
    client, body = endpoint
    return client.post(ROUTE, json={**body, **patch}, headers={"Authorization": f"Bearer {TOKEN}"})


@pytest.mark.parametrize(
    "scope,indices",
    [
        ({"kind": "all"}, [0, 1, 2]),
        ({"kind": "pages", "page_start": 1, "page_end": 3}, [1, 2]),
        ({"kind": "section", "heading": "Section 1"}, [1, 2]),
        ({"kind": "section", "heading": "Section 2"}, [2]),
    ],
)
def test_complete_ranges(endpoint, scope, indices):
    response = post(endpoint, range=scope)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["reason_code"] == "returned", result
    assert [p["page_index"] for p in result["pages"]] == indices
    assert [p["text"] for p in result["pages"]] == [
        f"Section {i}\n\nComplete page {i}: $x={i}$." for i in indices
    ]
    if scope["kind"] == "section":
        assert result["section_heading"] == scope["heading"]


@pytest.mark.parametrize(
    "scope,indices",
    [
        ({"kind": "all"}, [0, 1, 2, 3, 4]),
        ({"kind": "pages", "page_start": 1, "page_end": 3}, [1, 2]),
    ],
)
def test_blank_and_image_only_pages_keep_empty_text(endpoint, scope, indices):
    response = post(
        endpoint,
        material=dict(kind="library", kb_name="books", document_key="empty-pages.pdf"),
        range=scope,
        include_page_images=True,
        image_max_side=100,
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["reason_code"] == "returned", result
    assert result["material"]["page_count"] == 5
    assert [p["page_index"] for p in result["pages"]] == indices
    assert [p["page"] for p in result["pages"]] == [str(i + 1) for i in indices]
    assert [p["text"] for p in result["pages"]] == [
        "" if i in (1, 2, 4) else f"Section {i}\n\nComplete page {i}: $x={i}$." for i in indices
    ]
    assert [p["page_index"] for p in result["pages"] if "image" in p] == [2]


def test_page_end_exceeding_material_is_bad_request(endpoint):
    response = post(endpoint, range=dict(kind="pages", page_start=0, page_end=4))
    assert response.status_code == 400, response.text


def test_duplicate_section_heading_is_bad_request(endpoint):
    response = post(
        endpoint,
        material=dict(kind="library", kb_name="books", document_key="duplicate-headings.pdf"),
        range=dict(kind="section", heading="Repeated section"),
    )
    assert response.status_code == 400, response.text


def test_refusals_and_attachment(endpoint, monkeypatch):
    assert (
        post(
            endpoint, material=dict(kind="library", kb_name="books", document_key="long.pdf")
        ).json()["reason_code"]
        == "too_long"
    )
    assert (
        post(endpoint, material=dict(kind="attachment", session_id="s", attachment_id="a")).json()[
            "reason_code"
        ]
        == "not_readable"
    )
    unknown = post(
        endpoint, material=dict(kind="library", kb_name="books", document_key="missing.pdf")
    ).json()
    assert unknown["reason_code"] == "not_readable"
    monkeypatch.setattr(
        source_text, "resolve_kb", lambda name: (_ for _ in ()).throw(AccessError(403, "denied"))
    )
    assert post(endpoint).json() == unknown


def test_replaced_version_is_rejected(endpoint):
    response = post(endpoint, schema_version="dt.source_text.v1")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unsupported_schema_version"


def test_transport_auth_and_validation(endpoint):
    client, body = endpoint
    assert client.post(ROUTE, json=body).status_code == 401
    assert post(endpoint, grant="invalid").status_code == 403
    assert post(endpoint, turn_id="other").status_code == 403
    assert post(endpoint, user_id="other").status_code == 403
    assert (
        post(
            endpoint, material=dict(kind="library", kb_name="ungranted", document_key="short.pdf")
        ).json()["reason_code"]
        == "not_readable"
    )
    assert post(endpoint, range=dict(kind="pages", page_start=2, page_end=1)).status_code == 400
    assert post(endpoint, range=dict(kind="section", heading="absent")).status_code == 400


def test_authorization_dependency_failure_is_unavailable(endpoint, monkeypatch):
    monkeypatch.setattr(
        source_text,
        "resolve_kb",
        lambda name: (_ for _ in ()).throw(AccessError(503, "unavailable")),
    )
    assert post(endpoint).json()["reason_code"] == "dependency_unavailable"


def test_long_material_is_refused_even_for_one_page(endpoint):
    result = post(
        endpoint,
        material=dict(kind="library", kb_name="books", document_key="long.pdf"),
        range=dict(kind="pages", page_start=0, page_end=1),
    ).json()
    assert result["reason_code"] == "too_long"
    assert result["page_count"] == 21


def test_images_respect_cap_and_size(endpoint):
    result = post(
        endpoint,
        material=dict(kind="library", kb_name="books", document_key="figures.pdf"),
        include_page_images=True,
        max_page_images=1,
        image_max_side=100,
    ).json()
    assert result["reason_code"] == "returned", result
    assert len(result["pages"]) == 3
    images = [p["image"] for p in result["pages"] if "image" in p]
    assert len(images) == 1
    assert max(images[0]["width"], images[0]["height"]) <= 100
    assert result["images_omitted"] == 2


def test_library_page_images_can_be_turned(endpoint):
    options = dict(
        material=dict(kind="library", kb_name="books", document_key="figures.pdf"),
        include_page_images=True,
        max_page_images=1,
        image_max_side=100,
    )
    images = []
    for rotation in (0, 90):
        pages = post(endpoint, **options, image_rotation=rotation).json()["pages"]
        images.append(next(p["image"] for p in pages if "image" in p))
    upright, turned = images
    assert upright["width"] != upright["height"]
    assert (turned["width"], turned["height"]) == (upright["height"], upright["width"])


def test_missing_published_parse_never_reparses(endpoint, tmp_path, monkeypatch):
    import deeptutor.services.parsing as parsing

    monkeypatch.setattr(parsing, "get_parse_service", lambda: pytest.fail("must not reparse"))
    # Leave only an artifact of another signature: fallback must not serve it.
    root = tmp_path / "parse_cache" / "tm_blocks"
    for path in root.glob("*/synthetic-signature/*.json"):
        other = path.parent.parent / "another-signature"
        other.mkdir(exist_ok=True)
        payload = json.loads(path.read_text())
        payload["source"]["parser_signature"] = "another-signature"
        (other / path.name).write_text(json.dumps(payload))
        path.unlink()
    assert post(endpoint).json()["reason_code"] == "dependency_unavailable"
