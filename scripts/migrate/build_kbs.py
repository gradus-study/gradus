# MIT-licensed project file (not derived from DeepTutor sources).
"""Build the migrated knowledge bases from ``kb_plan.json``.

Per KB: preflight (every PDF needs a ready parse-cache entry), then create the
KB through ``initialize_knowledge_base`` with provider ``library_search``, ``parse_policy``
``cache_only`` and the plan's purpose / tag weights, then write ``doc_meta.json`` and a build
report. No LLM or embedding service is called. Parse-cache entries are never deleted or
rewritten, but indexing writes derived tm_blocks files into the cache root.

Idempotence: a second run on a ready KB with the same plan reports ``unchanged`` (or
``drifted`` if its kb_config entry or doc_meta.json no longer match). The tool does not see
parse-cache changes, so after re-importing OCR results into the parse cache the KB must be
rebuilt with ``--rebuild``.

Safety: ``--rebuild`` only touches a KB directory this tool built (it has
``mig13c3_build.json``). Files in ``raw/`` that are not in the plan make a rebuild
``refused``; ``--prune`` moves them (never deletes) to ``.mig13c3_quarantine/<UTC time>/``.

Command line::

    python -m scripts.migrate.build_kbs --plan kb_plan.json --source-root DIR --home HOME \
        [--only KB] [--dry-run] [--rebuild [--prune]] [--cache-root DIR]
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import time
from typing import Any, Iterator
from unittest import mock

from deeptutor.services.rag.upload_refs import UploadRefs

PLAN_SCHEMA = "kb_plan"
STATE_FILENAME = "mig13c3_build.json"
REPORT_FILENAME = "mig13c3_build_report.json"
DOC_META_FILENAME = "doc_meta.json"
WORK_DIRNAME = ".mig13c3_work"
QUARANTINE_DIRNAME = ".mig13c3_quarantine"
PROVIDER = "library_search"
PARSE_POLICY = "cache_only"
_CACHE_LOGGER = "deeptutor.services.parsing.cache"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fingerprint(kb: dict[str, Any]) -> str:
    """Hash of everything a KB build depends on, so an identical plan is detected."""
    payload = {
        "display_name": kb.get("display_name"),
        "purpose": kb.get("purpose"),
        "tag_weights": kb.get("tag_weights") or {},
        "documents": [
            {
                **{key: doc.get(key) for key in ("raw_name", "sha256", "kind", "tags", "discipline", "source_kind")},
                # hashed under the pre-rename key so KBs built before the rename keep their fingerprint
                UploadRefs.LEGACY_KEY: UploadRefs.read(doc),
            }
            for doc in sorted(kb.get("documents", []), key=lambda d: d["raw_name"])
        ],
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _WarningCapture(logging.Handler):
    """Collects the fallback warnings logged by the parse cache."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        text = record.getMessage()
        if text not in self.messages:
            self.messages.append(text)


@contextmanager
def _capture_d178() -> Iterator[_WarningCapture]:
    handler = _WarningCapture()
    logger = logging.getLogger(_CACHE_LOGGER)
    logger.addHandler(handler)
    try:
        yield handler
    finally:
        logger.removeHandler(handler)


@contextmanager
def _runtime(home: Path, cache_root: Path | None) -> Iterator[None]:
    """Point the process at ``home`` (and optionally a parse-cache root) for one build."""
    from deeptutor.runtime.home import DEEPTUTOR_HOME_ENV
    from deeptutor.services.path_service import PathService
    from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import (
        FulltextIndex,
    )

    previous = os.environ.get(DEEPTUTOR_HOME_ENV)
    os.environ[DEEPTUTOR_HOME_ENV] = str(home)
    PathService.reset_instance()
    try:
        if cache_root is None:
            yield
        else:
            with mock.patch.object(FulltextIndex, "_parse_cache_root", lambda self: Path(cache_root)):
                yield
    finally:
        if previous is None:
            os.environ.pop(DEEPTUTOR_HOME_ENV, None)
        else:
            os.environ[DEEPTUTOR_HOME_ENV] = previous
        PathService.reset_instance()


def _active_engine() -> str | None:
    """The configured structured-OCR engine under the current settings, as the build sees it."""
    try:
        from deeptutor.services.parsing import get_parse_service

        configured = str(get_parse_service().active_engine() or "")
    except Exception:  # noqa: BLE001 - same fallback as FulltextIndex._load_pdf_pages
        return None
    return configured if configured in ("ovisocr", "paddlevl") else None


