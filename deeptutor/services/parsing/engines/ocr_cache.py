# MIT-licensed project file (not derived from DeepTutor sources).
"""Cache-only pseudo engines for structured OCR results, including legacy MinerU.

The OCR itself runs elsewhere (a development machine or a cloud service). Its
``ocr_pages`` result is imported into the parse cache by
``scripts/import_ocr_cache.py``. These classes only give the pipeline a stable
``(engine, version, params)`` signature so ``cache.lookup`` can find the import;
they never parse. ``parse()`` always raises :class:`OcrCacheOnlyError`.

The engines are registered in the factory's loader table but are not listed in
the engine picker (``list_engines``) and cannot be selected in the settings.
``resolve_config`` returns the code defaults below and performs no settings I/O;
the config dataclasses exist so callers and tests can pass explicit overrides.

The text-layer policy is deliberately not part of the signature: it is a per
document property, recorded by the importer in ``manifest.json``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from ..base import ReadinessReport
from ..signature import ParserSignature
from ..types import ParserError

CACHE_ONLY_MESSAGE = "cache-only engine; import results with scripts/import_ocr_cache.py"

OVISOCR_ENGINE = "ovisocr"
PADDLEVL_ENGINE = "paddlevl"
MINERU_ENGINE = "mineru"


class OcrCacheOnlyError(ParserError):
    """A cache-only OCR engine was asked to parse."""


@dataclass(frozen=True)
class OvisOcrConfig:
    model_id: str = "ATH-MaaS/OvisOCR3"
    model_revision: str = "17f255e2c8ae6d18d5d5edb0a474bd4ed39aef90"
    prompt: str = "document_structured"
    dpi: int = 170
    runtime: str = "vllm-0.22.1"
    max_new_tokens: int = 16384


@dataclass(frozen=True)
class PaddleVlConfig:
    api_base_url: str = "https://paddleocr.aistudio-app.com"
    model: str = "PaddleOCR-VL-1.6"
    use_doc_orientation_classify: bool = False
    use_doc_unwarping: bool = False
    use_chart_recognition: bool = False
    max_pages_per_part: int = 200


class _CacheOnlyParser:
    name: str
    needs_local_models = False
    #: Marker for callers that must never route a live parse here.
    cache_only = True

    @classmethod
    def is_available(cls) -> bool:
        return True

    def supported_formats(self) -> frozenset[str]:
        return frozenset({".pdf"})

    def is_ready(self, _config: Any) -> ReadinessReport:
        return ReadinessReport(ready=False, reason="not_configured", message=CACHE_ONLY_MESSAGE)

    def parse(
        self,
        source_path: Path,
        workdir: Path,
        *,
        config: Any,
        on_output: Optional[Callable[[str], None]] = None,
    ) -> None:
        del source_path, workdir, config, on_output
        raise OcrCacheOnlyError(CACHE_ONLY_MESSAGE)

    @staticmethod
    def _require_version(version: str, engine: str) -> str:
        if not str(version or "").strip():
            raise ParserError(f"{engine} engine version is empty; cannot build a signature.")
        return version


class MineruCacheParser(_CacheOnlyParser):
    name = MINERU_ENGINE

    def resolve_config(self) -> None:
        return None

    def signature(self, config: Any) -> ParserSignature:
        return ParserSignature.build(self.name, "cache-only-v1", {})


class OvisOcrCacheParser(_CacheOnlyParser):
    name = OVISOCR_ENGINE

    def resolve_config(self) -> OvisOcrConfig:
        return OvisOcrConfig()

    def signature(self, config: OvisOcrConfig) -> ParserSignature:
        model_id = str(getattr(config, "model_id", "") or "").strip()
        revision = str(getattr(config, "model_revision", "") or "").strip()
        version = f"ovisocr3:{model_id}@{revision}" if model_id and revision else ""
        self._require_version(version, self.name)
        return ParserSignature.build(
            self.name,
            version,
            {
                "prompt": config.prompt,
                "dpi": config.dpi,
                "runtime": config.runtime,
                "max_new_tokens": config.max_new_tokens,
            },
        )


class PaddleVlCacheParser(_CacheOnlyParser):
    name = PADDLEVL_ENGINE

    def resolve_config(self) -> PaddleVlConfig:
        return PaddleVlConfig()

    def signature(self, config: PaddleVlConfig) -> ParserSignature:
        base = str(getattr(config, "api_base_url", "") or "").strip()
        version = f"cloud:{base}" if base else ""
        self._require_version(version, self.name)
        return ParserSignature.build(
            self.name,
            version,
            {
                "model": config.model,
                "use_doc_orientation_classify": config.use_doc_orientation_classify,
                "use_doc_unwarping": config.use_doc_unwarping,
                "use_chart_recognition": config.use_chart_recognition,
                "max_pages_per_part": config.max_pages_per_part,
            },
        )


__all__ = [
    "CACHE_ONLY_MESSAGE",
    "MineruCacheParser",
    "OcrCacheOnlyError",
    "OvisOcrCacheParser",
    "OvisOcrConfig",
    "PaddleVlCacheParser",
    "PaddleVlConfig",
]
