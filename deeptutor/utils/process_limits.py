# MIT-licensed project file (not derived from DeepTutor sources).
"""Limits a document-reading child process puts on itself before it reads anything.

Run as a script, ``MEMORY_BYTES CPU_SECONDS COMMAND...`` applies them and becomes the command.
"""

from __future__ import annotations

import os
import sys

#: Heap and other private memory of one process; libraries mapped from disk do not count. Two
#: readers at this limit fit beside the web service in the 2560 MB production container. The limit
#: is per process: a PDF process started by a reader has its own. A 195 MB PDF, close to the
#: largest accepted upload, needed at most 473 MB in one process.
DOCUMENT_MEMORY_BYTES = 640 * 1024 * 1024
#: LibreOffice maps more than the readers; ordinary slides and documents convert well below this.
OFFICE_MEMORY_BYTES = 1024 * 1024 * 1024
#: The long-lived PDF page readers also index whole textbooks, so they get more room.
PDF_POOL_MEMORY_BYTES = 1024 * 1024 * 1024
_ERROR_REPORT_BYTES = 32 * 1024 * 1024

#: What a child that will limit its memory needs in its environment before Python starts.
#: Free-threaded Python otherwise takes 1 GiB of writable memory at once, more than the limit
#: allows, and every later request fails. The first setting turns that reservation off, so freed
#: memory also goes back to the system for libraries such as PDFium to use. CPython has the option
#: (Objects/mimalloc/options.c), but only the second one, which makes the reservation count when it
#: is first used, is in the mimalloc manual; it still helps if the first ever disappears.
#: Other builds of Python ignore both.
STARTUP_ENVIRONMENT = {"MIMALLOC_ARENA_RESERVE": "0", "MIMALLOC_ARENA_EAGER_COMMIT": "0"}


def limit_own_memory(limit: int) -> None:
    """Cap this process and every child it starts; never raise a stricter inherited cap.

    Start the process with :data:`STARTUP_ENVIRONMENT`, and call this before numpy is imported.
    """
    # The math library of numpy, which openpyxl loads, reserves stacks for one thread per CPU core.
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    try:
        import resource
    except ImportError:  # Windows development hosts have no such limit.
        return
    soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
    allowed = [limit, *(value for value in (soft, hard) if value != resource.RLIM_INFINITY)]
    resource.setrlimit(resource.RLIMIT_DATA, (min(allowed), hard))
    # If the container still runs out, the kernel should stop a reader, not the web service.
    try:
        with open("/proc/self/oom_score_adj", "w") as score:
            score.write("1000")
    except OSError:
        pass


def make_room_for_error_report() -> None:
    """Raise this process's memory limit a little, so it can still say that it ran out."""
    try:
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
        if soft != resource.RLIM_INFINITY:
            raised = soft + _ERROR_REPORT_BYTES
            allowed = raised if hard == resource.RLIM_INFINITY else min(raised, hard)
            resource.setrlimit(resource.RLIMIT_DATA, (allowed, hard))
    except (ImportError, ValueError, OSError):
        pass


def limit_own_cpu(seconds: int) -> None:
    """Let the kernel stop this process, or a child it starts, after this much processor time."""
    try:
        import resource
    except ImportError:
        return
    _soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
    allowed = seconds if hard == resource.RLIM_INFINITY else min(seconds, hard)
    resource.setrlimit(resource.RLIMIT_CPU, (allowed, hard))


def main(argv: list[str]) -> int:
    limit_own_memory(int(argv[0]))
    limit_own_cpu(int(argv[1]))
    try:
        os.execv(argv[2], argv[2:])
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 127  # What a shell reports for a command it cannot run.


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
