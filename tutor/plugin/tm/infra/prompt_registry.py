"""Single entry point for Gradus-owned prompt text.

Every model-facing prompt (system prompt, user template, JEV question stem, repair
instruction) is stored under ``runtime/prompts/`` and read through
:class:`PromptRegistry`.  Names stay relative paths without the ``.md`` suffix (for example
``notation/recap_header``).

Layout
------
Most prompt fragments are merged one file per model call (or one file per module when the
fragments are alternatives): ``notation.md`` and so on.  A
merged file holds several sections.  Each section starts with a line::

    <!-- prompt: <section-name> -->

Resolution is:

* names under :attr:`PromptRegistry.STANDALONE_PREFIXES` always resolve to ``<dir>/<rest>.md``;
  a missing one is never misreported as a non-existent section of ``<dir>.md`` (the tuple is empty
  while no name needs it);
* every other ``<dir>/<rest>`` first reads ``<dir>/<rest>.md`` when it exists, then falls
  back to section ``<rest>`` of ``<dir>.md``;
* ``.json`` resources keep their direct-file path.

Section parsing is byte-exact.  The section body is the text after the marker line up to the
next marker line, minus exactly one separator ``"\\n\\n"``; the last section in the file
minus exactly one final ``"\\n"``.  That recovers both fragments that end with a newline and
ones that do not.  A prompt whose original text contains a line that itself starts with
``<!-- prompt:`` cannot be represented this way; the prompt tree has none.

Raw file text and parsed sections are cached separately by ``(path, mtime_ns, size)``, so an
edited merged file invalidates both caches without restarting the process.

``raw`` returns the stored text exactly.  ``get`` returns the model-visible text: the
``<!-- version: N -->`` line at the very start of the asset body is removed, then every
maintainer comment (``<!--`` followed by whitespace) is removed; ``<!--step:n-->`` markers
(no whitespace after ``<!--``) are model-visible and stay.  ``.json`` assets are returned
unchanged.  ``render`` fills the existing ``{name}`` / ``{name:spec}`` placeholders and
leaves every other brace untouched, so prompt files may contain JSON examples
(``{"types": [...]}``) next to real placeholders.

Versions: a markdown asset body starts with ``<!-- version: N -->``; JSON assets
are versioned in ``prompts/_versions.json`` (path -> N).  ``version(name)`` raises
:class:`PromptVersionMissing` when an asset has none.  ``record()`` opens a scope in which
every ``get`` records ``{logical name: version}`` for the turn logs; nested scopes
propagate to the outer one, and ``asyncio.to_thread`` copies the context so threaded reads
are recorded too.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import threading
from typing import Dict, List, Optional, Tuple


class PromptVersionMissing(ValueError):
    """An asset carries no version line (md) and no ``_versions.json`` entry (json)."""

    def __init__(self, path: str) -> None:
        self.path = str(path)
        super().__init__(f"prompt version missing: {path}")


class PromptRegistry:
    """Read prompt assets by name from a runtime prompts directory."""

    PROMPTS_DIRNAME = "prompts"
    RUNTIME_ENV = "TM_RUNTIME_DIR"
    DEFAULT_RUNTIME_DIR = os.path.abspath(
        os.path.join(os.path.dirname(__file__), os.pardir, os.pardir, "runtime")
    )

    #: ``path -> (mtime_ns, size, text)``.  Class-level so every short-lived service object
    #: (``tm`` creates one per turn in several call sites) shares the same read cache.
    _CACHE: Dict[str, Tuple[int, int, str]] = {}
    #: ``path -> (mtime_ns, size, {section: text})`` for merged prompt files.
    _SECTION_CACHE: Dict[str, Tuple[int, int, Dict[str, str]]] = {}
    #: ``(path, section) -> (mtime_ns, size, stripped text)``; same invalidation key as ``_CACHE``.
    _STRIP_CACHE: Dict[Tuple[str, Optional[str]], Tuple[int, int, str]] = {}
    _CACHE_LOCK = threading.RLock()
    _PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::([^{}]*))?\}")
    _SECTION_MARKER = re.compile(r"^<!-- prompt: (.+?) -->\r?\n?$")
    _VERSION_LINE = re.compile(r"^<!-- version: (\d+) -->\n")
    # A maintainer comment is ``<!--`` followed by whitespace. Whole-line comments remove
    # their lines including the final newline; inline ones remove themselves and the blanks
    # before them. ``<!--step:n-->`` has no whitespace after ``<!--`` and stays.
    _COMMENT_LINE = re.compile(r"(?m)^[ \t]*<!--\s.*?-->[ \t]*(?:\n|\Z)", re.DOTALL)
    _COMMENT_INLINE = re.compile(r"[ \t]*<!--\s.*?-->", re.DOTALL)
    _VERSIONS_FILE = "_versions.json"
    #: Innermost active ``record()`` dict; ``None`` outside a recording scope.
    _RECORD: contextvars.ContextVar[Optional[Dict[str, int]]] = contextvars.ContextVar(
        "prompt_registry_record", default=None)

    #: Slash-names that are read only from standalone files, so a missing one reports its own path
    #: instead of a section of a merged ``<dir>.md`` that does not exist.
    STANDALONE_PREFIXES: Tuple[str, ...] = ("dialogue/",)

    def __init__(self, runtime_dir: Optional[os.PathLike[str] | str] = None) -> None:
        base = os.fspath(runtime_dir) if runtime_dir else ""
        if not base:
            # An unset ``valves.runtime_dir`` arrives as ``""``.  Fall back to
            # ``TM_RUNTIME_DIR`` (the service's authoritative runtime root) and finally to the
            # packaged ``plugin/runtime``.  An explicit non-empty ``valves.runtime_dir`` still
            # wins wherever a caller has one.
            base = os.environ.get(self.RUNTIME_ENV) or self.DEFAULT_RUNTIME_DIR
        self.runtime_dir = os.path.abspath(base)

    @property
    def prompts_dir(self) -> str:
        return os.path.join(self.runtime_dir, self.PROMPTS_DIRNAME)

    def path(self, name: str) -> str:
        """Absolute path of the file that stores ``name``.

        For a name that resolves to a section of a merged file this is the merged file path;
        use :meth:`where` when a human-readable ``file#section`` location is needed.
        """
        return self._locate(name)[0]

    def where(self, name: str) -> str:
        """Human-readable location: ``<file>#<section>`` for merged sections, else the file."""
        path, section = self._locate(name)
        return f"{path}#{section}" if section else path

    def _relative(self, name: str) -> str:
        raw = str(name or "").strip()
        if not raw:
            raise ValueError("prompt name is empty")
        if os.path.isabs(raw):
            raise ValueError(f"prompt name must be relative: {name!r}")
        raw = raw.replace("\\", "/")
        parts = raw.split("/")
        if parts[-1].removesuffix(".md").lower() == "readme":
            raise ValueError("README is documentation, not a prompt asset")
        if any(part in ("", ".", "..") for part in parts):
            raise ValueError(f"prompt name must not contain empty/./.. segments: {name!r}")
        return raw

    def exists(self, name: str) -> bool:
        try:
            path, section = self._locate(name)
            if not os.path.isfile(path):
                return False
            return section is None or section in self._read_sections(path)
        except OSError:
            return False

    def raw(self, name: str) -> str:
        """Stored UTF-8 text of ``name``, byte-exact (raises ``OSError`` when unavailable)."""
        path, section = self._locate(name)
        text = self._read(path)
        if section is None:
            return text
        try:
            return self._read_sections(path)[section]
        except KeyError:
            raise FileNotFoundError(
                f"prompt section not found: {section!r} in {path}"
            ) from None

    def get(self, name: str) -> str:
        """Model-visible text of ``name``: version line and maintainer comments stripped.

        ``.json`` assets are returned unchanged (JSON has no comments). The stripped text is
        cached next to the raw text under the same ``(mtime_ns, size)`` key.
        """
        path, section = self._locate(name)
        text = self.raw(name)
        if path.endswith(".json"):
            self._note(name)
            return text
        stat = os.stat(path)
        key = (stat.st_mtime_ns, stat.st_size)
        cache_key = (path, section)
        with self._CACHE_LOCK:
            cached = self._STRIP_CACHE.get(cache_key)
            if cached is not None and (cached[0], cached[1]) == key:
                self._note(name)
                return cached[2]
        stripped = self._strip_model(text)
        with self._CACHE_LOCK:
            self._STRIP_CACHE[cache_key] = (key[0], key[1], stripped)
        self._note(name)
        return stripped

    @classmethod
    def _strip_model(cls, body: str) -> str:
        body = cls._VERSION_LINE.sub("", body, count=1)
        body = cls._COMMENT_LINE.sub("", body)
        body = cls._COMMENT_INLINE.sub("", body)
        return body

    def version(self, name: str) -> int:
        """The asset's version N (>= 1); raises :class:`PromptVersionMissing` when absent."""
        path, _section = self._locate(name)
        value: object = None
        if path.endswith(".json"):
            rel = os.path.relpath(path, self.prompts_dir).replace(os.sep, "/")
            try:
                data = json.loads(self._read(os.path.join(self.prompts_dir, self._VERSIONS_FILE)))
            except (OSError, ValueError):
                data = {}
            if isinstance(data, dict):
                value = data.get(rel)
        else:
            match = self._VERSION_LINE.match(self.raw(name))
            if match:
                value = int(match.group(1))
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise PromptVersionMissing(path)
        return value

    def _logical(self, name: str) -> str:
        """Recording key: name as passed, ``.md`` dropped."""
        raw = str(name or "").strip().replace("\\", "/")
        return raw[:-3] if raw.endswith(".md") else raw

    def _note(self, name: str) -> None:
        active = self._RECORD.get()
        if active is None:
            return
        try:
            version = self.version(name)
        except (PromptVersionMissing, OSError):
            version = 0
        active[self._logical(name)] = version

    @classmethod
    @contextlib.contextmanager
    def record(cls):
        """While active, every ``get`` stores ``{logical name: version}`` in the yielded dict.

        Nested scopes write to the innermost dict and propagate to the outer one on exit.
        ``asyncio.to_thread`` copies the context and shares the dict object, so threaded
        reads are recorded too.
        """
        outer = cls._RECORD.get()
        inner: Dict[str, int] = {}
        token = cls._RECORD.set(inner)
        try:
            yield inner
        finally:
            cls._RECORD.reset(token)
            if outer is not None:
                outer.update(inner)

    def _read(self, path: str) -> str:
        try:
            stat = os.stat(path)
        except OSError:
            raise
        key = (stat.st_mtime_ns, stat.st_size)
        with self._CACHE_LOCK:
            cached = self._CACHE.get(path)
            if cached is not None and (cached[0], cached[1]) == key:
                return cached[2]
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        with self._CACHE_LOCK:
            self._CACHE[path] = (key[0], key[1], text)
        return text

    def _locate(self, name: str) -> Tuple[str, Optional[str]]:
        """Resolve ``name`` to ``(file path, section name or None)``."""
        raw = self._relative(name)
        suffix = os.path.splitext(raw)[1]
        stem = raw[: -len(suffix)] if suffix else raw
        direct = os.path.join(self.prompts_dir, raw if suffix else raw + ".md")
        if os.path.isfile(direct):
            return direct, None
        if suffix in ("", ".md") and self._is_standalone(stem):
            return direct, None
        if suffix in ("", ".md") and "/" in stem:
            directory, _, rest = stem.partition("/")
            return os.path.join(self.prompts_dir, directory + ".md"), rest
        return direct, None

    @classmethod
    def _is_standalone(cls, stem: str) -> bool:
        """Whether ``stem`` is a slash-name backed only by ``<dir>/<rest>.md``."""
        for prefix in cls.STANDALONE_PREFIXES:
            if prefix.endswith("/"):
                if stem.startswith(prefix):
                    return True
            elif stem == prefix:
                return True
        return False

    def _read_sections(self, path: str) -> Dict[str, str]:
        """Parsed sections of a merged file, cached by ``(mtime_ns, size)``."""
        stat = os.stat(path)
        key = (stat.st_mtime_ns, stat.st_size)
        with self._CACHE_LOCK:
            cached = self._SECTION_CACHE.get(path)
            if cached is not None and (cached[0], cached[1]) == key:
                return cached[2]
        text = self._read(path)
        lines = text.splitlines(keepends=True)
        markers: List[Tuple[int, int, str]] = []
        offset = 0
        for line in lines:
            match = self._SECTION_MARKER.match(line)
            if match:
                markers.append((offset, offset + len(line), match.group(1)))
            offset += len(line)
        sections: Dict[str, str] = {}
        for index, (_start, body_start, section) in enumerate(markers):
            end = markers[index + 1][0] if index + 1 < len(markers) else len(text)
            body = text[body_start:end]
            if index + 1 < len(markers):
                if body.endswith("\n\n"):
                    body = body[:-2]
            elif body.endswith("\n"):
                body = body[:-1]
            sections[section] = body
        with self._CACHE_LOCK:
            self._SECTION_CACHE[path] = (key[0], key[1], sections)
        return sections

    def maybe(self, name: str, default: str = "") -> str:
        """``get`` but return ``default`` when the prompt file is missing or unreadable."""
        try:
            return self.get(name)
        except OSError:
            return default

    def render(self, name: str, /, **kwargs: object) -> str:
        """Read a template and fill its ``{name}`` / ``{name:spec}`` placeholders.

        Braces that do not spell a placeholder (for example the JSON snippets embedded in
        several prompts, or LaTeX subscripts) are copied through unchanged.  Referencing a
        name that was not supplied raises ``KeyError`` instead of silently shipping the
        template verbatim.
        """
        def replace(match: "re.Match[str]") -> str:
            key, spec = match.group(1), match.group(2)
            if key not in kwargs:
                raise KeyError(key)
            value = kwargs[key]
            return format(value, spec) if spec else str(value)

        return self._PLACEHOLDER.sub(replace, self.get(name))

__all__ = ["PromptRegistry", "PromptVersionMissing"]
