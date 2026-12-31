# Modified by the Gradus project, 2026.
"""Office preview conversion and its local-file URL boundary."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest
from starlette.datastructures import QueryParams

from deeptutor.api.routers import file_preview, outputs
from deeptutor.services import office_preview
from deeptutor.services.path_service import PathService


def _request(query: str = "") -> SimpleNamespace:
    return SimpleNamespace(query_params=QueryParams(query), headers={})


def _file_preview_routes(app):
    """Materialize lazily-included routers (new-fastapi ``_IncludedRouter``).

    Recent FastAPI turns ``include_router`` into lazy wrappers carrying the
    prefix and router-level dependencies in ``include_context``; flatten them
    without loading the full application.
    """
    flattened = []
    for route in app.routes:
        nested = getattr(route, "original_router", None)
        if nested is None:
            if getattr(route, "path", "") == "/api/file-preview/pdf":
                flattened.append(SimpleNamespace(dependencies=list(route.dependant.dependencies)))
            continue
        ctx = getattr(route, "include_context", None)
        prefix = str(getattr(ctx, "prefix", "") or "")
        router_deps = list(getattr(ctx, "dependencies", None) or [])
        for inner in nested.routes:
            if prefix + str(getattr(inner, "path", "")) != "/api/file-preview/pdf":
                continue
            deps = list(inner.dependant.dependencies) + router_deps
            flattened.append(SimpleNamespace(dependencies=deps))
    return flattened


@pytest.mark.parametrize("lazy", [False, True])
def test_file_preview_route_normalizer_keeps_auth_dependency(lazy: bool) -> None:
    from fastapi import Depends

    from deeptutor.api.routers.auth import require_auth

    eager_dependency = SimpleNamespace(call=require_auth)
    if lazy:
        inner = SimpleNamespace(path="/pdf", dependant=SimpleNamespace(dependencies=[]))
        route = SimpleNamespace(
            original_router=SimpleNamespace(routes=[inner]),
            include_context=SimpleNamespace(
                prefix="/api/file-preview", dependencies=[Depends(require_auth)]
            ),
        )
    else:
        route = SimpleNamespace(
            path="/api/file-preview/pdf",
            dependant=SimpleNamespace(dependencies=[eager_dependency]),
        )

    normalized = _file_preview_routes(SimpleNamespace(routes=[route]))
    assert len(normalized) == 1
    assert any(
        (getattr(dependency, "call", None) or getattr(dependency, "dependency", None))
        is require_auth
        for dependency in normalized[0].dependencies
    )


def test_preview_route_requires_authentication(monkeypatch) -> None:
    from deeptutor.api.main import app
    from deeptutor.api.routers import auth

    routes = _file_preview_routes(app)
    assert len(routes) == 2  # GET source and POST uploaded bytes

    def _dep_call(dependency):
        # Route-level deps are Dependant objects (.call); router-level deps
        # coming from include_context are raw Depends (.dependency).
        return getattr(dependency, "call", None) or getattr(dependency, "dependency", None)

    assert all(
        any(_dep_call(dependency) is auth.require_auth for dependency in route.dependencies)
        for route in routes
    )
    response = TestClient(app).get(
        "/api/file-preview/pdf", params={"source": "/files/outputs/report.docx"}
    )
    assert response.status_code == 401


def test_source_url_must_be_local_and_retired_workspace_scope_is_rejected(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "report.docx"
    source.write_bytes(b"office")
    seen: list[str] = []

    def resolve(path: str, _query: dict) -> tuple[Path, str]:
        seen.append(path)
        return source, source.name

    monkeypatch.setattr(file_preview, "_resolve_authorized_file", resolve)
    monkeypatch.setattr(file_preview, "_cache_dir", lambda: tmp_path / "cache")
    with pytest.raises(file_preview.HTTPException) as external:
        file_preview._source_path("https://elsewhere.test/report.docx", _request())
    assert external.value.status_code == 400
    with pytest.raises(file_preview.HTTPException) as source_scope:
        file_preview._source_path(
            "/files/outputs/report.docx?dt_workspace=one", _request("dt_workspace=two")
        )
    assert source_scope.value.status_code == 400
    with pytest.raises(file_preview.HTTPException) as request_scope:
        file_preview._source_path(
            "/files/outputs/%E6%8A%A5%E5%91%8A.docx",
            _request("dt_workspace="),
        )
    assert request_scope.value.status_code == 400
    assert seen == []


def test_source_allowlist_and_output_traversal(monkeypatch, tmp_path: Path) -> None:
    path_service = PathService(tmp_path)
    allowed = tmp_path / "user/workspace/chat/chat/turn-1/exec/report.docx"
    allowed.parent.mkdir(parents=True)
    allowed.write_bytes(b"office")
    outside = tmp_path / "etc/passwd"
    outside.parent.mkdir()
    outside.write_bytes(b"secret")
    monkeypatch.setattr(outputs, "_request_path_service", lambda: path_service)
    monkeypatch.setattr(file_preview, "_cache_dir", lambda: tmp_path / "cache")

    resolved = file_preview._source_path(
        "/files/outputs/workspace/chat/chat/turn-1/exec/report.docx", _request()
    )
    assert resolved == (allowed, "report.docx", tmp_path / "cache")
    with pytest.raises(file_preview.HTTPException) as unsupported:
        file_preview._source_path("/etc/passwd", _request())
    assert unsupported.value.status_code == 400
    with pytest.raises(file_preview.HTTPException) as traversal:
        file_preview._source_path("/files/outputs/%2E%2E/%2E%2E/etc/passwd", _request())
    assert traversal.value.status_code == 404


def test_library_preview_resolves_the_registered_document_id(monkeypatch, tmp_path: Path) -> None:
    from deeptutor.api.routers import knowledge

    source = tmp_path / "renamed" / "deck.pptx"
    source.parent.mkdir()
    source.write_bytes(b"presentation")
    seen: list[tuple[str, str]] = []

    def resolve(kb_name: str, document_id: str):
        seen.append((kb_name, document_id))
        return tmp_path, source, "renamed/deck.pptx"

    monkeypatch.setattr(knowledge, "_resolve_kb_dir_and_document_file_or_404", resolve)
    target, filename = file_preview._resolve_authorized_file(
        "/api/knowledge-bases/shared/documents/doc-stable-1/file",
        {"resource_library": ["true"]},
    )

    assert target == source
    assert filename == "deck.pptx"
    assert seen == [("shared", "doc-stable-1")]


def test_get_and_post_return_pdf(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "report.docx"
    source.write_bytes(b"office")
    monkeypatch.setattr(
        file_preview, "_resolve_authorized_file", lambda _path, _query: (source, source.name)
    )
    monkeypatch.setattr(file_preview, "_cache_dir", lambda: tmp_path / "cache")

    async def render(data: bytes, filename: str, _cache_dir: Path) -> bytes:
        assert data == b"office"
        assert filename == "report.docx"
        return b"%PDF-1.7\npreview"

    monkeypatch.setattr(file_preview, "render_office_pdf", render)
    app = FastAPI()
    app.include_router(file_preview.router, prefix="/api/file-preview")
    client = TestClient(app)

    fetched = client.get("/api/file-preview/pdf", params={"source": "/files/outputs/report.docx"})
    assert fetched.status_code == 200
    assert fetched.headers["content-type"] == "application/pdf"
    assert fetched.content.startswith(b"%PDF-")
    assert "inline" in fetched.headers["content-disposition"]

    uploaded = client.post(
        "/api/file-preview/pdf",
        files={"file": ("report.docx", b"office", "application/octet-stream")},
    )
    assert uploaded.status_code == 200
    assert uploaded.content == fetched.content

    async def unavailable(_data: bytes, _filename: str, _cache_dir: Path) -> bytes:
        raise office_preview.OfficePreviewUnavailable("LibreOffice is not installed")

    monkeypatch.setattr(file_preview, "render_office_pdf", unavailable)
    assert (
        client.get(
            "/api/file-preview/pdf", params={"source": "/files/outputs/report.docx"}
        ).status_code
        == 503
    )


def test_ordinary_preview_preserves_authorized_source_resolution(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "report.docx"
    source.write_bytes(b"office")
    monkeypatch.setattr(
        file_preview, "_resolve_authorized_file", lambda _path, _query: (source, source.name)
    )
    monkeypatch.setattr(file_preview, "_cache_dir", lambda: tmp_path / "cache")

    async def render(_data: bytes, _filename: str, _cache_dir: Path) -> bytes:
        return b"%PDF-1.7\npreview"

    monkeypatch.setattr(file_preview, "render_office_pdf", render)

    app = FastAPI()
    app.include_router(file_preview.router, prefix="/api/file-preview")
    client = TestClient(app)
    assert (
        client.get(
            "/api/file-preview/pdf",
            params={"source": "/api/knowledge-bases/kb/files/report.docx"},
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/api/file-preview/pdf",
            params={"source": "/api%2Fknowledge-bases/kb/files/report.docx"},
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/api/file-preview/pdf",
            params={"source": "/files/attachments/session/item/report.docx"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/file-preview/pdf",
            files={"file": ("report.docx", b"office")},
        ).status_code
        == 200
    )


def test_converter_uses_isolated_profile_and_cached_pdf(monkeypatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(office_preview.shutil, "which", lambda _name: "/fake/soffice")

    def fake_popen(args: list[str], **_kwargs) -> SimpleNamespace:
        calls.append(args)
        soffice = args.index("/fake/soffice")
        assert args[soffice + 1].startswith("-env:UserInstallation=file://")
        output = Path(args[args.index("--outdir") + 1])
        (output / "source.pdf").write_bytes(b"%PDF-1.7\npreview")
        return SimpleNamespace(returncode=0, communicate=lambda **_kwargs: (b"", b""))

    monkeypatch.setattr(office_preview.subprocess, "Popen", fake_popen)
    cache_dir = tmp_path / "cache"
    first = asyncio.run(office_preview.render_office_pdf(b"office", "report.docx", cache_dir))
    second = asyncio.run(office_preview.render_office_pdf(b"office", "report.docx", cache_dir))
    assert first == second == b"%PDF-1.7\npreview"
    assert len(calls) == 1
    assert len(list(cache_dir.glob("*.pdf"))) == 1


@pytest.mark.parametrize(
    "filename, hidden_slides",
    [("a.pptx", True), ("a.pptm", True), ("a.PPT", True), ("a.docx", False), ("a.xls", False)],
)
def test_only_presentations_are_asked_for_hidden_slides(
    monkeypatch, tmp_path: Path, filename: str, hidden_slides: bool
) -> None:
    """Writer and Calc do not know the presentation filter and would fail."""
    targets: list[str] = []
    monkeypatch.setattr(office_preview.shutil, "which", lambda _name: "/fake/soffice")

    def fake_popen(args: list[str], **_kwargs) -> SimpleNamespace:
        targets.append(args[args.index("--convert-to") + 1])
        (Path(args[args.index("--outdir") + 1]) / "source.pdf").write_bytes(b"%PDF-1.7")
        return SimpleNamespace(returncode=0, communicate=lambda **_kwargs: (b"", b""))

    monkeypatch.setattr(office_preview.subprocess, "Popen", fake_popen)
    data = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 office"
    asyncio.run(office_preview.render_office_pdf(data, filename, tmp_path))
    [target] = targets
    assert ("ExportHiddenSlides" in target) == hidden_slides
    assert target.startswith("pdf:impress_pdf_Export:" if hidden_slides else "pdf")


def test_converter_reports_missing_libreoffice_and_rejects_oversized_input(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(office_preview.shutil, "which", lambda _name: None)
    with pytest.raises(office_preview.OfficePreviewInvalid):
        asyncio.run(office_preview.render_office_pdf(b"x", "report.txt", tmp_path))
    with pytest.raises(office_preview.OfficePreviewUnavailable):
        asyncio.run(office_preview.render_office_pdf(b"x", "report.docx", tmp_path))
    with pytest.raises(office_preview.OfficePreviewInvalid):
        asyncio.run(
            office_preview.render_office_pdf(
                b"x" * (office_preview.MAX_OFFICE_BYTES + 1), "report.docx", tmp_path
            )
        )


def test_a_file_over_the_limit_is_told_apart_from_a_damaged_one(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(office_preview.shutil, "which", lambda _name: "/fake/soffice")

    def status(data: bytes) -> int:
        with pytest.raises(HTTPException) as refused:
            asyncio.run(file_preview._pdf_response(data, "deck.ppt", tmp_path))
        return refused.value.status_code

    assert status(b"x" * (office_preview.MAX_OFFICE_BYTES + 1)) == 413
    assert status(b"not a presentation") == 422


@pytest.mark.parametrize(("owner", "reader"), [("student", "other"), ("admin-a", "admin-b")])
def test_an_unsent_file_is_previewed_for_its_owner_only(make_user, monkeypatch, owner, reader):
    from deeptutor.access.account import account_context
    from tests.uploads import upload

    for name in (owner, reader):
        make_user(name, role="admin" if name.startswith("admin") else "user")

    async def render(data, filename, _cache_dir):
        return b"%PDF-" + filename.encode() + data

    monkeypatch.setattr(file_preview, "render_office_pdf", render)

    def preview(upload_id: str) -> bytes:
        source = f"/files/uploads/{upload_id}/content"
        return asyncio.run(file_preview.preview_office_source(source, _request())).body

    with account_context(owner):
        mine = upload("slides", "slides.pptx", "application/x-ppt", b"content")["upload_id"]
        assert preview(mine) == b"%PDF-slides.pptxcontent"
    with account_context(reader):
        for upload_id in (mine, "0" * 32, "%2E%2E"):
            with pytest.raises(HTTPException) as refused:
                preview(upload_id)
            assert refused.value.status_code == 404
