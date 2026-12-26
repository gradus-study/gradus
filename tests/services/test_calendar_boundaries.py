# MIT-licensed project file (not derived from DeepTutor sources).
"""Recurrence boundaries and edits persisted through independent store connections."""

from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from deeptutor.services.calendar.models import (
    CreateCalendar,
    EventInput,
    EventPatch,
    EventPatchRequest,
)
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


def test_editing_one_occurrence_twice_keeps_both_changes(store):
    event = store.create(
        EventInput(
            title="Study",
            start="2026-01-05T09:00:00Z",
            end="2026-01-05T10:00:00Z",
            rrule="FREQ=WEEKLY;COUNT=3",
        )
    )["event"]
    key = "2026-01-12T09:00:00Z"
    store.update(
        event.id,
        EventPatchRequest(scope="this", occurrence=key, changes=EventPatch(title="Review")),
    )
    store.update(
        event.id,
        EventPatchRequest(scope="this", occurrence=key, changes=EventPatch(notes="Chapter 2")),
    )

    rows = listing(store, "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z")
    assert [(row.start, row.title, row.notes, row.occurrence) for row in rows] == [
        ("2026-01-05T09:00:00Z", "Study", "", "2026-01-05T09:00:00Z"),
        ("2026-01-12T09:00:00Z", "Review", "Chapter 2", key),
        ("2026-01-19T09:00:00Z", "Study", "", "2026-01-19T09:00:00Z"),
    ]


def test_following_rename_preserves_later_single_edits(store):
    event = store.create(
        EventInput(
            title="Study",
            start="2026-01-05T09:00:00Z",
            end="2026-01-05T10:00:00Z",
            rrule="FREQ=WEEKLY;COUNT=5",
        )
    )["event"]
    store.update(
        event.id,
        EventPatchRequest(
            scope="this",
            occurrence="2026-01-26T09:00:00Z",
            changes=EventPatch(
                title="Moved study", start="2026-01-27T11:00:00Z", end="2026-01-27T12:00:00Z"
            ),
        ),
    )
    store.update(
        event.id,
        EventPatchRequest(
            scope="following",
            occurrence="2026-01-12T09:00:00Z",
            changes=EventPatch(title="Seminar"),
        ),
    )

    rows = listing(store, "2026-01-01T00:00:00Z", "2026-02-10T00:00:00Z")
    assert [(row.start, row.title, row.occurrence) for row in rows] == [
        ("2026-01-05T09:00:00Z", "Study", "2026-01-05T09:00:00Z"),
        ("2026-01-12T09:00:00Z", "Seminar", "2026-01-12T09:00:00Z"),
        ("2026-01-19T09:00:00Z", "Seminar", "2026-01-19T09:00:00Z"),
        ("2026-01-27T11:00:00Z", "Moved study", "2026-01-26T09:00:00Z"),
        ("2026-02-02T09:00:00Z", "Seminar", "2026-02-02T09:00:00Z"),
    ]


def test_following_reschedule_clears_later_single_edits(store):
    event = store.create(
        EventInput(
            title="Study",
            start="2026-01-05T09:00:00Z",
            end="2026-01-05T10:00:00Z",
            rrule="FREQ=WEEKLY;COUNT=5",
        )
    )["event"]
    store.update(
        event.id,
        EventPatchRequest(
            scope="this",
            occurrence="2026-01-26T09:00:00Z",
            changes=EventPatch(
                title="Moved study", start="2026-01-27T11:00:00Z", end="2026-01-27T12:00:00Z"
            ),
        ),
    )
    store.update(
        event.id,
        EventPatchRequest(
            scope="following",
            occurrence="2026-01-12T09:00:00Z",
            changes=EventPatch(
                start="2026-01-13T10:00:00Z",
                end="2026-01-13T11:00:00Z",
            ),
        ),
    )

    rows = listing(store, "2026-01-01T00:00:00Z", "2026-02-10T00:00:00Z")
    assert [(row.start, row.title, row.occurrence) for row in rows] == [
        ("2026-01-05T09:00:00Z", "Study", "2026-01-05T09:00:00Z"),
        ("2026-01-13T10:00:00Z", "Study", "2026-01-13T10:00:00Z"),
        ("2026-01-20T10:00:00Z", "Study", "2026-01-20T10:00:00Z"),
        ("2026-01-27T10:00:00Z", "Study", "2026-01-27T10:00:00Z"),
        ("2026-02-03T10:00:00Z", "Study", "2026-02-03T10:00:00Z"),
    ]


