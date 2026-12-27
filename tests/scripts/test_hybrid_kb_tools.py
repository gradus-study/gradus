"""Offline checks for the derived-index CLI and production measurement arm."""

from argparse import Namespace
import asyncio
from types import SimpleNamespace

import pytest

from scripts import build_kb_dense_index as cli
from scripts import measure_dense_retrieval as measurement

pytestmark = pytest.mark.usefixtures("http_log_levels")


def arguments(tmp_path, **overrides):
    return Namespace(
        **{
            "kb": "books",
            "kb_base_dir": tmp_path,
            "version": None,
            "embed_url": "https://embedding.example/v1/embeddings",
            "embed_model": "custom-embedding",
            "key_env": "SILICONFLOW_API_KEY",
            "batch_size": 2,
            "restart": False,
            **overrides,
        }
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"version": "../escape"},
        {"version": ".."},
        {"version": "."},
        {"embed_url": "https://secret:password@provider.example/v1/embeddings"},
        {"embed_url": "https://provider.example/v1/embeddings?key=secret"},
        {"embed_url": "https://provider.example/v1/embeddings#secret"},
        {"embed_url": ""},
        {"embed_url": "file:///tmp/embeddings"},
    ],
)
def test_cli_rejects_unsafe_targets_without_building(tmp_path, monkeypatch, overrides):
    monkeypatch.setattr(cli, "resolve_kb_dir", lambda *args: tmp_path)
    monkeypatch.setattr(
        cli,
        "latest_published_fulltext_index_version",
        lambda *args: {
            "storage_path": str(tmp_path / "v1"),
            "ready": True,
        },
    )

    async def forbidden(*args, **kwargs):
        pytest.fail("unsafe CLI target reached build_index")

    monkeypatch.setattr(cli, "build_index", forbidden)
    with pytest.raises(ValueError):
        asyncio.run(cli.run(arguments(tmp_path, **overrides)))


def test_cli_explicit_version_and_local_key_env(tmp_path, monkeypatch, capsys):
    from deeptutor.services.rag import index_probe

    monkeypatch.setattr(cli, "resolve_kb_dir", lambda *args: tmp_path)
    monkeypatch.setattr(cli, "latest_published_fulltext_index_version", lambda *args: None)
    monkeypatch.setattr(
        index_probe, "inspect_provider_index", lambda *args: SimpleNamespace(ready=True)
    )
    calls = []

    async def build(directory, client, **kwargs):
        calls.append((directory, kwargs))
        return {"model": "BAAI/bge-m3", "version": directory.name}

    monkeypatch.setattr(cli, "build_index", build)
    asyncio.run(
        cli.run(
            arguments(
                tmp_path,
                version="v1",
                embed_url="http://infinity:7997/custom-embedding",
                key_env="INFINITY_API_KEY",
            )
        )
    )
    assert calls[0][0] == tmp_path / "v1"
    assert calls[0][1]["embed_url"] == "http://infinity:7997/custom-embedding"
    assert calls[0][1]["key_env"] == "INFINITY_API_KEY"
    assert calls[0][1]["embed_model"] == "custom-embedding"
    assert "v1" in capsys.readouterr().out


def test_build_cli_reads_endpoint_model_and_key_env(monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_KB_EMBED_URL", "https://embed.example/custom")
    monkeypatch.setenv("DEEPTUTOR_KB_EMBED_MODEL", "custom-embedding")
    monkeypatch.setenv("DEEPTUTOR_KB_API_KEY_ENV", "CUSTOM_KEY")
    calls = []

    async def run(args):
        calls.append(args)

    monkeypatch.setattr(cli, "run", run)
    assert cli.main(["--kb", "books", "--kb-base-dir", "/tmp"]) == 0
    assert calls[0].embed_url == "https://embed.example/custom"
    assert calls[0].embed_model == "custom-embedding"
    assert calls[0].key_env == "CUSTOM_KEY"


def test_measure_production_arm_keeps_scope_scores_and_no_text():
    scope, calls = object(), []

    class Pipeline:
        async def search(self, query, kb, **kwargs):
            calls.append((query, kb, kwargs))
            return {
                "sources": [
                    {
                        "chunk_id": "synthetic-id",
                        "source_digest": "digest",
                        "page_index": 2,
                        "score": 0.8,
                        "text": "private synthetic text",
                    }
                ],
                "retrieval": {"degraded": False, "calibration": "bge_reranker"},
            }

    question = {
        "question": "synthetic request",
        "gold": {"source_digest": "digest", "start_page": 2, "end_page": 2},
    }
    result = asyncio.run(measurement.measure_production(Pipeline(), question, "books", scope))
    assert calls == [("synthetic request", "books", {"top_k": 10, "row_scope": scope})]
    assert result["sources"][0]["score"] == 0.8
    assert result["error"] is None and result["degraded"] is False
    assert "private" not in str(result)


def test_measure_production_error_is_sanitized():
    class Pipeline:
        async def search(self, *args, **kwargs):
            raise RuntimeError("private synthetic key and text")

    result = asyncio.run(
        measurement.measure_production(
            Pipeline(),
            {
                "question": "synthetic",
                "gold": {"source_digest": "digest", "start_page": 2, "end_page": 2},
            },
            "books",
            None,
        )
    )
    assert result["sources"] == [] and result["error"] == "RuntimeError"
    assert "private" not in str(result)
