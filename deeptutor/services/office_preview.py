# Modified by the Gradus project, 2026.
"""Bounded, cached Office-to-PDF rendering for the file preview drawer.

LibreOffice is optional. Callers can keep their existing browser/text preview
when it is unavailable or cannot render a particular document.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from deeptutor.runtime.isolated_worker import (
    IsolatedWorkerBusy,
    cpu_limit,
    worker_directory,
    worker_slot,
)
from deeptutor.utils import process_limits

MAX_OFFICE_BYTES = 25 * 1024 * 1024
MAX_PREVIEW_PDF_BYTES = 60 * 1024 * 1024
CONVERSION_TIMEOUT_SECONDS = 45
QUEUE_TIMEOUT_SECONDS = 60.0
CACHE_TTL_SECONDS = 24 * 60 * 60
MAX_CACHE_FILES = 200
MAX_CACHE_TOTAL_BYTES = 512 * 1024 * 1024
OFFICE_SUFFIXES = frozenset(
    {
        ".docx",
        ".docm",
        ".doc",
        ".pptx",
        ".pptm",
        ".ppt",
        ".xlsx",
        ".xlsm",
        ".xls",
    }
)
#: The first bytes of the old Office formats.
_OLE_HEADER = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_PRESENTATION_SUFFIXES = frozenset({".pptx", ".pptm", ".ppt"})
#: Hidden slides are exported too, so that a page of the PDF has the number of its slide. Citations
#: name slides by that number.
_PRESENTATION_PDF = (
    'pdf:impress_pdf_Export:{"ExportHiddenSlides":{"type":"boolean","value":"true"}}'
)


class OfficePreviewError(Exception):
    """Base class for expected preview conversion failures."""


class OfficePreviewUnavailable(OfficePreviewError):
    """LibreOffice is absent, cannot start, or was stopped; the file itself may be fine."""


class OfficePreviewBusy(OfficePreviewUnavailable):
    """Other documents used up the time this conversion could wait."""


class OfficePreviewTimeout(OfficePreviewError):
    """LibreOffice did not finish within the preview deadline."""


class OfficePreviewInvalid(OfficePreviewError):
    """The source or converted PDF exceeds a bound or has an invalid type."""


class OfficePreviewTooLarge(OfficePreviewInvalid):
    """The file, or the PDF made from it, exceeds the size limit; the file itself may be fine."""


class OfficePreviewConversionFailed(OfficePreviewError):
    """LibreOffice failed to produce a usable PDF."""


async def render_office_pdf(
    data: bytes, filename: str, cache_dir: Path, *, wait: float = QUEUE_TIMEOUT_SECONDS
) -> bytes:
    """Render an Office document without blocking the API event loop.

    The cache is private to the caller's data scope; the route must resolve
    and authorize the source before calling this function. An isolated
    LibreOffice profile lets concurrent conversions avoid profile locks.
    ``wait`` limits the time spent queueing for one of the shared document processes.
    """
    suffix = Path(filename).suffix.lower()
    if suffix not in OFFICE_SUFFIXES:
        raise OfficePreviewInvalid("Unsupported Office file type")
    if not data:
        raise OfficePreviewInvalid("Office file is empty")
    if len(data) > MAX_OFFICE_BYTES:
        raise OfficePreviewTooLarge("Office file is too large to preview")
    soffice = shutil.which("soffice")
    if not soffice:
        raise OfficePreviewUnavailable("LibreOffice is not installed on the server")

    if suffix == ".ppt" and not data.startswith((_OLE_HEADER, b"PK")):
        raise OfficePreviewInvalid("This is not a PowerPoint file")

    key = hashlib.sha256(b"office-preview-v3\0" + suffix.encode() + b"\0" + data).hexdigest()
    cached = await asyncio.to_thread(_read_cached, cache_dir / f"{key}.pdf")
    if cached is not None:
        return cached
    if data.startswith(b"PK"):
        from deeptutor.utils.document_extractor import DocumentExtractionError, check_office_archive

        try:
            await asyncio.to_thread(check_office_archive, data, filename)
        except DocumentExtractionError as exc:
            raise OfficePreviewInvalid(str(exc)) from exc
    stop = threading.Event()
    # LibreOffice counts toward the same limit as every other process that reads documents.
    try:
        async with worker_slot(wait):
            rendering = asyncio.ensure_future(
                asyncio.to_thread(_render_sync, data, suffix, cache_dir, key, soffice, stop)
            )
            try:
                return await asyncio.shield(rendering)
            finally:
                # On cancellation, keep the slot until LibreOffice is really gone.
                stop.set()
                while not rendering.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.wait({rendering})
    except IsolatedWorkerBusy as exc:
        raise OfficePreviewBusy("Many files are being read; try again later") from exc


def _read_cached(cached: Path) -> bytes | None:
    try:
        if cached.is_symlink() or not 0 < cached.stat().st_size <= MAX_PREVIEW_PDF_BYTES:
            return None
        result = cached.read_bytes()
    except OSError:
        return None
    return result if result.startswith(b"%PDF-") else None


def _render_sync(
    data: bytes, suffix: str, cache_dir: Path, key: str, soffice: str, stop: threading.Event
) -> bytes:
    try:
        cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        cache_available = True
    except OSError:
        cache_available = False
    if cache_available:
        _prune_cache(cache_dir)
    cached = cache_dir / f"{key}.pdf"
    # The same file may have been converted while this request was queueing.
    if cache_available and (result := _read_cached(cached)) is not None:
        return result

    with worker_directory() as (work, held):
        source = work / f"source{suffix}"
        source.write_bytes(data)
        output_dir = work / "output"
        output_dir.mkdir()
        profile = work / "profile"
        profile.mkdir()
        try:
            process = subprocess.Popen(
                [
                    *_limited_command(),
                    soffice,
                    f"-env:UserInstallation={profile.as_uri()}",
                    "--headless",
                    *_input_filter(data, suffix),
                    "--convert-to",
                    _PRESENTATION_PDF if suffix in _PRESENTATION_SUFFIXES else "pdf",
                    "--outdir",
                    str(output_dir),
                    str(source),
                ],
                cwd=work,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=os.name == "posix",
                pass_fds=held,
                env={**os.environ, **process_limits.STARTUP_ENVIRONMENT},
            )
        except OSError as exc:
            raise OfficePreviewUnavailable("Could not start LibreOffice") from exc
        try:
            _wait_for_exit(process, stop)
        except subprocess.TimeoutExpired as exc:
            # `soffice` may launch soffice.bin; kill the whole process group,
            # rather than leaving a converter running after the request ends.
            try:
                if os.name == "posix" and hasattr(os, "killpg"):
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except OSError:
                try:
                    process.kill()
                except OSError:
                    pass
            process.communicate()
            raise OfficePreviewTimeout("Office preview conversion timed out") from exc

        if process.returncode in _NOT_THE_FILE:
            raise OfficePreviewUnavailable("LibreOffice could not start or was stopped")
        rendered = output_dir / "source.pdf"
        if process.returncode != 0 or not rendered.is_file():
            raise OfficePreviewConversionFailed("LibreOffice could not render this file")
        if rendered.stat().st_size > MAX_PREVIEW_PDF_BYTES:
            raise OfficePreviewTooLarge("Rendered PDF is too large to preview")
        pdf = rendered.read_bytes()
        if not pdf.startswith(b"%PDF-"):
            raise OfficePreviewConversionFailed("LibreOffice produced an invalid PDF")

    # A failed cache write must not prevent an otherwise valid preview.
    if cache_available:
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=cache_dir, prefix=".pending-", suffix=".pdf", delete=False
            ) as tmp:
                temporary = Path(tmp.name)
                tmp.write(pdf)
            os.replace(temporary, cached)
        except OSError:
            pass
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return pdf


def _input_filter(data: bytes, suffix: str) -> list[str]:
    """Without it, LibreOffice imports a damaged .ppt as plain text and reports success."""
    if suffix == ".ppt" and data.startswith(_OLE_HEADER):
        return ["--infilter=MS PowerPoint 97"]
    return []


#: Exit codes for "cannot run", "not found" and "killed", the last both directly and through the
#: ``soffice`` shell script. The service or the kernel caused these, not the document.
_NOT_THE_FILE = frozenset({126, 127, -9, 128 + 9})


def _limited_command() -> list[str]:
    """What to put before a command so that its memory and processor time are limited."""
    if os.name != "posix":
        return []
    memory = str(process_limits.OFFICE_MEMORY_BYTES)
    # LibreOffice converts on several cores at once.
    cpu = str(cpu_limit(CONVERSION_TIMEOUT_SECONDS, os.cpu_count() or 1))
    return [sys.executable, "-I", "-S", process_limits.__file__, memory, cpu]


def _wait_for_exit(process: subprocess.Popen, stop: threading.Event) -> None:
    """Raise ``TimeoutExpired`` at the deadline, or at once when the request was cancelled."""
    deadline = time.monotonic() + CONVERSION_TIMEOUT_SECONDS
    while True:
        try:
            process.communicate(timeout=0.2)
            return
        except subprocess.TimeoutExpired:
            if stop.is_set() or time.monotonic() >= deadline:
                raise


def _prune_cache(cache_dir: Path) -> None:
    """Keep old previews from accumulating indefinitely in a user scope."""
    try:
        files = [entry for entry in cache_dir.iterdir() if entry.suffix == ".pdf"]
        files.sort(
            key=lambda entry: entry.stat().st_mtime if not entry.is_symlink() else 0, reverse=True
        )
        cutoff = time.time() - CACHE_TTL_SECONDS
        retained_bytes = 0
        for index, entry in enumerate(files):
            if entry.is_symlink():
                entry.unlink(missing_ok=True)
                continue
            stat = entry.stat()
            if (
                index >= MAX_CACHE_FILES
                or stat.st_mtime < cutoff
                or retained_bytes + stat.st_size > MAX_CACHE_TOTAL_BYTES
            ):
                entry.unlink(missing_ok=True)
            else:
                retained_bytes += stat.st_size
    except OSError:
        # Cache hygiene is best effort; a bad entry should not block preview.
        pass
