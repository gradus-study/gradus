# Modified by the Gradus project, 2026.
import asyncio
from contextvars import copy_context
import json
import logging
import threading

import pytest

from deeptutor.api.utils.task_log_stream import (
    KnowledgeTaskStreamManager,
    capture_task_logs,
    get_task_stream_manager,
)
from deeptutor.logging import PROCESS_LOG_PRIVATE_ATTR, bind_log_context


@pytest.mark.asyncio
async def test_knowledge_task_stream_emits_process_log_sse_event():
    manager = KnowledgeTaskStreamManager()
    manager.ensure_task("task-1")
    manager.emit_log("task-1", "Indexing started")

    stream = manager.stream("task-1")
    try:
        chunk = await anext(stream)
    finally:
        await stream.aclose()

    lines = chunk.splitlines()
    header, data_line = lines[:2]
    assert header == "event: process_log"
    payload = json.loads(data_line.removeprefix("data: "))
    assert payload["type"] == "process_log"
    assert payload["message"] == "Indexing started"
    assert payload["context"]["task_id"] == "task-1"


@pytest.mark.asyncio
async def test_knowledge_task_stream_keeps_idle_sse_connection_alive():
    manager = KnowledgeTaskStreamManager()
    manager._HEARTBEAT_SECONDS = 0.01
    manager.ensure_task("task-idle")

    stream = manager.stream("task-idle")
    try:
        heartbeat = await asyncio.wait_for(anext(stream), timeout=0.2)
        assert heartbeat == ": keep-alive\n\n"

        manager.emit_log("task-idle", "Indexing resumed")
        event = await asyncio.wait_for(anext(stream), timeout=0.2)
        assert "event: process_log" in event
        assert "Indexing resumed" in event
    finally:
        await stream.aclose()


def test_knowledge_task_stream_emits_structured_failure_metadata():
    manager = KnowledgeTaskStreamManager()
    manager.ensure_task("task-failed")

    manager.emit_failed(
        "task-failed",
        "Rebuild the knowledge base index.",
        details="internal traceback",
        error_code="dense_index_invalid",
        retryable=False,
    )

    event = list(manager._buffers["task-failed"])[-1]
    assert event["event"] == "failed"
    assert event["payload"]["detail"] == "Rebuild the knowledge base index."
    assert event["payload"]["details"] == "internal traceback"
    assert event["payload"]["error_code"] == "dense_index_invalid"
    assert event["payload"]["retryable"] is False


def test_capture_task_logs_forwards_a_propagating_library_logger_once():
    original_instance = KnowledgeTaskStreamManager._instance
    library_logger = logging.getLogger("example_parser.pipeline")
    original_handlers = list(library_logger.handlers)
    original_propagate = library_logger.propagate
    original_level = library_logger.level
    try:
        KnowledgeTaskStreamManager._instance = KnowledgeTaskStreamManager()
        library_logger.handlers = []
        library_logger.propagate = True
        library_logger.setLevel(logging.INFO)

        with capture_task_logs("task-library"):
            library_logger.info("Converted 3 pages")

        manager = get_task_stream_manager()
        events = list(manager._buffers["task-library"])
    finally:
        KnowledgeTaskStreamManager._instance = original_instance
        library_logger.handlers = original_handlers
        library_logger.propagate = original_propagate
        library_logger.setLevel(original_level)

    matches = [
        event
        for event in events
        if event["event"] == "process_log"
        and event["payload"]["logger"] == "example_parser.pipeline"
        and event["payload"]["message"] == "Converted 3 pages"
        and event["payload"]["context"]["task_id"] == "task-library"
    ]
    assert len(matches) == 1


