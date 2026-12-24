"""REST draft card and the learner's toggle.

The behaviour is fixed (checkboxes write topic sources) but not the path or the body shape, so the
tests assume A1 and A3 and read candidates by their keys.
"""

from __future__ import annotations

import pytest

from tests.acceptance.course_draft.helpers import (
    CANDIDATE_ROUTE,
    DRAFT_ROUTE,
    candidate_source,
    candidates_of,
    create_topic,
    draft_card,
    sources_of,
)

pytestmark = pytest.mark.asyncio

CARD_KEYS = {"id", "group", "kb_name", "title", "source_kind", "source_id", "recommended", "checked"}


async def _upload_candidate(cc_env, path_id: str) -> dict:
    candidates = candidates_of(await draft_card(cc_env, path_id))
    uploads = [c for c in candidates if c["group"] == "upload"]
    assert uploads, "no upload candidate to toggle"
    return uploads[0]


async def test_draft_card_is_served_for_a_topic(cc_env, library):
    """The draft card REST endpoint exists and answers 200 for a goal."""
    created = await create_topic(cc_env, name="线性代数")
    response = await cc_env.api.get(DRAFT_ROUTE.format(path_id=created["path_id"]))
    assert response.status_code == 200, response.text
    assert isinstance(response.json(), (dict, list))


async def test_unknown_topic_is_not_found(cc_env, library):
    """The draft endpoint refuses an unknown topic with 404 (after the known-topic read succeeds)."""
    created = await create_topic(cc_env, name="线性代数")
    known = await cc_env.api.get(DRAFT_ROUTE.format(path_id=created["path_id"]))
    assert known.status_code == 200, known.text
    unknown = await cc_env.api.get(DRAFT_ROUTE.format(path_id="topic_does_not_exist"))
    assert unknown.status_code == 404, unknown.text


async def test_candidate_shape(cc_env, library):
    """Each candidate carries the fields the draft card renders and the toggle needs."""
    created = await create_topic(cc_env, name="线性代数")
    candidates = candidates_of(await draft_card(cc_env, created["path_id"]))
    assert candidates, "no candidates in the draft card"
    for candidate in candidates:
        missing = CARD_KEYS - set(candidate)
        assert not missing, f"candidate {candidate.get('id')!r} lacks {sorted(missing)}"
        assert isinstance(candidate["recommended"], bool) and isinstance(candidate["checked"], bool)


async def test_checking_an_upload_writes_a_topic_source(cc_env, library):
    """The learner's check writes the candidate into the topic sources."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    upload = await _upload_candidate(cc_env, path_id)
    response = await cc_env.api.put(
        CANDIDATE_ROUTE.format(path_id=path_id, candidate_id=upload["id"]), json={"checked": True}
    )
    assert response.status_code == 200, response.text
    wanted = candidate_source(upload)
    ids = {(s.get("kind"), s.get("source_id")) for s in await sources_of(cc_env, path_id)}
    assert (wanted["kind"], wanted["source_id"]) in ids, "checked upload did not reach topic sources"
    after = {c["id"]: c for c in candidates_of(await draft_card(cc_env, path_id))}
    assert after[upload["id"]]["checked"] is True, "draft card does not show the new check"


async def test_unchecking_removes_the_topic_source(cc_env, library):
    """Unchecking takes the candidate's source out of the topic."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    upload = await _upload_candidate(cc_env, path_id)
    url = CANDIDATE_ROUTE.format(path_id=path_id, candidate_id=upload["id"])
    assert (await cc_env.api.put(url, json={"checked": True})).status_code == 200
    assert (await cc_env.api.put(url, json={"checked": False})).status_code == 200
    wanted = candidate_source(upload)
    ids = {(s.get("kind"), s.get("source_id")) for s in await sources_of(cc_env, path_id)}
    assert (wanted["kind"], wanted["source_id"]) not in ids, "unchecked candidate is still a topic source"


async def test_shared_textbook_toggle_round_trips(cc_env, library):
    """A shared textbook can be unchecked and checked again."""
    cc_env.jev.mode = "unconfigured"  # Rule fallback path
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    candidates = candidates_of(await draft_card(cc_env, path_id))
    textbook = next((c for c in candidates if c["group"] == "textbook" and c["recommended"]), None)
    assert textbook is not None, "no recommended textbook to toggle"
    url = CANDIDATE_ROUTE.format(path_id=path_id, candidate_id=textbook["id"])
    assert (await cc_env.api.put(url, json={"checked": False})).status_code == 200
    off = {c["id"]: c for c in candidates_of(await draft_card(cc_env, path_id))}
    assert off[textbook["id"]]["checked"] is False
    assert (await cc_env.api.put(url, json={"checked": True})).status_code == 200
    on = {c["id"]: c for c in candidates_of(await draft_card(cc_env, path_id))}
    assert on[textbook["id"]]["checked"] is True


async def test_unknown_candidate_is_not_found(cc_env, library):
    """A toggle for a candidate the draft does not contain is refused with 404 (after a valid toggle works)."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    upload = await _upload_candidate(cc_env, path_id)
    valid = await cc_env.api.put(
        CANDIDATE_ROUTE.format(path_id=path_id, candidate_id=upload["id"]), json={"checked": True}
    )
    assert valid.status_code == 200, valid.text
    missing = await cc_env.api.put(
        CANDIDATE_ROUTE.format(path_id=path_id, candidate_id="no-such-candidate"), json={"checked": True}
    )
    assert missing.status_code == 404, missing.text
