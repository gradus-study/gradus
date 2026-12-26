# MIT-licensed project file (not derived from DeepTutor sources).
"""Recurrence boundaries and edits persisted through independent store connections."""

from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from deeptutor.services.calendar.models import EventInput, EventPatch, EventPatchRequest
from deeptutor.services.calendar.recurrence import parse_instant
from deeptutor.services.calendar.store import CalendarStore


@pytest.fixture
def store(tmp_path):
    return CalendarStore(tmp_path / "calendar.sqlite")


def listing(store, start, end):
    return CalendarStore(store.path).occurrences(parse_instant(start), parse_instant(end), "UTC")[
        "occurrences"
    ]


@pytest.mark.parametrize(
    "start,end,tzid,rule,range_end,expected",
    [
        (
            "2026-01-31T09:00:00Z",
            "2026-01-31T10:00:00Z",
            "UTC",
            "FREQ=MONTHLY;COUNT=3",
            "2026-07-01T00:00:00Z",
            [
                ("2026-01-31T09:00:00Z", "2026-01-31T10:00:00Z"),
                ("2026-03-31T09:00:00Z", "2026-03-31T10:00:00Z"),
                ("2026-05-31T09:00:00Z", "2026-05-31T10:00:00Z"),
            ],
        ),
        (
            "2024-02-29T09:00:00Z",
            "2024-02-29T10:00:00Z",
            "UTC",
            "FREQ=YEARLY;COUNT=3",
            "2033-01-01T00:00:00Z",
            [
                ("2024-02-29T09:00:00Z", "2024-02-29T10:00:00Z"),
                ("2028-02-29T09:00:00Z", "2028-02-29T10:00:00Z"),
                ("2032-02-29T09:00:00Z", "2032-02-29T10:00:00Z"),
            ],
        ),
        (
            "2026-10-18T07:00:00Z",
            "2026-10-18T08:00:00Z",
            "Europe/Berlin",
            "FREQ=WEEKLY;UNTIL=20261101T080000Z",
            "2026-11-15T00:00:00Z",
            [
                ("2026-10-18T07:00:00Z", "2026-10-18T08:00:00Z"),
                ("2026-10-25T08:00:00Z", "2026-10-25T09:00:00Z"),
                ("2026-11-01T08:00:00Z", "2026-11-01T09:00:00Z"),
            ],
        ),
        (
            "2026-03-22T08:00:00Z",
            "2026-03-22T09:00:00Z",
            "Europe/Berlin",
            "FREQ=WEEKLY;UNTIL=20260329T065959Z",
            "2026-04-15T00:00:00Z",
            [("2026-03-22T08:00:00Z", "2026-03-22T09:00:00Z")],
        ),
    ],
    ids=["month-end-skips-short-months", "leap-years", "fall-dst-inclusive-until", "before-until"],
)
def test_recurrence_keeps_exact_dates_duration_and_cutoff(
    store, start, end, tzid, rule, range_end, expected
):
    store.create(EventInput(title="Study", start=start, end=end, tzid=tzid, rrule=rule))
    rows = listing(store, "2024-01-01T00:00:00Z", range_end)
    assert [(row.start, row.end) for row in rows] == expected
    assert [row.occurrence for row in rows] == [start for start, _ in expected]


def test_deleted_month_end_cannot_be_reintroduced_by_an_override(store):
    event = store.create(
        EventInput(
            title="Study",
            start="2026-01-31",
            end="2026-02-01",
            all_day=True,
            rrule="FREQ=MONTHLY;COUNT=3",
        )
    )["event"]
    moved = store.update(
        event.id,
        EventPatchRequest(
            scope="this",
            occurrence="2026-03-31",
            changes=EventPatch(title="Moved study", start="2026-04-02", end="2026-04-03"),
        ),
    )
    before = listing(store, "2026-01-01T00:00:00Z", "2026-07-01T00:00:00Z")
    assert [(row.start, row.title, row.occurrence) for row in before] == [
        ("2026-01-31", "Study", "2026-01-31"),
        ("2026-04-02", "Moved study", "2026-03-31"),
        ("2026-05-31", "Study", "2026-05-31"),
    ]
    override = next(row for row in before if row.start == "2026-04-02")
    deleted = store.delete(override.event_id, "this")
    assert deleted["revision"] == moved["revision"] + 1
    assert [
        row.start for row in listing(store, "2026-01-01T00:00:00Z", "2026-07-01T00:00:00Z")
    ] == [
        "2026-01-31",
        "2026-05-31",
    ]
    store.restore(deleted["undo_token"])
    assert listing(store, "2026-01-01T00:00:00Z", "2026-07-01T00:00:00Z") == before


def test_simultaneous_partial_edits_keep_both_fields_and_revisions(store):
    event = store.create(
        EventInput(title="Study", start="2026-01-31T09:00:00Z", end="2026-01-31T10:00:00Z")
    )["event"]
    connections = [CalendarStore(store.path), CalendarStore(store.path)]
    ready = threading.Barrier(2)
    revision = store.revision()

    def edit(pair):
        connection, changes = pair
        ready.wait(timeout=5)
        return connection.update(event.id, EventPatchRequest(changes=EventPatch(**changes)))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(edit, zip(connections, [{"title": "Renamed"}, {"notes": "Bring notes"}]))
        )
    assert sorted(result["revision"] for result in results) == [revision + 1, revision + 2]
    [row] = listing(store, "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z")
    assert (row.title, row.notes) == ("Renamed", "Bring notes")
    assert (row.start, row.end) == ("2026-01-31T09:00:00Z", "2026-01-31T10:00:00Z")
    assert CalendarStore(store.path).revision() == revision + 2