def test_capture_task_logs_excludes_private_library_diagnostics():
    original_instance = KnowledgeTaskStreamManager._instance
    library_logger = logging.getLogger("example_parser")
    original_handlers = list(library_logger.handlers)
    original_propagate = library_logger.propagate
    original_level = library_logger.level
    try:
        KnowledgeTaskStreamManager._instance = KnowledgeTaskStreamManager()
        library_logger.handlers = []
        library_logger.propagate = True
        library_logger.setLevel(logging.INFO)

        with capture_task_logs("task-private"):
            library_logger.error(
                "Stack trace contains sk-secret-must-not-leak",
                extra={PROCESS_LOG_PRIVATE_ATTR: True},
            )

        manager = get_task_stream_manager()
        events = list(manager._buffers["task-private"])
    finally:
        KnowledgeTaskStreamManager._instance = original_instance
        library_logger.handlers = original_handlers
        library_logger.propagate = original_propagate
        library_logger.setLevel(original_level)

    assert events == []


def test_capture_task_logs_keeps_user_stages_and_drops_runtime_noise():
    original_instance = KnowledgeTaskStreamManager._instance
    loggers = {
        name: logging.getLogger(name)
        for name in (
            "root",
            "asyncio",
            "deeptutor.knowledge.progress_tracker",
            "deeptutor.services.rag.pipelines.example_parser.pipeline",
        )
    }
    original_levels = {name: logger.level for name, logger in loggers.items()}
    try:
        KnowledgeTaskStreamManager._instance = KnowledgeTaskStreamManager()
        for logger in loggers.values():
            logger.setLevel(logging.INFO)
        with capture_task_logs("task-curated"):
            loggers["root"].error("Request timed out")
            loggers["asyncio"].error("Event loop is closed")
            loggers["deeptutor.knowledge.progress_tracker"].info("duplicate progress")
            loggers["deeptutor.services.rag.pipelines.example_parser.pipeline"].info(
                "Example parser: submitting manual.pdf"
            )
        events = list(get_task_stream_manager()._buffers["task-curated"])
    finally:
        KnowledgeTaskStreamManager._instance = original_instance
        for name, logger in loggers.items():
            logger.setLevel(original_levels[name])

    messages = [event["payload"]["message"] for event in events]
    assert messages == ["Example parser: submitting manual.pdf"]


def test_completed_task_buffers_are_bounded_and_restore_terminal_event():
    manager = KnowledgeTaskStreamManager()
    manager._MAX_RETAINED_TASKS = 3

    for index in range(8):
        task_id = f"task-{index}"
        manager.ensure_task(task_id)
        manager.emit_log(task_id, "x" * 100)
        manager.emit_complete(task_id)

    assert len(manager._buffers) == 3
    assert len(manager._terminal_tombstones) == 5

    manager.ensure_task("task-0")
    restored = list(manager._buffers["task-0"])
    assert restored[-1]["event"] == "complete"


def test_task_buffer_has_approximate_byte_ceiling():
    manager = KnowledgeTaskStreamManager()
    manager._MAX_BYTES_PER_TASK = 2_000
    manager.ensure_task("large-task")

    for _ in range(20):
        manager.emit_log("large-task", "x" * 500)

    assert manager._buffer_bytes["large-task"] <= manager._MAX_BYTES_PER_TASK
    assert len(manager._buffers["large-task"]) < 20


@pytest.mark.parametrize("context", [{}, {"task_id": "task-other"}])
def test_library_log_outside_the_task_never_reaches_it(monkeypatch, caplog, context):
    """Another account's search runs the same library loggers at the same time."""
    monkeypatch.setattr(KnowledgeTaskStreamManager, "_instance", KnowledgeTaskStreamManager())
    source = logging.getLogger("example_parser")
    caplog.set_level(logging.INFO, logger="example_parser")

    def elsewhere() -> None:
        with bind_log_context(**context):
            source.warning("another account's question")

    with capture_task_logs("task-mine"):
        # A plain thread starts without the task's context, as a request does.
        thread = threading.Thread(target=elsewhere)
        thread.start()
        thread.join()
        source.info("my own line")
        copied = threading.Thread(target=copy_context().run, args=(source.info, "my worker line"))
        copied.start()
        copied.join()

    events = list(get_task_stream_manager()._buffers["task-mine"])
    assert [event["payload"]["message"] for event in events] == ["my own line", "my worker line"]
