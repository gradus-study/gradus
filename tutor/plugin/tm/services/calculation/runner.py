"""Time-bounded one-shot engines, numerical cross-check, and tri-state merge."""

import ast
import concurrent.futures
import importlib.util
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import maxima
from .syntax import InvalidProblem, engine_order, infinite_claim, validate
from .types import Evidence, Result

ROOT = Path(__file__).resolve().parents[4]
WORKER = Path(__file__).with_name("worker.py")
#: Left between the worker's own deadline and the one that kills it.
OUTPUT_SECONDS = .4
LAUNCHER = Path(__file__).with_name("sandbox.py")


def group_rss(pid):
    total = 0
    pending = [pid]
    visited = set()
    page_size = os.sysconf("SC_PAGE_SIZE")
    while pending:
        current = pending.pop()
        if current in visited:
            continue
        visited.add(current)
        process = Path("/proc") / str(current)
        try:
            fields = (process / "statm").read_text().split()
            total += int(fields[1]) * page_size
        except (OSError, ValueError, IndexError):
            pass
        for path in process.glob("task/*/children"):
            try:
                pending.extend(int(child) for child in path.read_text().split())
            except (OSError, ValueError):
                continue
    return total


def _dependency_paths():
    """Return only sys.path entries needed by the isolated calculation worker."""
    paths = []
    for module_name in ("sympy", "mpmath"):
        spec = importlib.util.find_spec(module_name)
        origin = getattr(spec, "origin", None) if spec else None
        if not origin or origin in ("built-in", "frozen"):
            continue
        origin_path = Path(origin).resolve()
        # Both dependencies are regular packages. Only their import root is
        # useful; an arbitrary ancestor containing the file is not.
        import_root = origin_path.parent.parent
        for entry in sys.path:
            try:
                entry_path = Path(entry or os.curdir).resolve()
            except (OSError, ValueError):
                continue
            if entry_path == import_root and str(entry_path) not in paths:
                paths.append(str(entry_path))
                break
    return paths


def _stderr_summary(stderr):
    # Summarize diagnostic structure, never arbitrary exception messages or
    # source lines: either can contain environment values or student input.
    missing_library = re.search(r"error while loading shared libraries: ([\w.+-]+):", stderr)
    if missing_library:
        return f"loader_missing_library:{missing_library[1][:100]}"
    if "seccomp_unavailable" in stderr:
        return "sandbox_unavailable:seccomp_unavailable"
    if "unsupported_sandbox_platform" in stderr:
        return "sandbox_unavailable:unsupported_platform"
    exceptions = re.findall(r"^([A-Za-z_]\w*(?:Error|Exception))(?::|$)", stderr, re.MULTILINE)
    missing_module = re.search(r"ModuleNotFoundError: No module named '([\w.]+)'", stderr)
    if missing_module:
        return f"ModuleNotFoundError:{missing_module[1][:100]}"
    if exceptions:
        return exceptions[-1][:100]
    return "stderr_present" if stderr.strip() else ""


