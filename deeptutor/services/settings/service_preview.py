# Modified by the Gradus project, 2026.
"""Draft-only search and speech-recognition checks with bounded lifetimes."""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import AsyncIterator

from deeptutor.services.voice.discovery import selected_catalog

MAX_AUDIO_BYTES = 8 * 1024 * 1024
AUDIO_TYPES = {
    "audio/wav": "sample.wav",
    "audio/x-wav": "sample.wav",
    "audio/mpeg": "sample.mp3",
    "audio/mp3": "sample.mp3",
    "audio/mp4": "sample.m4a",
    "audio/x-m4a": "sample.m4a",
    "audio/webm": "sample.webm",
    "audio/ogg": "sample.ogg",
    "audio/flac": "sample.flac",
}


def validate_input(service: str, text: str, audio: str, content_type: str) -> bytes:
    if service not in {"search", "stt"}:
        raise ValueError("Unsupported preview service.")
    if service != "stt":
        if not text.strip() or len(text) > 2000:
            raise ValueError("Enter between 1 and 2000 characters.")
        return b""
    if content_type not in AUDIO_TYPES:
        raise ValueError("Choose a WAV, MP3, M4A, WebM, OGG or FLAC audio file.")
    if len(audio) > ((MAX_AUDIO_BYTES + 2) // 3) * 4:
        raise ValueError("Audio samples must be at most 8 MB.")
    try:
        raw = base64.b64decode(audio, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("The audio sample could not be read.") from exc
    if not raw or len(raw) > MAX_AUDIO_BYTES:
        raise ValueError("Choose a non-empty audio sample of at most 8 MB.")
    return raw


async def preview_events(
    catalog: dict,
    service: str,
    profile_id: str,
    model_id: str | None,
    text: str,
    audio: bytes = b"",
    content_type: str = "",
) -> AsyncIterator[dict]:
    catalog = selected_catalog(catalog, service, profile_id, model_id)
    queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=16)

    async def execute() -> dict:
        if service == "search":
            from deeptutor.services.config.provider_runtime import resolve_search_runtime_config
            from deeptutor.services.settings.provider_probe import test_search_access

            config = resolve_search_runtime_config(catalog=catalog)
            result = await asyncio.to_thread(
                test_search_access,
                config.requested_provider,
                config.base_url,
                config.api_key,
                proxy=config.proxy or "",
                max_results=config.max_results,
                require_results=False,
                query=text,
            )
            rows = result.search_results or result.citations
            return {
                "type": "result",
                "kind": "search",
                "text": result.answer[:12000],
                "results": [
                    {"title": r.title[:500], "url": r.url[:4000], "snippet": r.snippet[:2000]}
                    for r in rows[:10]
                ],
            }
        if service == "stt":
            from deeptutor.services.voice import transcribe_audio

            transcript = await transcribe_audio(
                audio,
                catalog=catalog,
                filename=AUDIO_TYPES[content_type],
                content_type=content_type,
            )
            return {"type": "result", "kind": "transcript", "text": transcript[:24000]}
    task = asyncio.create_task(execute())
    pending = None
    try:
        yield {"type": "progress", "phase": "requesting"}
        async with asyncio.timeout(120):
            while not task.done():
                pending = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait(
                    {task, pending}, timeout=10, return_when=asyncio.FIRST_COMPLETED
                )
                if pending in done:
                    yield pending.result()
                else:
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
                    if not task.done():
                        yield {"type": "heartbeat"}
                pending = None
            yield await task
    except TimeoutError:
        yield {"type": "error", "code": "timeout"}
    except Exception:
        # Provider errors may include credentials, request bodies and signed URLs.
        yield {"type": "error", "code": "failed"}
    finally:
        task.cancel()
        if pending:
            pending.cancel()
        await asyncio.gather(task, *([pending] if pending else []), return_exceptions=True)
