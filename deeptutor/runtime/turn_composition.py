"""Default application composition for explanation history and supporting queries."""

from __future__ import annotations

from deeptutor.services.session.turn_providers import TurnCompositionProviders


def explanation_history(store):
    from deeptutor.capabilities.mastery.memory import MasteryContextBuilder
    from deeptutor.services.session.ports import adapt_session_store, session_summary_client

    ports = adapt_session_store(store)
    return MasteryContextBuilder(ports.reader, ports.history, session_summary_client())


def persona_context(slug):
    from deeptutor.services.persona import get_persona_service, load_visible_for_context

    return load_visible_for_context(slug, workspace=get_persona_service()) if slug else ""


def task_context(workspace_id, session_id):
    from deeptutor.services.task_board import get_task_board_store

    return get_task_board_store(migrate_legacy=False).context_text(workspace_id, session_id)


def link_tasks(workspace_id, session_id, task_ids):
    from deeptutor.services.task_board import LinkTasks, get_task_board_store

    get_task_board_store().link_tasks(session_id, LinkTasks(workspace_id=workspace_id, task_ids=task_ids))




def turn_composition_providers() -> TurnCompositionProviders:
    """Build the providers consumed by the session turn runtime."""
    return TurnCompositionProviders(
        explanation_history=explanation_history,
        persona_context=persona_context,
        task_context=task_context,
        link_tasks=link_tasks,
    )
