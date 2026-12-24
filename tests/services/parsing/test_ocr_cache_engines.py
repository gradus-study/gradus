# MIT-licensed project file (not derived from DeepTutor sources).
"""Cache-only OCR pseudo engines."""

from __future__ import annotations

import dataclasses
import re

import pytest

from deeptutor.services.parsing import service as parse_service_module
from deeptutor.services.parsing.engines import factory
from deeptutor.services.parsing.engines.ocr_cache import (
    CACHE_ONLY_MESSAGE,
    MineruCacheParser,
    OcrCacheOnlyError,
    OvisOcrCacheParser,
    PaddleVlCacheParser,
)
from deeptutor.services.parsing.types import ParserError


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path / "home"))


def test_registered_but_hidden():
    assert isinstance(factory.get_parser("mineru"), MineruCacheParser)
    assert isinstance(factory.get_parser("ovisocr"), OvisOcrCacheParser)
    assert isinstance(factory.get_parser("paddlevl"), PaddleVlCacheParser)
    listed = {row["id"] for row in factory.list_engines()}
    assert not listed & {"ovisocr", "paddlevl", "mineru"}
    assert not factory.KNOWN_ENGINES & {"ovisocr", "paddlevl", "mineru"}


def test_mineru_signature_is_stable_without_settings_io(monkeypatch):
    from deeptutor.services.config import runtime_settings

    monkeypatch.setattr(
        runtime_settings,
        "load_document_parsing_settings",
        lambda: pytest.fail("cache-only engine must not read settings"),
    )
    parser = factory.get_parser("mineru")
    signature = parser.signature(parser.resolve_config())
    assert signature.engine == "mineru"
    assert signature.engine_version == "cache-only-v1"
    assert dict(signature.params) == {}
    assert factory.get_parser("mineru").signature(None).hash() == signature.hash()


def test_ovisocr_signature_params_and_version():
    parser = factory.get_parser("ovisocr")
    config = parser.resolve_config()
    signature = parser.signature(config)
    assert signature.engine == "ovisocr"
    assert signature.engine_version == "ovisocr3:ATH-MaaS/OvisOCR3@17f255e2c8ae6d18d5d5edb0a474bd4ed39aef90"
    params = dict(signature.params)
    assert params == {
        "prompt": "document_structured",
        "dpi": "170",
        "runtime": "vllm-0.22.1",
        "max_new_tokens": "16384",
    }
    for name, value in (
        ("model_revision", "r2"),
        ("max_new_tokens", 8192),
    ):
        changed = dataclasses.replace(config, **{name: value})
        assert parser.signature(changed).hash() != signature.hash(), name


def test_text_layer_policy_is_not_a_signature_param():
    parser = factory.get_parser("ovisocr")
    assert "text_layer_policy" not in dict(parser.signature(parser.resolve_config()).params)


def test_paddlevl_signature_params_and_version():
    parser = factory.get_parser("paddlevl")
    config = parser.resolve_config()
    signature = parser.signature(config)
    assert re.fullmatch(r"cloud:https?://\S+", signature.engine_version)
    params = dict(signature.params)
    assert params["model"] == "PaddleOCR-VL-1.6"
    assert params["max_pages_per_part"] == "200"
    assert params["use_doc_unwarping"] == "False"
    changed = dataclasses.replace(config, use_chart_recognition=True)
    assert parser.signature(changed).hash() != signature.hash()


@pytest.mark.parametrize(
    ("engine", "field"),
    [("ovisocr", "model_id"), ("ovisocr", "model_revision"), ("paddlevl", "api_base_url")],
)
def test_empty_engine_version_is_an_error(engine, field):
    parser = factory.get_parser(engine)
    config = dataclasses.replace(parser.resolve_config(), **{field: ""})
    with pytest.raises(ParserError, match="engine version is empty"):
        parser.signature(config)


@pytest.mark.parametrize("engine", ["ovisocr", "paddlevl", "mineru"])
def test_parse_raises_cache_only_error_and_is_not_ready(engine, tmp_path):
    parser = factory.get_parser(engine)
    config = parser.resolve_config()
    with pytest.raises(OcrCacheOnlyError) as info:
        parser.parse(tmp_path / "a.pdf", tmp_path / "work", config=config)
    assert str(info.value) == CACHE_ONLY_MESSAGE
    assert isinstance(info.value, ParserError)
    report = parser.is_ready(config)
    assert report.ready is False
    assert parser.cache_only is True


@pytest.mark.parametrize("engine", ["ovisocr", "paddlevl", "mineru"])
def test_parse_service_never_reaches_parse_for_cache_only_engine(tmp_path, engine):
    """Explicit engine, no cache entry: the service stops at is_ready (not ready)."""
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    service = parse_service_module.ParseService(cache_root=tmp_path / "cache")
    with pytest.raises(ParserError, match="import_ocr_cache"):
        service.parse(pdf, engine=engine)
