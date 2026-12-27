# Modified by the Gradus project, 2026.
"""Per-turn tool composition policy for capability pipelines.

Owns the rule "given the user's composer toggles + the turn's context
flags, what tools should be enabled?". Lives outside any single pipeline
so capabilities share the same rules for user toggles and mounted tools.

Two pieces:

* :data:`AUTO_MOUNTED_TOOLS` — tools whose mounting is owned by the
  pipeline (auto-on under specific conditions), not by user toggles.
  Membership here hides the tool from the user's composer / settings UI.
* :func:`compose_enabled_tools` — pure function that takes the user's
  toggled list + a :class:`ToolMountFlags` and returns the final, ordered
  enabled-tool list for one turn.

Callers resolve their own flags from selected KBs, source index and enabled modules.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import json
from typing import Any

from deeptutor.access.account import get_current_user_or_none
from deeptutor.modules.catalog import module_enabled
from deeptutor.tools.builtin import (
    BUILTIN_TOOL_NAMES,
    CONFIGURABLE_BUILTIN_TOOL_NAMES,
    USER_TOGGLEABLE_TOOL_NAMES,
)

# Tools whose mounting is owned by the pipeline (auto-on under specific
# context conditions), not by the user's composer toggles. Membership here
# hides the tool from ``{tool_list}`` until its corresponding condition fires
# in :func:`compose_enabled_tools`. Derived from
# ``CONFIGURABLE_BUILTIN_TOOL_NAMES`` so the grant editor and the
# auto-mount set can never drift apart.
AUTO_MOUNTED_TOOLS: frozenset[str] = frozenset(CONFIGURABLE_BUILTIN_TOOL_NAMES)

# Conditional auto-mounts: tool name -> the ``ToolMountFlags`` attribute that
# gates it. Single source of truth shared by the default composition (mount
# when the flag is set) and the authoritative capability path (a capability's
# declared built-in is dropped when its gate is unmet — e.g. ``rag`` without a KB).
# Insertion order fixes the default surface's conditional-tool order.
_CONDITIONAL_MOUNT_FLAGS: dict[str, str] = {
    "preprint": "has_scientific_research",
    "research_audit": "has_scientific_research",
    "research_lit": "has_scientific_research",
    "rag": "has_kb",
    "kb_files": "has_kb",
    "knowledge_frontier": "has_kb",
    "read_source": "has_sources",
    "question_bank": "has_question_bank",
    "read_skill": "has_skills",
    "load_tools": "has_deferred_tools",
    # The single execution surface for source code and shell scripts.
    "exec": "has_exec",
    "mastery_topics": "has_mastery_topics",
    "mastery_sessions": "has_mastery_nav",
    "mastery_open_session": "has_mastery_nav",
    "mastery_new_session": "has_mastery_nav",
}

# Built-ins that survive an exclusive knowledge capability when other KBs are
# co-selected: retrieval over them, and enumeration of what they hold.
_KB_COEXISTING_TOOLS: tuple[str, ...] = ("rag", "kb_files", "knowledge_frontier")

# The workspace is the user's shared content surface, not a capability or an
# optional enhancement.  These tools therefore survive exclusive capability
# surfaces and caller built-in filters.
WORKSPACE_BASELINE_TOOLS: tuple[str, ...] = (
    "workspace_list",
    "workspace_read",
    "workspace_search",
    "workspace_present",
)


def default_optional_tools(excluded: Iterable[str] = ()) -> list[str]:
    """Return the user-toggleable tool list (chat's default set).

    Sourced from :mod:`deeptutor.tools.builtin` so the /settings/tools UI
    and the pipelines can never disagree about which tools the user
    actually controls.
    """
    excluded_set = frozenset(excluded)
    return [
        name
        for name in USER_TOGGLEABLE_TOOL_NAMES
        if name in BUILTIN_TOOL_NAMES
        and name not in excluded_set
        and name not in AUTO_MOUNTED_TOOLS
    ]


def admin_enabled_optional_tools() -> list[str]:
    """Read the administrator's enabled user-toggleable tools.

    Missing or unreadable settings retain the default toggleable set.
    """
    from deeptutor.multi_user.paths import get_admin_path_service

    try:
        path = get_admin_path_service().get_settings_file("interface")
        if not path.exists():
            return list(USER_TOGGLEABLE_TOOL_NAMES)
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return list(USER_TOGGLEABLE_TOOL_NAMES)

    value = data.get("enabled_optional_tools") if isinstance(data, dict) else None
    if not isinstance(value, list):
        return list(USER_TOGGLEABLE_TOOL_NAMES)
    allowed = set(USER_TOGGLEABLE_TOOL_NAMES)
    seen: set[str] = set()
    out: list[str] = []
    for name in value:
        if isinstance(name, str) and name in allowed and name not in seen:
            seen.add(name)
            out.append(name)
    return out


@dataclass(frozen=True)
class ToolMountFlags:
    """Per-turn flags that drive the auto-mount policy.

    Each capability resolves these from its own context (chat inspects
    ``UnifiedContext.knowledge_bases``, the source index and enabled modules).
    """

    has_kb: bool = False
    has_sources: bool = False
    has_question_bank: bool = False
    has_skills: bool = False
    has_deferred_tools: bool = False
    has_scientific_research: bool = False
    has_exec: bool = False
    #: The learner has at least one mastery topic to be sent back to.
    has_mastery_nav: bool = False
    #: …and this turn is not itself a mastery turn. The tutoring surface has
    #: ``mastery_paths`` for reading the atlas, so listing topics twice with
    #: two differently-named tools only invites the model to pick the wrong
    #: one. The hand-off tools stay mounted there: sending the learner to
    #: another topic's own screen is safer mid-course than re-pointing the
    #: conversation under them.
    has_mastery_topics: bool = False


def compose_enabled_tools(
    *,
    registry: Any,
    requested_tools: list[str] | None,
    optional_whitelist: list[str],
    mount_flags: ToolMountFlags,
    capability_owned: Iterable[str] = (),
    exclusive: bool = False,
    builtin_whitelist: set[str] | None = None,
    forced: Iterable[str] = (),
    suppressed: Iterable[str] = (),
) -> list[str]:
    """Compose the per-turn enabled-tool list.

    Order:

    1. User-toggled tools (filtered through ``get_enabled`` so unknown tools
       never sneak in, intersected with ``optional_whitelist`` so only
       legitimate composer toggles are respected).
    2. Conditional auto-mounts (:data:`_CONDITIONAL_MOUNT_FLAGS`: ``rag`` if a
       KB is attached, ``read_source`` if a source index exists, …).
    3. Active loop capabilities' *owned* tools (``capability_owned``) — the
       capability's own tools, added on top.
    4. Always-on auto-mounts (``web_fetch`` / ``github`` / ``ask_user`` /
       ``cron``). ``github`` runs with the server's own login, so only an
       administrator's turn has it.

    A loop capability (solve, mastery) reuses the *full* chat surface and only
    *adds* its owned tools — it never curates or suppresses the reused
    built-ins, so a capability turn respects the user's composer toggles
    exactly as a chat turn does.

    ``exclusive=True`` flips that for the *knowledge* category (an active
    :class:`~deeptutor.capabilities.protocol.KnowledgeCapability`): the turn
    runs on ``capability_owned`` plus the ``ask_user`` floor — no other
    built-ins, no composer toggles. The one exception is ``rag`` when
    ``mount_flags.has_kb`` is set: it serves co-selected KBs the capability does
    not own (e.g. library_search KBs alongside an Obsidian vault), so it coexists
    with the owned surface instead of being dropped (issue #650). The capability
    otherwise owns the surface.

    ``builtin_whitelist`` gates the *built-in* auto-mounts (steps 2 and 4 —
    the :data:`AUTO_MOUNTED_TOOLS` members). ``None`` (the product-chat default)
    means "no gating": every built-in mounts under its usual context condition,
    exactly as before. A set restricts which built-ins may mount.
    It never *adds* tools (a built-in still needs its context gate); it only
    subtracts. User-toggled tools (step 1) and capability-owned tools (step 3)
    are unaffected — they have their own gates.

    ``forced`` tools are appended unconditionally — they bypass both the
    ``builtin_whitelist`` and the context gates.
    ``suppressed`` tools are removed from the final list regardless of how they
    got there. Both apply in the
    ``exclusive`` branch too.

    The result is ordered and deduplicated. ``optional_whitelist`` is still
    expected to exclude ``AUTO_MOUNTED_TOOLS`` via :func:`default_optional_tools`.
    """
    if exclusive:
        owned = [str(name) for name in capability_owned if str(name).strip()]
        # The KB built-ins are the ones that coexist with an exclusive knowledge
        # capability: they serve co-selected KBs the capability's own tools don't
        # touch (e.g. library_search KBs alongside an Obsidian vault). The caller
        # sets ``has_kb`` only for those coexisting KBs, so a pure-capability
        # turn still mounts nothing but ``owned`` + the ``ask_user`` floor (#650).
        extra = (
            [
                name
                for name in _KB_COEXISTING_TOOLS
                if builtin_whitelist is None or name in builtin_whitelist
            ]
            if mount_flags.has_kb
            else []
        )
        return _finalize(
            [*WORKSPACE_BASELINE_TOOLS, *owned, *extra, "ask_user"], forced, suppressed
        )

    def _builtin_allowed(name: str) -> bool:
        return builtin_whitelist is None or name in builtin_whitelist

    composed: list[str] = [
        tool.name
        for tool in registry.get_enabled(requested_tools or [])
        if tool.name in optional_whitelist
    ]
    for tool_name, flag in _CONDITIONAL_MOUNT_FLAGS.items():
        if getattr(mount_flags, flag) and _builtin_allowed(tool_name):
            composed.append(tool_name)
    composed.extend(str(name) for name in capability_owned if str(name).strip())
    is_admin = getattr(get_current_user_or_none(), "is_admin", False)
    for always_on in (
        "web_fetch",
        "github",
        "ask_user",
        "cron",
    ):
        if always_on == "github" and not is_admin:
            continue
        if _builtin_allowed(always_on):
            composed.append(always_on)
    return _finalize([*WORKSPACE_BASELINE_TOOLS, *composed], forced, suppressed)


def _finalize(names: Iterable[str], forced: Iterable[str], suppressed: Iterable[str]) -> list[str]:
    """Append ``forced`` (bypassing all gates), dedupe, then drop ``suppressed``."""
    out = list(names)
    out.extend(str(name) for name in forced if str(name).strip())
    suppressed_set = {str(name) for name in suppressed}
    return [name for name in _ordered_unique(out) if name not in suppressed_set]


def _ordered_unique(names: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        result.append(name)
    return result


def user_has_mastery_topics() -> bool:
    """Whether the learner has any mastery topic worth navigating to.

    Auto-mount gate for the four ``mastery_*`` navigation tools. Same
    fail-closed posture as the other context probes; the probe itself avoids
    creating a store for a learner who has never opened one (see
    ``LearningStore.default_db_path``).
    """
    try:
        if not module_enabled("mastery"):
            return False
        from deeptutor.learning.navigation import learner_has_topics

        return learner_has_topics()
    except Exception:
        return False


def user_has_question_bank() -> bool:
    """Whether the learner has any saved quiz questions.

    Auto-mount gate for ``question_bank``.
    Same fail-closed posture as its siblings.
    """
    try:
        from deeptutor.services.session import get_sqlite_session_store

        return get_sqlite_session_store().has_question_bank_entries()
    except Exception:
        return False


__all__ = [
    "AUTO_MOUNTED_TOOLS",
    "ToolMountFlags",
    "WORKSPACE_BASELINE_TOOLS",
    "admin_enabled_optional_tools",
    "compose_enabled_tools",
    "default_optional_tools",
    "user_has_mastery_topics",
    "user_has_question_bank",
]