def test_delete_following_removes_moved_single_edit(store):
    event = store.create(
        EventInput(
            title="Study",
            start="2026-01-05T09:00:00Z",
            end="2026-01-05T10:00:00Z",
            rrule="FREQ=WEEKLY;COUNT=5",
        )
    )["event"]
    moved = store.update(
        event.id,
        EventPatchRequest(
            scope="this",
            occurrence="2026-01-19T09:00:00Z",
            changes=EventPatch(
                title="Moved study", start="2026-01-30T11:00:00Z", end="2026-01-30T12:00:00Z"
            ),
        ),
    )
    rows = listing(store, "2026-01-01T00:00:00Z", "2026-02-10T00:00:00Z")
    moved_occurrence = next(row for row in rows if row.title == "Moved study")
    deleted = store.delete(moved_occurrence.event_id, "following", "2026-01-12T09:00:00Z")

    assert [
        (row.start, row.title, row.occurrence)
        for row in listing(store, "2026-01-01T00:00:00Z", "2026-02-10T00:00:00Z")
    ] == [("2026-01-05T09:00:00Z", "Study", "2026-01-05T09:00:00Z")]
    assert deleted["revision"] == moved["revision"] + 1


def test_dragging_all_day_series_moves_every_date(store):
    event = store.create(
        EventInput(
            title="Study day",
            start="2026-01-05",
            end="2026-01-07",
            all_day=True,
            rrule="FREQ=WEEKLY;COUNT=3",
        )
    )["event"]
    store.update(
        event.id,
        EventPatchRequest(
            scope="all",
            occurrence="2026-01-12",
            changes=EventPatch(start="2026-01-14", end="2026-01-17"),
        ),
    )

    rows = listing(store, "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z")
    assert [(row.start, row.end, row.title, row.occurrence) for row in rows] == [
        ("2026-01-07", "2026-01-10", "Study day", "2026-01-07"),
        ("2026-01-14", "2026-01-17", "Study day", "2026-01-14"),
        ("2026-01-21", "2026-01-24", "Study day", "2026-01-21"),
    ]


def test_renaming_all_keeps_override_dates_and_renames_them_too(store):
    event = store.create(
        EventInput(
            title="Study",
            start="2026-01-05T09:00:00Z",
            end="2026-01-05T10:00:00Z",
            rrule="FREQ=WEEKLY;COUNT=3",
        )
    )["event"]
    store.update(
        event.id,
        EventPatchRequest(
            scope="this",
            occurrence="2026-01-12T09:00:00Z",
            changes=EventPatch(
                title="Moved study", start="2026-01-13T11:00:00Z", end="2026-01-13T12:00:00Z"
            ),
        ),
    )
    store.update(
        event.id,
        EventPatchRequest(
            scope="all",
            occurrence="2026-01-19T09:00:00Z",
            changes=EventPatch(title="Seminar"),
        ),
    )

    rows = listing(store, "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z")
    assert [(row.start, row.title, row.occurrence) for row in rows] == [
        ("2026-01-05T09:00:00Z", "Seminar", "2026-01-05T09:00:00Z"),
        ("2026-01-13T11:00:00Z", "Seminar", "2026-01-12T09:00:00Z"),
        ("2026-01-19T09:00:00Z", "Seminar", "2026-01-19T09:00:00Z"),
    ]


def test_edit_rejects_date_outside_series(store):
    event = store.create(
        EventInput(
            title="Study",
            start="2026-01-05T09:00:00Z",
            end="2026-01-05T10:00:00Z",
            rrule="FREQ=WEEKLY;COUNT=3",
        )
    )["event"]
    with pytest.raises(ValueError, match="does not belong to this series"):
        store.update(
            event.id,
            EventPatchRequest(
                scope="this",
                occurrence="2026-01-13T09:00:00Z",
                changes=EventPatch(title="Wrong date"),
            ),
        )
    assert [
        (row.start, row.title, row.occurrence)
        for row in listing(store, "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z")
    ] == [
        ("2026-01-05T09:00:00Z", "Study", "2026-01-05T09:00:00Z"),
        ("2026-01-12T09:00:00Z", "Study", "2026-01-12T09:00:00Z"),
        ("2026-01-19T09:00:00Z", "Study", "2026-01-19T09:00:00Z"),
    ]


def test_undo_deleted_calendar_fails_without_restoring_events(store):
    calendar = store.create_calendar(CreateCalendar(name="Temporary", color="#112233"))["calendar"]
    event = store.create(
        EventInput(
            calendar_id=calendar.id,
            title="Study",
            start="2026-01-05T09:00:00Z",
            end="2026-01-05T10:00:00Z",
            rrule="FREQ=WEEKLY;COUNT=2",
        )
    )["event"]
    deleted_event = store.delete(event.id)
    store.delete_calendar(calendar.id)

    with pytest.raises(ValueError, match="calendar has been deleted"):
        store.restore(deleted_event["undo_token"])
    assert listing(store, "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z") == []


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
