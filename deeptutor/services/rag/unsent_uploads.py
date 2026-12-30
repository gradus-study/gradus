# MIT-licensed project file (not derived from DeepTutor sources).
"""Evidence-owned files a student has uploaded and not sent yet.

They belong to the account and to no conversation, because a new conversation has
no id before its first message. They lie outside every workspace, so that no file
tool shows a file the student has not sent.

An upload grows as ``<id>.part``. When complete it is renamed to ``<id>``, next to
``<id>.json`` with its name, type and expiry. The size of a ``.part`` file is what
the upload has reserved, so uploads running at the same time, in other processes
too, cannot pass the limit of the account together.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass
import errno
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import time
from typing import BinaryIO, TypeVar
from urllib.parse import quote
import uuid

from deeptutor.services.config.runtime_settings import get_chat_attachment_limits
from deeptutor.services.file_io import atomic_write_json, move_file, shared_path_lock
from deeptutor.services.i18n import t
from deeptutor.utils.document_validator import DocumentValidator
from deeptutor.utils.file_types import FileTypeRouter
from deeptutor.utils.filenames import safe_filename

logger = logging.getLogger(__name__)

MB = 1024 * 1024
KEEP_SECONDS = 24 * 60 * 60
#: What one account may have uploaded without sending.
MAX_UNSENT_BYTES = 400 * MB
MAX_UNSENT_FILES = 200
#: Free space that uploads leave to the databases on the same disk.
DISK_RESERVE_BYTES = 1024 * MB
#: A connection that brings nothing for this long is given up.
IDLE_SECONDS = 60.0
#: At least this much must arrive in every window, or the upload is given up.
SLOW_WINDOW_SECONDS = 10 * 60.0
SLOW_WINDOW_BYTES = MB
#: A ``.part`` file untouched for this long lost its process.
DEAD_PART_SECONDS = 60 * 60
SWEEP_SECONDS = 60 * 60

_WRITE_BYTES = MB
#: Reserved at a time when the size was not announced.
_RESERVE_STEP = 8 * MB
#: The disk allows 255 bytes; a sent file also carries its attachment id.
_MAX_NAME_BYTES = 200
_DIRECTORY = "uploads"
_UPLOAD_ID = re.compile(r"[0-9a-f]{32}")
_HEAD_BYTES = 16
_SIGNATURES = {
    b"%PDF-": "application/pdf",
    b"\x89PNG\r\n\x1a\n": "image/png",
    b"\xff\xd8\xff": "image/jpeg",
    b"GIF87a": "image/gif",
    b"GIF89a": "image/gif",
    b"II*\x00": "image/tiff",
    b"MM\x00*": "image/tiff",
}
_ENDINGS = {
    "application/pdf": ".pdf",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/tiff": ".tiff",
    "image/webp": ".webp",
    "image/heic": ".heic",
    "image/avif": ".avif",
}
_MIME_TYPE = re.compile(r"[\w.+-]{1,64}/[\w.+-]{1,128}", re.ASCII)

_Result = TypeVar("_Result")


class UploadRefused(Exception):
    """An upload that was not kept, with a sentence for the student."""

    def __init__(self, code: str, *, limit_bytes: int | None = None) -> None:
        self.code = code
        self.limit_bytes = limit_bytes
        self.message = t(f"api.{code}", limit=(limit_bytes or 0) // MB)
        super().__init__(self.message)


@dataclass(frozen=True, slots=True)
class UnsentUpload:
    upload_id: str
    filename: str
    mime_type: str
    size_bytes: int
    sha256: str
    expires_at: float


def size_limit(filename: str) -> int:
    """The library's limit for documents it accepts, since a large file is kept there."""
    suffix = Path(filename).suffix.lower()
    # A picture goes to the tutor whole, and a library could not search it. The conversion of
    # an old format takes smaller files than either.
    alike = FileTypeRouter.IMAGE_EXTENSIONS | FileTypeRouter.CONVERTED_EXTENSIONS
    if suffix not in alike and FileTypeRouter.has_supported_extension(filename):
        return DocumentValidator.MAX_FILE_SIZE
    return get_chat_attachment_limits().max_file_bytes


