# Modified by the Gradus project, 2026.
"""Verify embedding dimension detection through the real catalog path."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from deeptutor.services.config.model_catalog import ModelCatalogService
from deeptutor.services.config.test_runner import ConfigTestRunner, TestRun


def _catalog(path: Path, *, model: str = "text-embedding-3-large", dim: Any = "") -> dict:
    value = {
        "services": {
            "embedding": {
                "active_profile_id": "profile-1",
                "active_model_id": "model-1",
                "profiles": [
                    {
                        "id": "profile-1",
                        "name": "Synthetic OpenAI",
                        "binding": "openai",
                        "api_key": "synthetic-key",
                        "base_url": "https://api.example.test/v1/embeddings",
                        "models": [{"id": "model-1", "model": model, "dimension": dim}],
                    }
                ],
            }
        }
    }
    path.write_text(json.dumps(value), encoding="utf-8")
    return ModelCatalogService(path).load()


class _HTTPTransport:
    def __init__(self, dimension: int, *, empty: bool = False) -> None:
        self.dimension = dimension
        self.empty = empty
        self.requests: list[tuple[str, dict[str, Any], dict[str, str]]] = []

    async def __aenter__(self) -> _HTTPTransport:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def post(
        self, url: str, *, json: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response:
        self.requests.append((url, json, headers))
        vectors = (
            [[] for _ in json["input"]]
            if self.empty
            else [[0.1] * self.dimension for _ in json["input"]]
        )
        return httpx.Response(200, json={"data": [{"embedding": item} for item in vectors]})


def _run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    dimension: int = 1024,
    catalog_dim: Any = "",
    model: str = "text-embedding-3-large",
    empty: bool = False,
    persist: bool = False,
) -> tuple[TestRun, dict[str, Any], _HTTPTransport, dict[str, Any]]:
    catalog = _catalog(tmp_path / "model_catalog.json", model=model, dim=catalog_dim)
    transport = _HTTPTransport(dimension, empty=empty)
    monkeypatch.setattr(
        "deeptutor.services.embedding.adapters.openai_compatible.httpx.AsyncClient",
        lambda **_: transport,
    )
    run = TestRun(id="run-1", service="embedding", persist_results=persist)
    entry = catalog["services"]["embedding"]["profiles"][0]["models"][0]
    return run, entry, transport, catalog


async def _probe(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **kwargs: Any
) -> tuple[TestRun, dict[str, Any], _HTTPTransport, dict[str, Any]]:
    run, entry, transport, catalog = _run(monkeypatch, tmp_path, **kwargs)
    await ConfigTestRunner()._test_embedding(run, entry, catalog)
    return run, entry, transport, catalog


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("catalog_dim", "model", "dimension"),
    [
        ("", "text-embedding-3-large", 1024),
        ("3072", "unknown-model", 1024),
        ("not-a-number", "text-embedding-3-large", 768),
    ],
)
async def test_probe_detects_dimension_for_catalog_inputs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    catalog_dim: Any,
    model: str,
    dimension: int,
) -> None:
    run, entry, transport, _ = await _probe(
        monkeypatch, tmp_path, catalog_dim=catalog_dim, model=model, dimension=dimension
    )
    assert entry["dimension"] == catalog_dim
    assert transport.requests[0][1]["model"] == model
    assert "dimensions" not in transport.requests[0][1]
    assert any(event.get("detected_dim") == dimension for event in run.events)
    assert any(event.get("active_dim_source") == "detected" for event in run.events)


@pytest.mark.asyncio
async def test_probe_uses_real_endpoint_and_redacts_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run, _, transport, _ = await _probe(monkeypatch, tmp_path, dimension=8)
    url, payload, headers = transport.requests[0]
    assert url == "https://api.example.test/v1/embeddings"
    assert payload["input"] == ["DeepTutor embedding smoke test", "DeepTutor retrieval batch probe"]
    assert headers["Authorization"] == "Bearer synthetic-key"
    messages = "\n".join(str(event.get("message", "")) for event in run.events)
    assert "synthetic-key" not in messages
    assert "api.example.test" in messages


@pytest.mark.asyncio
async def test_empty_vector_is_fatal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    run, entry, _, catalog = _run(monkeypatch, tmp_path, empty=True)
    with pytest.raises(ValueError, match="vector is empty"):
        await ConfigTestRunner()._test_embedding(run, entry, catalog)


@pytest.mark.asyncio
async def test_successful_probe_persists_catalog_event(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run, entry, _, _ = await _probe(monkeypatch, tmp_path, dimension=1024, persist=True)
    assert entry["dimension"] == "1024"
    saved = next(event for event in run.events if event["type"] == "catalog")
    saved_model = saved["catalog"]["services"]["embedding"]["profiles"][0]["models"][0]
    assert saved_model["dimension"] == "1024"


def _capabilities(run: TestRun) -> dict[str, Any]:
    return next(event for event in run.events if event["type"] == "capabilities")


@pytest.mark.asyncio
async def test_known_model_reports_capabilities_and_caches_dimensions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run, entry, _, _ = await _probe(monkeypatch, tmp_path, dimension=1024)
    payload = _capabilities(run)
    assert payload["supported_dimensions"] == [256, 512, 1024, 3072]
    assert payload["default_dim"] == 3072
    assert payload["model_known"] is True
    assert entry["supported_dimensions"] == "256,512,1024,3072"


@pytest.mark.asyncio
async def test_unknown_model_reports_probe_only_capabilities(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run, entry, _, _ = await _probe(monkeypatch, tmp_path, model="unknown-model", dimension=768)
    payload = _capabilities(run)
    assert payload["detected_dim"] == 768
    assert payload["supported_dimensions"] == []
    assert payload["model_known"] is False
    assert entry.get("supported_dimensions", "") == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(("catalog_dim", "dimension"), [("1024", 3072), ("999", 3072)])
async def test_probe_overwrites_manual_dimension_and_refreshes_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, catalog_dim: str, dimension: int
) -> None:
    run, entry, _, _ = await _probe(
        monkeypatch, tmp_path, catalog_dim=catalog_dim, dimension=dimension
    )
    assert entry["dimension"] == catalog_dim
    assert entry["supported_dimensions"] == "256,512,1024,3072"
    assert any(event.get("active_dim") == dimension for event in run.events)
    assert not any(event["type"] == "warning" for event in run.events)


@pytest.mark.asyncio
async def test_probe_forces_native_dimension_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, _, transport, _ = await _probe(monkeypatch, tmp_path, catalog_dim="1024", dimension=3072)
    assert "dimensions" not in transport.requests[0][1]
    assert len(transport.requests[0][1]["input"]) == 2


@pytest.mark.asyncio
async def test_draft_probe_preserves_catalog_and_does_not_save(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run, entry, transport, _ = await _probe(
        monkeypatch, tmp_path, catalog_dim="3072", dimension=1024, persist=False
    )
    assert entry["dimension"] == "3072"
    assert not any(event["type"] == "catalog" for event in run.events)
    assert transport.requests[0][1]["model"] == "text-embedding-3-large"


def test_supplied_catalog_marks_run_as_draft() -> None:
    run = ConfigTestRunner().start("embedding", {"services": {}})
    assert run.persist_results is False
