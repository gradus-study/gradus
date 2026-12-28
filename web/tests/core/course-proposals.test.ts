// MIT-licensed project file (not derived from DeepTutor sources).
// Which course proposals still wait for the student, as the server's record has them.
import assert from "node:assert/strict";
import test from "node:test";

import { openProposals, type CourseProposal } from "../../core/turn/course-proposals";

function proposal(id: string, extra: Partial<CourseProposal> = {}): CourseProposal {
  return {
    schema: "deeptutor.course_proposal.v1", proposal_id: id, session_id: "s1", turn_id: "t1",
    binding_id: "b1", kind: "create", status: "open", current: null, candidates: [],
    suggested_name: "Signals and Systems", suggested_discipline: "Engineering",
    legacy_path_id: "", fallback: false, ...extra,
  };
}
const message = (...proposals: CourseProposal[]) => ({
  events: proposals.map((tm_course_proposal) => ({ type: "progress", metadata: { tm_course_proposal } })),
});

test("until the server's record is known no proposal is shown as open", () => {
  const messages = [message(proposal("p1"))];

  assert.deepEqual(openProposals(messages, null), []);
  assert.deepEqual(openProposals(messages, undefined), []);
});

test("a proposal the server has settled is no longer open, one it has not seen stays as streamed", () => {
  const messages = [message(proposal("p1")), message(proposal("p2"))];

  const open = openProposals(messages, { p1: { status: "dismissed" } });

  assert.deepEqual(open.map(({ proposal: { proposal_id }, messageIndex }) => [proposal_id, messageIndex]), [["p2", 1]]);
});

test("an open proposal carries the server's record and a later name suggestion", () => {
  const open = openProposals(
    [message(proposal("p1"))],
    { p1: { status: "open", kind: "shift" } },
    { p1: { proposal_id: "p1", suggested_name: "Digital Signal Processing", suggested_discipline: "" } },
  );

  assert.equal(open.length, 1);
  assert.equal(open[0].messageIndex, 0);
  assert.equal(open[0].proposal.kind, "shift");
  assert.equal(open[0].proposal.suggested_name, "Digital Signal Processing");
  assert.equal(open[0].proposal.suggested_discipline, "Engineering");
});