def _python_command(home):
    """Use the running interpreter's loader and libpython, without LD_* env."""
    loader = None
    library = None
    for line in Path("/proc/self/maps").read_text().splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) != 6 or not fields[5].startswith("/"):
            continue
        path = Path(fields[5])
        if path.name.startswith(("ld-linux-", "ld-musl-")):
            loader = str(path)
        if path.name.startswith("libpython") and ".so" in path.name:
            library = str(path.parent)
    if loader and library:
        wrapper = Path(home) / "python"
        wrapper.write_text(
            "#!/bin/sh\nexec "
            + " ".join(map(shlex.quote, (
                loader, "--library-path", library, "--argv0", sys.executable,
                sys.executable,
            )))
            + ' "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o700)
        # argv0 stays the real interpreter: a relocatable (uv) Python finds its
        # stdlib and pyvenv.cfg from argv0, so a temp-dir argv0 loses encodings.
        return [loader, "--library-path", library, "--argv0", sys.executable,
                sys.executable], str(wrapper)
    return [sys.executable], None


#: What one engine may hold, in MB. Several run at once beside the service, inside its container's limit.
ENGINE_MEMORY_MB = 384


def run_process(command, timeout, *, payload=None, memory_limit_mb=ENGINE_MEMORY_MB,
                capture_stderr=False):
    """Kill the entire session on deadlines, including inherited pipe holders."""
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryDirectory(prefix="gradus-calc-home-") as home, \
            tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "LANG": "C.UTF-8",
            "HOME": home,
        }
        python, wrapper = _python_command(home)
        if wrapper and command[0] == sys.executable:
            command = [wrapper, *command[1:]]
        process = subprocess.Popen(
            [*python, "-I", str(LAUNCHER), *command],
            stdin=subprocess.PIPE if payload is not None else subprocess.DEVNULL,
            stdout=output, stderr=errors if capture_stderr else output,
            start_new_session=True,
            cwd=ROOT, env=env,
        )
        try:
            if payload is not None:
                try:
                    process.stdin.write(payload)
                    process.stdin.close()
                except BrokenPipeError:
                    pass
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(command, timeout)
            while process.poll() is None:
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(command, timeout)
                if group_rss(process.pid) > memory_limit_mb * 1024**2:
                    raise MemoryError("memory_limit")
                time.sleep(.02)
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise
        finally:
            # Also reap descendants after an early/failed parent exit.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        output.seek(0)
        stdout = output.read(65536).decode("utf-8", "replace")
        if capture_stderr:
            errors.seek(0, os.SEEK_END)
            errors.seek(max(0, errors.tell() - 8192))
            stderr = errors.read(8192).decode("utf-8", "replace")
            result = process.returncode, stdout, stderr
        else:
            result = process.returncode, stdout
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired(command, timeout)
        return result


def run_engine(engine, problem, trees, timeout, maxima_command):
    try:
        if engine == "maxima":
            if shutil.which(maxima_command) is None:
                return Evidence(engine, "无法判断", "engine_unavailable")
            with tempfile.TemporaryDirectory(prefix="gradus-calc-") as directory:
                source = Path(directory) / "check.mac"
                source.write_text(maxima.script(problem, trees), encoding="utf-8")
                code, output = run_process(
                    [maxima_command, "--very-quiet", "-b", str(source)], timeout,
                )
            return maxima.decode(output) if code == 0 else Evidence(engine, "无法判断", "engine_exit")
        if engine not in ("sympy", "numeric"):
            # Reserved adapter boundary for a future Giac implementation.
            return Evidence(engine, "无法判断", "engine_not_implemented")
        command = [
            sys.executable, "-I", str(WORKER),
            "--import-paths", json.dumps(_dependency_paths()), engine,
            # A point on the monotonic clock, which parent and child share.
            *([str(time.monotonic() + timeout - OUTPUT_SECONDS)] if timeout > 2 * OUTPUT_SECONDS else []),
        ]
        code, output, stderr = run_process(
            command, timeout,
            payload=json.dumps(problem).encode(),
            capture_stderr=True,
        )
        if code:
            detail = _stderr_summary(stderr) or f"exit_code:{code}"
            return Evidence(engine, "无法判断", f"worker_exit:{detail}"[:400])
        value = json.loads(output)
        if value["engine"] != engine or value["verdict"] not in ("成立", "不成立", "无法判断"):
            raise ValueError("worker_protocol")
        return Evidence(engine, value["verdict"], str(value["detail"])[:400], value["method"],
                        value.get("defined") is True)
    except subprocess.TimeoutExpired:
        return Evidence(engine, "无法判断", "timeout")
    except FileNotFoundError:
        return Evidence(engine, "无法判断", "engine_unavailable")
    except MemoryError:
        return Evidence(engine, "无法判断", "memory_limit")
    except Exception as exc:  # noqa: BLE001 -- process/protocol failures are not mathematical results
        return Evidence(engine, "无法判断", f"engine_error:{type(exc).__name__}")


