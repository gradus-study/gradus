// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The course helpers (node:test) that the acceptance tests do not cover, where a
 * learning conversation opens (the chat page), and the trace layout of an empty course_binding
 * progress event.
 */
import assert from "node:assert/strict";
import test from "node:test";

import { extractMessageSegments } from "../components/chat/home/AskUserOptions";
import type { StreamEvent } from "../features/chat/model/protocol";
import type { Proposal } from "../lib/course-api";
import {
  bindingModeFor,
  courseAdoptedPath,
  courseBindingState,
  courseOnPath,
  courseProposalUpdateOf,
  currentProposal,
  proposalsWithOwner,
  sessionCourseMetaOf,
} from "../lib/course-binding";
import { isUnfiledMasterySession, sessionRoute } from "../lib/mastery-session";
import type { SessionSummary } from "../lib/session-api";

function proposal(overrides: Partial<Proposal> = {}): Proposal {
  return {
    schema: "deeptutor.course_proposal.v1",
    proposal_id: "prop_1",
    session_id: "sess_1",
    turn_id: "turn_1",
    binding_id: "bind_1",
    kind: "create",
    status: "open",
    current: null,
    candidates: [],
    suggested_name: "",
    suggested_discipline: "",
    legacy_path_id: "",
    fallback: false,
    ...overrides,
  };
}

function streamEvent(type: StreamEvent["type"], extra: Partial<StreamEvent> = {}): StreamEvent {
  return {
    type,
    source: "chat",
    stage: "responding",
    content: "",
    metadata: {},
    session_id: "sess_1",
    turn_id: "turn_1",
    seq: 1,
    timestamp: 0,
    ...extra,
  };
}

const proposalEvent = (payload: Proposal): StreamEvent =>
  streamEvent("progress", {
    source: "tm_course",
    stage: "course_binding",
    metadata: { tm_course_proposal: payload },
  });

test("each proposal is owned by the message holding its latest copy", () => {
  const rows = proposalsWithOwner([
    { events: [proposalEvent(proposal({ proposal_id: "a" }))] },
    { events: [] },
    {
      events: [
        proposalEvent(proposal({ proposal_id: "b" })),
        proposalEvent(proposal({ proposal_id: "a", suggested_name: "线性代数" })),
      ],
    },
  ]);
  assert.deepEqual(
    rows.map((row) => [row.proposal.proposal_id, row.messageIndex]),
    [
      ["a", 2],
      ["b", 2],
    ],
  );
  assert.equal(rows[0].proposal.suggested_name, "线性代数");
});

test("an unknown kind or a missing id is not a proposal", () => {
  const rows = proposalsWithOwner([
    {
      events: [
        proposalEvent({ ...proposal(), kind: "mystery" as Proposal["kind"] }),
        proposalEvent({ ...proposal(), proposal_id: "" }),
        streamEvent("content", { metadata: { tm_course_proposal: proposal() } }),
      ],
    },
  ]);
  assert.deepEqual(rows, []);
});

test("the server record overrides the stream copy and a late suggestion fills only blanks", () => {
  const base = proposal({ suggested_discipline: "math" });
  assert.equal(currentProposal(base, { status: "dismissed" }).status, "dismissed");
  const updated = currentProposal(base, null, {
    proposal_id: "prop_1",
    suggested_name: "线性代数",
    suggested_discipline: "",
  });
  assert.equal(updated.suggested_name, "线性代数");
  assert.equal(updated.suggested_discipline, "math", "an empty suggestion never blanks a field");
});

test("session meta and proposal updates are read defensively", () => {
  assert.equal(sessionCourseMetaOf(null), null);
  assert.deepEqual(
    sessionCourseMetaOf({ status: "bound", course_id: "crs_1", confirmed: "yes" }),
    {
      schema: "",
      status: "bound",
      course_id: "crs_1",
      canonical_name: "",
      discipline: "",
      binding_id: "",
      confirmed: false,
    },
  );
  assert.equal(courseProposalUpdateOf({ suggested_name: "x" }), null);
  assert.deepEqual(courseProposalUpdateOf({ proposal_id: "p", suggested_name: "x" }), {
    proposal_id: "p",
    suggested_name: "x",
    suggested_discipline: "",
  });
});

test("binding state and the picker mode", () => {
  assert.equal(courseBindingState(null), "none");
  assert.equal(courseBindingState({ state: "weird" }), "none");
  for (const state of ["pending", "declined", "bound"] as const) {
    assert.equal(courseBindingState({ state }), state);
  }
  assert.equal(bindingModeFor("none"), "resolve");
  assert.equal(bindingModeFor("pending"), "resolve");
  assert.equal(bindingModeFor("declined"), "resolve");
  assert.equal(bindingModeFor("bound"), "correct");
});

test("a course binding gives a learning conversation its course's path, in place", () => {
  const bound = { status: "bound", course: { path_id: "path_42" }, sessionId: "sess_9", turnRunning: false };
  assert.equal(courseAdoptedPath(bound), "path_42");
  assert.equal(courseAdoptedPath({ ...bound, turnRunning: true }), null);
  for (const status of ["pending", "declined", "none", null]) {
    assert.equal(courseAdoptedPath({ ...bound, status }), null, String(status));
  }
  assert.equal(courseAdoptedPath({ ...bound, course: { path_id: " " } }), null);
  assert.equal(courseAdoptedPath({ ...bound, sessionId: "" }), null);
});

test("the outline prompt belongs to the path on screen", () => {
  const course = { course_id: "crs_1", path_id: "path_1" };
  assert.equal(courseOnPath(course, "path_1"), course);
  assert.equal(courseOnPath(course, "path_2"), null);
  assert.equal(courseOnPath(null, "path_1"), null);
  assert.equal(courseOnPath({ path_id: "" }, ""), null);
});

test("every learning conversation opens on the chat page", () => {
  const summary = (preferences: SessionSummary["preferences"]): SessionSummary => ({
    id: "sess_1",
    session_id: "sess_1",
    title: "",
    created_at: 1,
    updated_at: 1,
    message_count: 1,
    last_message: "",
    preferences,
  });
  const unfiled = summary({ workspace_mode: "mastery_path", capability: "tm_mastery" });
  assert.equal(isUnfiledMasterySession(unfiled), true);
  assert.match(sessionRoute(unfiled), /^\/chat\/sess_1(\?|$)/);
  const onPath = summary({ workspace_mode: "mastery_path", mastery_path_id: "path_1" });
  assert.equal(isUnfiledMasterySession(onPath), false);
  assert.match(sessionRoute(onPath), /^\/chat\/sess_1(\?|$)/);
  const chat = summary({ workspace_mode: "", capability: "chat" });
  assert.equal(isUnfiledMasterySession(chat), false);
  assert.match(sessionRoute(chat), /^\/chat\/sess_1/);
  assert.equal(isUnfiledMasterySession(summary(undefined)), false);
});

test("an empty course_binding progress event lays out no trace region", () => {
  const events = [
    proposalEvent(proposal()),
    streamEvent("content", { content: "你好" }),
  ];
  for (const streaming of [true, false]) {
    const segments = extractMessageSegments(events, "你好", { streaming });
    assert.equal(
      segments.some((segment) => segment.kind === "trace"),
      false,
      `streaming=${streaming}: ${JSON.stringify(segments.map((s) => s.kind))}`,
    );
  }
});