def _preflight(
    docs: list[dict[str, Any]], source_root: Path, cache_root: Path
) -> tuple[list[dict[str, str]], dict[str, str]]:
    """``(missing, engines)``. A PDF is satisfied by a ready ovisocr, paddlevl or mineru entry.

    Sources are verified against the planned sha256 and engines are tried in the order the
    build will use (``engine_order`` of the active engine).
    """
    from deeptutor.services.parsing import cache
    from deeptutor.services.parsing.engines.factory import get_parser
    from deeptutor.services.rag.tm_blocks.ocr_adapters import OcrAdapterRegistry

    order = OcrAdapterRegistry.engine_order(_active_engine())
    missing: list[dict[str, str]] = []
    engines: dict[str, str] = {}
    for doc in docs:
        entry = {"raw_name": doc["raw_name"], "sha256": doc["sha256"]}
        source = source_root / doc["source_path"]
        if not source.is_file():
            missing.append({**entry, "reason": f"source file not found: {doc['source_path']}"})
            continue
        if doc["kind"] != "pdf":
            if _sha256(source) != doc["sha256"]:
                missing.append({**entry, "reason": "source file does not match the planned sha256"})
            continue
        source_hash = cache.source_hash_from_path(source)
        if not doc["sha256"].startswith(source_hash):
            missing.append({**entry, "reason": "source file does not match the planned sha256"})
            continue
        for engine in order:
            try:
                parser = get_parser(engine)
                signature = parser.signature(parser.resolve_config()).hash()
            except Exception:  # noqa: BLE001 - an unavailable engine just cannot satisfy the lookup
                continue
            if cache.lookup_with_fallback(cache_root, source_hash, signature, engine) is not None:
                engines[doc["raw_name"]] = engine
                break
        else:
            missing.append({**entry, "reason": "no ready parse-cache entry (ovisocr, paddlevl, mineru)"})
    return missing, engines


def _stage_workdir(work: Path, docs: list[dict[str, Any]], source_root: Path) -> list[str]:
    """Link every source as ``<work>/<raw_name>`` so ``raw/`` receives the planned names."""
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    paths: list[str] = []
    for doc in docs:
        link = work / doc["raw_name"]
        source = (source_root / doc["source_path"]).resolve()
        try:
            link.symlink_to(source)
        except OSError:
            shutil.copy2(source, link)
        paths.append(str(link))
    return paths


def _index_stats(kb_dir: Path) -> dict[str, Any]:
    from deeptutor.services.rag.index_probe import latest_ready_provider_version
    from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

    version = latest_ready_provider_version(kb_dir, PROVIDER)
    if version is None:
        return {"chunk_count": 0, "page_count": 0, "signatures": {}, "page_counts": {}}
    storage_dir = Path(str(version["storage_path"]))
    chunks = 0
    connection = storage.connect_database(storage.database_path(storage_dir), read_only=True)
    try:
        chunks = int(connection.execute("SELECT count(*) FROM chunks").fetchone()[0])
    except sqlite3.Error:
        chunks = 0
    finally:
        connection.close()
    pages = 0
    try:
        payload = json.loads((storage_dir / "source_pages.json").read_text(encoding="utf-8"))
        pages = len(payload.get("pages") or [])
    except (OSError, ValueError):
        pages = 0
    from deeptutor.services.rag.doc_meta_page_count import IndexPageCounts

    return {
        "chunk_count": chunks,
        "page_count": pages,
        "signatures": storage.read_parse_signatures(storage_dir),
        "page_counts": IndexPageCounts.of(storage_dir).as_dict(),
    }


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _unexpected_raw(raw_dir: Path, docs: list[dict[str, Any]]) -> list[str]:
    """Entries of ``raw/`` that the plan does not name (never ours to delete)."""
    if not raw_dir.is_dir():
        return []
    wanted = {doc["raw_name"] for doc in docs}
    return sorted(child.name for child in raw_dir.iterdir() if child.name not in wanted)