def needs_convergence(evidence, numeric, has_limit):
    """Take back a symbolic "holds" about integrals or series that may have no value in part of the range.

    An algebra system integrates 1/(t-5)**2 from 0 to a letter by formula, past t = 5 as well, and may
    keep one branch of abs(t-5) for all of it, or leave out that n = m is an exception. Either
    the numeric worker ruled these out, or it computed and confirmed a claim without variables.
    """
    if numeric.defined or (numeric.verdict == "成立" and not has_limit):
        return evidence
    return [Evidence(e.engine, "无法判断", f"range_not_confirmed; {e.detail}"[:400], e.method)
            if e.verdict == "成立" else e for e in evidence]


def merge(symbolic, numeric):
    evidence = (*symbolic, numeric)
    decided = [e for e in evidence if e.verdict != "无法判断"]
    if len({e.verdict for e in decided}) > 1:
        return Result("无法判断", (*evidence, Evidence("coordinator", "无法判断", "symbolic_numeric_conflict", "conflict")))
    return Result(decided[0].verdict if decided else "无法判断", evidence)


def verify(
    problem: Mapping[str, Any], *, timeout_seconds: float = 5.0,
    symbolic_budget_seconds: float = 8.0, maxima_command: str = "maxima",
) -> Result:
    """Verify a neutral eq/rel problem; invalid input raises InvalidProblem.

    timeout_seconds includes cold start, per engine. Numerical success is
    explicitly marked sampling, and is not a mathematical proof.
    Invalid timeout arguments raise ValueError. Callers must catch both errors.
    This is synchronous; async callers must run it in a worker thread.
    """
    for value in (timeout_seconds, symbolic_budget_seconds):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError("timeout must be finite and positive")
    # Discard replay metadata before serialization; truth/notes are not engine
    # input. Copy mutable domains before starting concurrent work.
    if not isinstance(problem, Mapping):
        raise InvalidProblem("problem_type")
    problem = dict(problem)
    validate(problem)
    fields = ("kind", "lhs", "rhs", "expr", "op", "vars", "category", "cat")
    problem = json.loads(json.dumps({key: problem[key] for key in fields if key in problem}))
    trees = validate(problem)
    order = engine_order(problem, trees)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        numeric = pool.submit(run_engine, "numeric", problem, trees, timeout_seconds, maxima_command)
        deadline = time.monotonic() + symbolic_budget_seconds
        evidence = []
        for engine in order:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                evidence.append(Evidence(engine, "无法判断", "symbolic_budget_exhausted"))
                break
            result = run_engine(engine, problem, trees, min(timeout_seconds, remaining), maxima_command)
            evidence.append(result)
            if result.verdict != "无法判断":
                break
        numeric_result = numeric.result()
    has_limit = any(
        isinstance(node, ast.Call) and node.func.id == "limit"
        for tree in trees for node in ast.walk(tree)
    )
    if not infinite_claim(problem, trees) and any(
            isinstance(node, ast.Call) and node.func.id in ("integrate", "summ")
            for tree in trees for node in ast.walk(tree)):
        evidence = needs_convergence(evidence, numeric_result, has_limit)
    if has_limit and numeric_result.verdict == "成立":
        numeric_result = Evidence(
            "numeric", "无法判断", "limit_numeric_cannot_prove", "sampling", numeric_result.defined,
        )
    if infinite_claim(problem, trees) and all(e.verdict == "无法判断" for e in evidence):
        # A value that seems to settle may still grow slowly; sampling may only contradict a proof.
        return Result("无法判断", (*evidence, numeric_result))
    has_residue = any(n.func.id == "residue" for t in trees for n in ast.walk(t) if isinstance(n, ast.Call))
    if has_residue and numeric_result.verdict == "无法判断":
        return Result("无法判断", (*evidence, numeric_result))
    return merge(evidence, numeric_result)
