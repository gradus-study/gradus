// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Contract types and the repository checks.
 *
 * Type gates (compile only, no runtime require): the Course, Binding and Proposal types exported by
 * web/lib/course-api.ts must accept exactly the published fields (Course includes outline_prompted_at). A missing field or an extra field is a compile error.
 *
 * Runtime gates: `npm run contracts:check` exits 0; the generated contract mentions the course routes; and
 * `scripts/i18n_parity.mjs` exits 0. Run from the web/ directory (process.cwd()).
 */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import test from "node:test";

import type { paths as ApiPaths } from "../../../contracts/generated/api";
import type { Binding, Course, Proposal } from "../../../lib/course-api";

const course: Course = {
  course_id: "crs_1",
  discipline: "math",
  discipline_sub: "",
  canonical_name: "线性代数",
  aliases: ["线代"],
  path_id: "path_1",
  path_status: "draft",
  kind: "single_book",
  books: [{ kb_name: "admin:kb:math", document_key: "book_1", unresolved: false }],
  status: "active",
  origin: "user",
  revision: 1,
  created_at: 1_760_000_000,
  updated_at: 1_760_000_000,
  outline_prompted_at: null,
};

const stamped: Course["outline_prompted_at"] = 1_760_000_500.25;

const binding: Binding = {
  binding_id: "bind_1",
  session_id: "sess_1",
  course_id: "crs_1",
  state: "bound",
  source: "jev_auto",
  confirmed: false,
  origin_turn_id: "turn_1",
  created_at: 1_760_000_000,
  resolved_at: null,
  ended_at: null,
};

const proposal: Proposal = {
  schema: "deeptutor.course_proposal.v1",
  proposal_id: "prop_1",
  session_id: "sess_1",
  turn_id: "turn_1",
  binding_id: "bind_1",
  kind: "candidates",
  status: "open",
  current: null,
  candidates: [{ course_id: "crs_1", canonical_name: "线性代数", discipline: "math", p: null }],
  suggested_name: "",
  suggested_discipline: "",
  legacy_path_id: "",
  fallback: true,
};

test("the frozen Course, Binding and Proposal shapes compile (type gate)", () => {
  assert.equal(course.outline_prompted_at, null);
  assert.equal(stamped, 1_760_000_500.25);
  assert.equal(binding.state, "bound");
  assert.equal(proposal.fallback, true);
});

test("npm run contracts:check passes", () => {
  const result = spawnSync(process.execPath, ["scripts/generate-contracts.mjs", "--check"], {
    cwd: process.cwd(),
    encoding: "utf8",
  });
  assert.equal(result.status, 0, `contracts:check failed:\n${result.stdout}\n${result.stderr}`);
});

const courseRoutes: [
  keyof ApiPaths & "/api/courses/sessions/{session_id}",
  keyof ApiPaths & "/api/courses/{course_id}/outline-prompted",
] = [
  "/api/courses/sessions/{session_id}",
  "/api/courses/{course_id}/outline-prompted",
];

test("the generated contract includes the course routes (type gate)", () => {
  assert.deepEqual(courseRoutes, [
    "/api/courses/sessions/{session_id}",
    "/api/courses/{course_id}/outline-prompted",
  ]);
});

test("en and zh locale keys are in parity (i18n:parity)", () => {
  const result = spawnSync(process.execPath, ["scripts/i18n_parity.mjs"], {
    cwd: process.cwd(),
    encoding: "utf8",
  });
  assert.equal(result.status, 0, `i18n parity failed:\n${result.stdout}\n${result.stderr}`);
});