def _quarantine(kb_dir: Path, names: list[str]) -> list[str]:
    """Move ``raw/`` entries to ``.mig13c3_quarantine/<UTC timestamp>/``; returns the new paths."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = kb_dir / QUARANTINE_DIRNAME / stamp
    target.mkdir(parents=True, exist_ok=True)
    moved: list[str] = []
    for name in names:
        shutil.move(str(kb_dir / "raw" / name), str(target / name))
        moved.append(str((target / name).relative_to(kb_dir)))
    return moved


def _sync_raw(raw_dir: Path, docs: list[dict[str, Any]], source_root: Path) -> None:
    """Copy missing or changed planned documents into ``raw/`` (rebuild path)."""
    from deeptutor.knowledge.staging import content_hash

    raw_dir.mkdir(parents=True, exist_ok=True)
    for doc in docs:
        target = raw_dir / doc["raw_name"]
        if target.is_file() and content_hash(target) == doc["sha256"]:
            continue
        shutil.copy2(source_root / doc["source_path"], target)


def _expected_meta(docs: list[dict[str, Any]]) -> dict[str, Any]:
    expected: dict[str, Any] = {}
    for doc in docs:
        entry = {
            "tags": list(doc["tags"]),
            "source_kind": doc["source_kind"],
            "discipline": doc["discipline"],
            "upload_refs": UploadRefs.read(doc),
        }
        fine = str(doc.get("fine_discipline") or "")
        if fine:  # doc_meta omits the key when the book has no fine label
            entry["fine_discipline"] = fine
        expected[doc["raw_name"]] = entry
    return expected


def _without_bib(meta: Any) -> Any:
    """doc_meta without the records that the bibliographic step or the measurements publish.

    The ``bib`` record, source digest and admin-maintained ``also_labels`` are not part of the plan;
    a rebuilt KB keeps them instead of reporting drift.
    """
    if not isinstance(meta, dict):
        return meta
    out = {}
    for key, entry in meta.items():
        if isinstance(entry, dict):
            entry = {k: v for k, v in entry.items() if k not in ("bib", "sha256", "also_labels")}
            if UploadRefs.KEY in entry or UploadRefs.LEGACY_KEY in entry:  # not yet migrated: same refs
                UploadRefs.write(entry, UploadRefs.read(entry, where=f"doc_meta[{key!r}]"))
        out[key] = entry
    return out


def _keep_bib(expected: dict[str, Any], existing: Any) -> dict[str, Any]:
    """Carry published ``bib``, source digest and admin labels of each surviving document_key."""
    if isinstance(existing, dict):
        for key, entry in expected.items():
            old = existing.get(key)
            if not isinstance(old, dict):
                continue
            if isinstance(old.get("bib"), dict):
                entry["bib"] = old["bib"]
            if isinstance(old.get("sha256"), str) and old["sha256"]:
                entry["sha256"] = old["sha256"]
            if isinstance(old.get("also_labels"), list):
                entry["also_labels"] = old["also_labels"]
    return expected


def _kb_settings(kb: dict[str, Any]) -> dict[str, Any]:
    return {
        "rag_provider": PROVIDER,
        "purpose": kb["purpose"],
        "display_name": kb["display_name"],
        "parse_policy": PARSE_POLICY,
        "tag_weights": dict(kb.get("tag_weights") or {}),
    }


def _drift(kb_dir: Path, kb: dict[str, Any]) -> list[str]:
    """What no longer matches the plan in an otherwise unchanged KB (empty when none)."""
    from deeptutor.services.rag.doc_weights import kb_config_entry

    entry = kb_config_entry(kb_dir.parent, kb_dir.name)
    problems = [
        f"kb_config {key}: {entry.get(key)!r} != {value!r}"
        for key, value in _kb_settings(kb).items()
        if entry.get(key) != value
    ]
    try:
        meta = json.loads((kb_dir / DOC_META_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = None
    if _without_bib(meta) != _expected_meta(kb["documents"]):
        problems.append("doc_meta.json is missing or differs from the plan")
    return problems


def _write_state(kb_dir: Path, **fields: Any) -> None:
    _write_json(kb_dir / STATE_FILENAME, fields)


def _complete_reindex(initializer: Any, kb_id: str, kb_base: Path, count: int) -> None:
    """The API reindex lifecycle (ProgressStage.COMPLETED, ``index_action`` reindex, status ready)."""
    from deeptutor.knowledge.manager import KnowledgeBaseManager
    from deeptutor.knowledge.progress_tracker import ProgressStage

    initializer.progress_tracker.update(
        ProgressStage.COMPLETED,
        message_key="Re-index complete",
        current=count,
        total=count,
        indexed_count=count,
        index_changed=True,
        index_action="reindex",
    )
    manager = KnowledgeBaseManager(base_dir=str(kb_base))
    manager.config = manager._load_config()
    if (manager.config.get("knowledge_bases", {}).get(kb_id) or {}).get("status") != "ready":
        manager.update_kb_status(
            kb_id,
            "ready",
            progress={
                "stage": "completed",
                "message": "Re-index complete",
                "percent": 100,
                "current": count,
                "total": count,
                "indexed_count": count,
                "index_changed": True,
                "index_action": "reindex",
                "timestamp": datetime.now().isoformat(),
            },
        )
    metadata_file = kb_base / kb_id / "metadata.json"
    try:
        metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
        metadata["last_indexed_action"] = "reindex"
        _write_json(metadata_file, metadata)
    except (OSError, ValueError):
        pass


def _require_text(kb_dir: Path) -> None:
    """Every planned file must be searchable; only a student's upload may lack text."""
    from deeptutor.knowledge.textless import textless_files

    if names := sorted(textless_files(kb_dir)):
        raise RuntimeError(f"No text found in: {', '.join(names)}")


