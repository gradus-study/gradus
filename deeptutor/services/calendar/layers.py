# Modified by the Gradus project, 2026.
"""Read-only projections of the selected workspace onto calendar days."""

from __future__ import annotations

from datetime import datetime, timezone
import math

from .models import (
    AutomationRun,
    CalendarLayers,
    FootprintDay,
    FootprintSession,
    ReviewDay,
    ReviewPathCount,
)
from .recurrence import format_instant, zone


def owner_key():
    from deeptutor.access.account import get_current_user
    from deeptutor.services.cron.service import CronOwner

    return CronOwner(kind="chat", user_id=get_current_user().id).key


def read_layers(workspace_id, start, end, tzid):
    from deeptutor.modules.catalog import module_enabled
    from deeptutor.services.cron.service import compute_next_run, get_cron_service
    from deeptutor.services.practice.analytics import calendar_timestamps
    from deeptutor.services.session.ports import session_reader_factory

    tz = zone(tzid)
    lo, hi = start.timestamp(), end.timestamp()

    def day(ts):
        return datetime.fromtimestamp(ts, tz).date().isoformat()

    reviews, footprints = {}, {}

    def review(ts):
        key = day(ts)
        return reviews.setdefault(key, ReviewDay(date=key))

    def footprint(ts):
        key = day(ts)
        return footprints.setdefault(key, FootprintDay(date=key))

    if module_enabled("mastery"):
        from deeptutor.learning.policy import path_display_name
        from deeptutor.learning.scheduler import SpacedRepetitionScheduler
        from deeptutor.learning.storage import LearningStore

        learning = LearningStore()
        scheduler = SpacedRepetitionScheduler()
        for progress, _topic, _count, _interaction in learning.list_topic_snapshots():
            counts = {}
            for task in scheduler.build_review_queue(progress):
                if lo <= task.due_at < hi:
                    key = day(task.due_at)
                    counts[key] = counts.get(key, 0) + 1
            for key, count in counts.items():
                row = reviews.setdefault(key, ReviewDay(date=key))
                row.mastery += count
                row.paths.append(
                    ReviewPathCount(
                        id=progress.book_id, title=path_display_name(progress), count=count
                    )
                )
        from deeptutor.learning.service import LearningService

        for timestamp in LearningService(learning).evidence_timestamps(lo, hi):
            footprint(timestamp).mastery_evidence += 1

    due, reviewed = calendar_timestamps(lo, hi)
    for timestamp in due:
        review(timestamp).practice += 1
    for timestamp in reviewed:
        footprint(timestamp).practice_reviews += 1
    sessions_by_day = {}
    for activity in session_reader_factory().sync_reader(workspace_id).activity(start=lo, end=hi):
        sessions_by_day.setdefault(day(activity.created_at), {})[activity.session_id] = (
            activity.title or ""
        )
    for key, sessions in sessions_by_day.items():
        row = footprints.setdefault(key, FootprintDay(date=key))
        row.session_count = len(sessions)
        row.sessions = [
            FootprintSession(id=id, title=title) for id, title in list(sessions.items())[:20]
        ]

    automations = []
    for job in get_cron_service().list_jobs(owner_key()):
        if job.owner.kind != "chat" or job.owner.workspace_id != workspace_id or not job.enabled:
            continue
        at = job.state.next_run_at_ms
        if at is None:
            continue
        lower = max(int(lo * 1000), int(datetime.now(timezone.utc).timestamp() * 1000))
        if at < lower:
            if job.schedule.kind == "every":
                step = job.schedule.every_seconds * 1000
                at += max(0, math.ceil((lower - at) / step)) * step
            else:
                at = compute_next_run(job.schedule, lower - 1)
        for _ in range(1000):
            if at is None or at >= hi * 1000:
                break
            when = format_instant(datetime.fromtimestamp(at / 1000, timezone.utc))
            automations.append(
                AutomationRun(
                    id=f"{job.id}:{at}",
                    job_id=job.id,
                    name=job.name,
                    message=job.message,
                    at=when,
                    kind=job.schedule.kind,
                    expr=job.schedule.expr,
                    every_seconds=job.schedule.every_seconds,
                    session_id=job.owner.session_id,
                )
            )
            at = compute_next_run(job.schedule, at)
    return CalendarLayers(
        workspace_id=workspace_id,
        reviews=sorted(reviews.values(), key=lambda r: r.date),
        footprints=sorted(footprints.values(), key=lambda r: r.date),
        automations=automations,
    )