class UnsentUploads:
    """The unsent files of one account."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    @classmethod
    def of_account(cls) -> UnsentUploads:
        """Those of the signed-in account; administrators share a data root, not their files."""
        from deeptutor.access.account import current_principal
        from deeptutor.multi_user.paths import get_account_path_service

        root = get_account_path_service().workspace_root / _DIRECTORY
        return cls(root / f"account-{quote(current_principal().user_id, safe='')}")

    async def receive(
        self,
        chunks: AsyncIterator[bytes],
        *,
        filename: str,
        mime_type: str = "",
        announced_bytes: int | None = None,
    ) -> UnsentUpload:
        """Write the file while it arrives; whatever fails leaves nothing behind.

        Raises:
            UploadRefused: A limit was passed, the disk is full, or the file is unusable.
        """
        name = _stored_name(filename)
        limit = size_limit(name)
        if not name or announced_bytes == 0:
            raise UploadRefused("upload_invalid")
        if announced_bytes is not None and announced_bytes > limit:
            raise UploadRefused("upload_too_large", limit_bytes=limit)
        upload_id = uuid.uuid4().hex
        part = _Part(self, upload_id, limit)
        try:
            await run_in_thread(lambda: part.open(announced_bytes or 0))
            pending = bytearray()
            async for chunk in _while_arriving(chunks):
                pending += chunk
                if len(pending) >= _WRITE_BYTES:
                    data, pending = pending, bytearray()
                    await run_in_thread(lambda data=data: part.write(data))
            await run_in_thread(lambda: part.write(pending))
            if not part.received or announced_bytes not in (None, part.received):
                raise UploadRefused("upload_invalid")
            name, kind = _name_and_type(name, mime_type, part.head)
            upload = UnsentUpload(
                upload_id=upload_id,
                filename=name,
                mime_type=kind,
                size_bytes=part.received,
                sha256=part.digest.hexdigest(),
                expires_at=time.time() + KEEP_SECONDS,
            )
            await run_in_thread(lambda: part.finish(upload))
            return upload
        except OSError as exc:
            if exc.errno not in {errno.ENOSPC, errno.EDQUOT}:
                raise
            raise UploadRefused("upload_storage_full") from exc
        finally:
            await run_in_thread(part.discard)

    def get(self, upload_id: str) -> tuple[UnsentUpload, Path] | None:
        """The upload and its file; ``None`` when it is unknown, expired, gone or damaged.

        Raises:
            OSError: The disk could not be read, which says nothing about the upload.
        """
        if not _UPLOAD_ID.fullmatch(upload_id):
            return None
        path = self._directory / upload_id
        try:
            record = json.loads(self._record(upload_id).read_text(encoding="utf-8"))
            upload = UnsentUpload(**record)
            if upload.expires_at <= time.time() or path.stat().st_size != upload.size_bytes:
                return None
        except (FileNotFoundError, TypeError, ValueError):
            return None
        return upload, path

    def remove(self, upload_id: str) -> None:
        if _UPLOAD_ID.fullmatch(upload_id):
            (self._directory / upload_id).unlink(missing_ok=True)
            self._record(upload_id).unlink(missing_ok=True)

    def claim(self, destinations: Mapping[str, Path]) -> list[str]:
        """Move every file to its destination, or none; return the IDs that are gone.

        A file belongs to the first claim. ``give_back`` undoes one.
        """
        with self._locked():
            found = {upload_id: self.get(upload_id) for upload_id in destinations}
            if gone := [upload_id for upload_id, upload in found.items() if upload is None]:
                return gone
            moved: list[tuple[UnsentUpload, Path]] = []
            try:
                for upload, path in filter(None, found.values()):
                    move_file(path, destinations[upload.upload_id])
                    moved.append((upload, destinations[upload.upload_id]))
            except BaseException:
                self.give_back(moved)
                raise
            for upload_id in destinations:
                self._record(upload_id).unlink(missing_ok=True)
        return []

    def give_back(self, claimed: Iterable[tuple[UnsentUpload, Path]]) -> None:
        with self._locked():
            for upload, path in claimed:
                try:
                    atomic_write_json(self._record(upload.upload_id), asdict(upload))
                    move_file(path, self._directory / upload.upload_id)
                except OSError:
                    logger.exception("an upload of a refused message could not be given back")

    def sweep(self) -> int:
        """Delete expired files and what killed uploads left; return how many files went."""
        if not self._directory.is_dir():
            return 0
        with self._locked():
            return self._sweep()

    # ---- under the lock --------------------------------------------------

    def _record(self, upload_id: str) -> Path:
        return self._directory / f"{upload_id}.json"

    def _locked(self):
        return shared_path_lock(self._directory / "reservations")

    def _files(self) -> Iterator[tuple[Path, os.stat_result]]:
        """Uploaded and arriving files."""
        for path in self._directory.iterdir():
            if _UPLOAD_ID.fullmatch(path.name.removesuffix(".part")):
                try:
                    yield path, path.stat()
                except FileNotFoundError:
                    continue

    def _sweep(self) -> int:
        now = time.time()
        gone = 0
        for path, stat in self._files():
            if path.suffix == ".part":
                dead = now - stat.st_mtime > DEAD_PART_SECONDS
            else:
                try:
                    dead = self.get(path.name) is None
                except OSError:
                    logger.exception("an unsent upload could not be checked")
                    continue
            if dead:
                path.unlink(missing_ok=True)
                gone += 1
        for record in self._directory.glob("*.json"):
            # A record is written just before its file is renamed.
            if not record.with_suffix("").exists() and not record.with_suffix(".part").exists():
                record.unlink(missing_ok=True)
        return gone

    def _reserve(self, part: Path, total: int, handle: BinaryIO) -> None:
        """Set the size of ``part`` to ``total`` if the account and the disk have room."""
        with self._locked():
            self._sweep()
            others = [stat.st_size for path, stat in self._files() if path != part]
            if sum(others) + total > MAX_UNSENT_BYTES or len(others) >= MAX_UNSENT_FILES:
                raise UploadRefused("upload_quota_exceeded", limit_bytes=MAX_UNSENT_BYTES)
            handle.truncate(total)

    def _keep(self, part: Path, upload: UnsentUpload) -> None:
        """Turn a complete ``part`` into an unsent file, unseen by a reservation midway."""
        with self._locked():
            atomic_write_json(self._record(upload.upload_id), asdict(upload))
            os.replace(part, self._directory / upload.upload_id)


class _Part:
    """The file of one running upload. Every method blocks and runs in a worker thread."""

    def __init__(self, uploads: UnsentUploads, upload_id: str, limit: int) -> None:
        self._uploads = uploads
        self._limit = limit
        self._path = uploads._directory / f"{upload_id}.part"
        self._target = uploads._directory / upload_id
        self._handle: BinaryIO | None = None
        self._reserved = 0
        self.received = 0
        self.head = b""
        self.digest = hashlib.sha256()

    def open(self, announced: int) -> None:
        self._uploads._directory.mkdir(parents=True, exist_ok=True)
        self._need_disk(announced)
        self._handle = self._path.open("xb")
        self._reserve(announced)

    def write(self, data: bytearray) -> None:
        if not data:
            return
        assert self._handle is not None
        self.received += len(data)
        if self.received > self._limit:
            raise UploadRefused("upload_too_large", limit_bytes=self._limit)
        if self.received > self._reserved:
            try:
                self._reserve(min(self._limit, self.received + _RESERVE_STEP))
            except UploadRefused:
                self._reserve(self.received)  # What is left may be enough for the rest.
        self._need_disk(len(data))
        self._handle.write(data)
        self.head = self.head or bytes(data[:_HEAD_BYTES])
        self.digest.update(data)

    def finish(self, upload: UnsentUpload) -> None:
        assert self._handle is not None
        self._handle.truncate(self.received)
        self._handle.close()
        self._uploads._keep(self._path, upload)

    def discard(self) -> None:
        """Remove what an unfinished upload left; nothing is left of a finished one."""
        if self._handle is not None:
            try:
                self._handle.close()
            except OSError:
                logger.warning("an unfinished upload could not be flushed")
        self._path.unlink(missing_ok=True)
        if not self._target.exists():
            self._uploads._record(self._target.name).unlink(missing_ok=True)

    def _reserve(self, total: int) -> None:
        assert self._handle is not None
        self._uploads._reserve(self._path, total, self._handle)
        self._reserved = total

    def _need_disk(self, size: int) -> None:
        if shutil.disk_usage(self._uploads._directory).free < size + DISK_RESERVE_BYTES:
            raise UploadRefused("upload_storage_full")


async def run_in_thread(work: Callable[[], _Result]) -> _Result:
    """Run ``work`` in a thread and, when cancelled, still wait for it to end.

    Otherwise the file would be closed and deleted while the thread writes to it.
    """
    task = asyncio.ensure_future(asyncio.to_thread(work))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait({task})
        raise


async def _while_arriving(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """Pass the chunks on, unless the connection stops or crawls."""
    now = asyncio.get_running_loop().time
    window_end, arrived = now() + SLOW_WINDOW_SECONDS, 0
    while True:
        try:
            async with asyncio.timeout(IDLE_SECONDS):
                chunk = await anext(chunks, None)
        except TimeoutError:
            raise UploadRefused("upload_invalid") from None
        if chunk is None:
            return
        yield chunk
        arrived += len(chunk)
        if now() >= window_end:
            if arrived < SLOW_WINDOW_BYTES:
                raise UploadRefused("upload_invalid")
            window_end, arrived = now() + SLOW_WINDOW_SECONDS, 0


def _stored_name(filename: str) -> str:
    """A name safe on the disk and short enough, with its extension."""
    name = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if name.lower() in FileTypeRouter.get_supported_extensions():
        name = f"file{name}"  # Otherwise ".pdf" would lose its dot and its type.
    name = safe_filename(name)
    stem, suffix = os.path.splitext(name)
    room = _MAX_NAME_BYTES - len(suffix.encode())
    if room <= 0:
        stem, suffix, room = name, "", _MAX_NAME_BYTES
    return stem.encode()[:room].decode(errors="ignore") + suffix


def _name_and_type(name: str, announced: str, head: bytes) -> tuple[str, str]:
    """The type the file has, and its name with an ending that fits a picture or PDF.

    Whether a file goes to the picture channel or to the parser is decided from both, in several
    places; a PDF called ``scan.png`` would reach neither.
    """
    by_name = FileTypeRouter.mime_type_for(name)
    actual = _picture_or_pdf(head)
    if actual:
        kind = actual.split("/")[0] if actual.startswith("image/") else actual
        if not by_name.startswith(kind):
            name = _stored_name(name + _ENDINGS[actual])
        return name, actual
    kind = announced.split(";", 1)[0].strip().lower()
    if (
        kind == "application/octet-stream"
        or not _MIME_TYPE.fullmatch(kind)
        # The page may be wrong; without a signature the name says more.
        or kind.startswith("image/")
        or kind == "application/pdf"
    ):
        return name, by_name
    return name, kind


def _picture_or_pdf(head: bytes) -> str:
    """The type by the signature of the file, or an empty string."""
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp":
        return {b"heic": "image/heic", b"heix": "image/heic", b"avif": "image/avif"}.get(
            head[8:12], ""
        )
    return next((kind for start, kind in _SIGNATURES.items() if head.startswith(start)), "")


def sweep_all_accounts() -> int:
    """Delete what expired under every data root, those of deleted accounts included."""
    from deeptutor.multi_user import paths

    gone = 0
    for root in (paths.ADMIN_WORKSPACE_ROOT, *paths.USERS_ROOT.glob("*")):
        for directory in (root / _DIRECTORY).glob("account-*"):
            try:
                gone += UnsentUploads(directory).sweep()
            except OSError:
                logger.exception("unsent uploads were not swept")
    return gone


class UnsentUploadSweeper:
    """Runs the sweep at the start of the application and every hour."""

    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="unsent-upload-sweep")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(sweep_all_accounts)
            except Exception:
                logger.exception("the sweep of unsent uploads failed")
            await asyncio.sleep(SWEEP_SECONDS)


_sweeper = UnsentUploadSweeper()


async def start_unsent_upload_sweep(_application_container: object) -> None:
    await _sweeper.start()


async def stop_unsent_upload_sweep(_application_container: object) -> None:
    await _sweeper.stop()


__all__ = [
    "UnsentUpload",
    "UnsentUploads",
    "UploadRefused",
    "run_in_thread",
    "size_limit",
    "start_unsent_upload_sweep",
    "stop_unsent_upload_sweep",
    "sweep_all_accounts",
]