def _build_one(
    kb_id: str,
    kb: dict[str, Any],
    *,
    source_root: Path,
    kb_base: Path,
    home: Path,
    existed: bool,
    prune: list[str],
    engines: dict[str, str],
    warnings: _WarningCapture,
    started: float,
) -> dict[str, Any]:
    from deeptutor.knowledge.initializer import KnowledgeBaseInitializer, initialize_knowledge_base
    from deeptutor.services.config import get_kb_config_service

    docs = kb["documents"]
    kb_dir = kb_base / kb_id
    fingerprint = _fingerprint(kb)
    report_path = kb_dir / REPORT_FILENAME
    quarantined: list[str] = []
    work = home / "data" / WORK_DIRNAME / kb_id
    try:
        kb_dir.mkdir(parents=True, exist_ok=True)
        _write_state(
            kb_dir,
            status="rebuilding" if existed else "building",
            fingerprint=None,
            attempted_fingerprint=fingerprint,
            report_path=REPORT_FILENAME,
        )
        get_kb_config_service().set_kb_config(kb_id, _kb_settings(kb))
        if existed:
            if prune:
                quarantined = _quarantine(kb_dir, prune)
            _sync_raw(kb_dir / "raw", docs, source_root)
            initializer = KnowledgeBaseInitializer(kb_name=kb_id, base_dir=str(kb_base), rag_provider=PROVIDER)
            asyncio.run(initializer.process_documents())
            _require_text(kb_dir)
            _complete_reindex(initializer, kb_id, kb_base, len(docs))
        else:
            paths = _stage_workdir(work, docs, source_root)
            asyncio.run(
                initialize_knowledge_base(
                    kb_name=kb_id, source_files=paths, base_dir=str(kb_base), rag_provider=PROVIDER
                )
            )
            _require_text(kb_dir)
        stats = _index_stats(kb_dir)
        from deeptutor.services.rag.book_meta_publish import doc_meta_lock
        from deeptutor.services.rag.doc_meta_page_count import DocMetaPageCount

        # Measure the books before taking the directory-wide lock: the PDF
        # inspection is slow file work shared with every writer of this base.
        text_layers: dict[str, bool] = {}
        for doc in docs:
            if doc["kind"] != "pdf":
                continue
            facts = DocMetaPageCount.pdf_facts(kb_dir / "raw" / doc["raw_name"])
            if facts.has_text_layer is not None:
                text_layers[doc["raw_name"]] = facts.has_text_layer

        with doc_meta_lock(kb_base):  # shared with scripts/book_meta_publish.py
            try:
                existing_meta = json.loads((kb_dir / DOC_META_FILENAME).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                existing_meta = None
            meta = _keep_bib(_expected_meta(docs), existing_meta)
            # New libraries publish the length the index measured, so the
            # catalogue never needs the one-off backfill. The plan's
            # digest lets a rebuilt KB replace the facts, and drop the
            # generated bib fields, that its raw file's previous version left
            # behind (doc_meta_page_count I2, I4).
            DocMetaPageCount.seed(
                meta,
                stats["page_counts"],
                text_layers=text_layers,
                digests={doc["raw_name"]: doc["sha256"] for doc in docs if doc.get("sha256")},
            )
            _write_json(kb_dir / DOC_META_FILENAME, meta)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        _write_json(
            report_path,
            {"kb": kb_id, "status": "failed", "error": error, "quarantined": quarantined, "fingerprint": None},
        )
        _write_state(
            kb_dir,
            status="failed",
            fingerprint=None,
            attempted_fingerprint=fingerprint,
            report_path=REPORT_FILENAME,
            error=error,
        )
        try:
            from deeptutor.knowledge.manager import KnowledgeBaseManager

            message = "Rebuild failed" if existed else "Build failed"
            KnowledgeBaseManager(base_dir=str(kb_base)).update_kb_status(
                kb_id, "error", progress={"stage": "error", "error": error, "message": message}
            )
        except Exception:  # noqa: BLE001 - the original error is what matters
            pass
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    signatures = stats["signatures"]
    pdf_engines = {
        doc["raw_name"]: signatures.get(doc["raw_name"], {}).get("engine") or engines.get(doc["raw_name"])
        for doc in docs
        if doc["kind"] == "pdf"
    }
    engine_warnings = [
        f"{name}: indexed with {actual}, preflight predicted {engines[name]}"
        for name, actual in sorted(pdf_engines.items())
        if name in engines and actual != engines[name]
    ]
    report = {
        "kb": kb_id,
        "status": "ready",
        "display_name": kb["display_name"],
        "purpose": kb["purpose"],
        "parse_policy": PARSE_POLICY,
        "doc_count": len(docs),
        "chunk_count": stats["chunk_count"],
        "page_count": stats["page_count"],
        "engines": pdf_engines,
        "d178_fallback_warnings": list(warnings.messages),
        "engine_mismatch_warnings": engine_warnings,
        "quarantined": quarantined,
        "elapsed_s": round(time.monotonic() - started, 3),
        "fingerprint": fingerprint,
    }
    _write_json(report_path, report)
    _write_state(kb_dir, status="ready", fingerprint=fingerprint, report_path=REPORT_FILENAME)
    return {
        "status": "rebuilt" if existed else "built",
        "report_path": str(report_path),
        "quarantined": quarantined,
    }


def _read_state(kb_dir: Path) -> dict[str, Any] | None:
    try:
        state = json.loads((kb_dir / STATE_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) else None


def build(
    plan_path: Path,
    *,
    source_root: Path,
    home: Path,
    only: str | None = None,
    dry_run: bool = False,
    rebuild: bool = False,
    cache_root: Path | None = None,
    prune: bool = False,
) -> dict:
    """Build (or plan to build) the KBs of a plan; see the module docstring.

    Returns ``{"kbs": {kb_id: {"status", "missing", "report_path"}}}`` where status is
    built, rebuilt, unchanged, drifted, refused, dry_run or failed. Extra keys carry details
    (``reason``, ``drift``, ``unexpected_raw``, ``quarantined``).
    """
    from deeptutor.runtime.home import get_runtime_data_root
    from deeptutor.services.rag.index_probe import latest_ready_provider_version

    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    if plan.get("schema") != PLAN_SCHEMA:
        raise ValueError(f"{plan_path} is not a {PLAN_SCHEMA} file")
    for planned in (plan.get("kbs") or {}).values():  # plans written before the rename
        for doc in planned.get("documents") or []:
            UploadRefs.write(doc, UploadRefs.read(doc, where=f"plan document {doc.get('raw_name')!r}"))
    source_root = Path(source_root)
    home = Path(home).expanduser().resolve()
    kb_base = Path(get_runtime_data_root(home)) / "knowledge_bases"
    effective_cache = Path(cache_root) if cache_root else Path(get_runtime_data_root(home)) / "parse_cache"
    kb_ids = sorted(plan["kbs"])
    if only is not None:
        if only not in plan["kbs"]:
            raise ValueError(f"KB {only!r} is not in the plan; known: {kb_ids}")
        kb_ids = [only]

    def refuse(reason: str, **extra: Any) -> dict[str, Any]:
        return {"status": "refused", "missing": [], "report_path": "", "reason": reason, **extra}

    results: dict[str, dict[str, Any]] = {}
    with _runtime(home, Path(cache_root) if cache_root else None):
        for kb_id in kb_ids:
            kb = plan["kbs"][kb_id]
            kb_dir = kb_base / kb_id
            started = time.monotonic()
            fingerprint = _fingerprint(kb)
            state = _read_state(kb_dir)
            existed = kb_dir.exists()
            if existed and state is None:
                results[kb_id] = refuse(
                    "KB directory exists without mig13c3_build.json (a previous build failed "
                    "before it started, or the directory is foreign); it is not modified"
                )
                continue
            if existed:
                ready = latest_ready_provider_version(kb_dir, PROVIDER) is not None
                is_ready = state.get("status") == "ready" and ready
                if is_ready and state.get("fingerprint") == fingerprint and not rebuild:
                    drift = _drift(kb_dir, kb)
                    report_rel = str(state.get("report_path") or "")
                    entry: dict[str, Any] = {
                        "status": "drifted" if drift else "unchanged",
                        "missing": [],
                        "report_path": str(kb_dir / report_rel) if report_rel else "",
                    }
                    if drift:
                        entry["drift"] = drift
                        entry["reason"] = "the KB no longer matches the plan; use --rebuild"
                    results[kb_id] = entry
                    continue
                if not rebuild:
                    if state.get("status") != "ready":
                        reason = f"state is {state.get('status')!r}: the previous build did not finish; use --rebuild"
                    elif not ready:
                        reason = "state says ready but no ready index version exists; use --rebuild"
                    else:
                        reason = "the plan differs from the last build; use --rebuild"
                    results[kb_id] = refuse(reason)
                    continue
            with _capture_d178() as warnings:
                missing, engines = _preflight(kb["documents"], source_root, effective_cache)
                if missing:
                    results[kb_id] = refuse(
                        f"{len(missing)} document(s) lack a source file or a ready parse-cache entry",
                        missing=missing,
                    )
                    continue
                unexpected = _unexpected_raw(kb_dir / "raw", kb["documents"]) if existed else []
                if unexpected and not prune:
                    results[kb_id] = refuse(
                        f"raw/ holds {len(unexpected)} entr(ies) that are not in the plan; "
                        "review them, or rerun with --prune to move them to quarantine",
                        unexpected_raw=unexpected,
                    )
                    continue
                if dry_run:
                    results[kb_id] = {
                        "status": "dry_run",
                        "missing": [],
                        "report_path": "",
                        "doc_count": len(kb["documents"]),
                        "engines": engines,
                        "d178_fallback_warnings": list(warnings.messages),
                        "would": "rebuild" if existed else "build",
                        "unexpected_raw": unexpected,
                    }
                    continue
                try:
                    results[kb_id] = {
                        "missing": [],
                        **_build_one(
                            kb_id,
                            kb,
                            source_root=source_root,
                            kb_base=kb_base,
                            home=home,
                            existed=existed,
                            prune=unexpected,
                            engines=engines,
                            warnings=warnings,
                            started=started,
                        ),
                    }
                except Exception as exc:  # noqa: BLE001 - reported per KB, the next KB still runs
                    results[kb_id] = {
                        "status": "failed",
                        "missing": [],
                        "report_path": str(kb_dir / REPORT_FILENAME),
                        "reason": f"{type(exc).__name__}: {exc}",
                    }
    return {"kbs": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the migrated knowledge bases.")
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--home", type=Path, required=True, help="DeepTutor home; KBs go to <home>/data/knowledge_bases")
    parser.add_argument("--only", help="build one KB id only")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="rebuild a KB this tool built; REQUIRED after re-importing OCR results into the "
        "parse cache, which an unchanged plan does not notice",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="with --rebuild: move raw/ files that are not in the plan to .mig13c3_quarantine/ (never deletes)",
    )
    parser.add_argument("--cache-root", type=Path, help="parse-cache root (default <home>/data/parse_cache)")
    args = parser.parse_args(argv)
    result = build(
        args.plan,
        source_root=args.source_root,
        home=args.home,
        only=args.only,
        dry_run=args.dry_run,
        rebuild=args.rebuild,
        cache_root=args.cache_root,
        prune=args.prune,
    )
    failed = False
    for kb_id, entry in result["kbs"].items():
        print(f"{kb_id}: {entry['status']}" + (f" ({entry['reason']})" if entry.get("reason") else ""))
        for item in entry.get("missing", []):
            print(f"  missing: {item['raw_name']} {item['sha256'][:16]} {item.get('reason', '')}")
        extra = entry.get("drift", []) + [f"unexpected raw/ entry: {n}" for n in entry.get("unexpected_raw", [])]
        for line in extra:
            print(f"  {line}")
        failed = failed or entry["status"] in {"refused", "failed", "drifted"}
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
