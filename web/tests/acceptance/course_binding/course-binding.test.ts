// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Pure helpers in web/lib/course-binding.ts.
 *
 * Binding names (only the module path is fixed, not these names):
 *   extractCourseProposals(messages)  messages: oldest first, each { events?: StreamEvent-like[] }.
 *       Returns the metadata.tm_course_proposal payload of each proposal_id, using its LAST copy in message order,
 *       dropping proposals whose last copy has status "superseded". Order: first appearance. Empty progress events
 *       and any other event produce nothing.
 *   shouldPromptOutline({ pathStatus, moduleCount, outlinePromptedAt, hasTeachingTurns })  boolean.
 *   courseAdoptedPath({ status, course, sessionId, turnRunning })  string | null. Non-null only for
 *       status "bound" with course.path_id set and turnRunning false; it is the course's path_id, which the
 *       conversation takes in place on the chat page. Nothing navigates: learning conversations
 *       have no route of their own.
 *
 * Inputs are cast to never so these gates do not depend on the coder's exact TypeScript types.
 */
import assert from "node:assert/strict";
import test from "node:test";

// Loaded per test (not statically) so a missing module fails each test, not the whole file.
const BINDING_MODULE = "../../../lib/course-binding";
type BindingModule = {
  extractCourseProposals: (messages: never) => unknown[];
  shouldPromptOutline: (input: never) => boolean;
  courseAdoptedPath: (input: never) => string | null;
};
const binding = async (): Promise<BindingModule> => (await import(BINDING_MODULE)) as BindingModule;

const arg = (value: unknown) => value as never;

type Payload = Record<string, unknown>;

function proposal(overrides: Payload): Payload {
  return {
    schema: "deeptutor.course_proposal.v1",
    proposal_id: "prop_default",
    session_id: "sess_1",
    turn_id: "turn_1",
    binding_id: "bind_1",
    kind: "attach_notice",
    status: "open",
    current: { course_id: "crs_1", canonical_name: "线性代数", discipline: "math" },
    candidates: [],
    suggested_name: "",
    suggested_discipline: "",
    legacy_path_id: "",
    fallback: false,
    ...overrides,
  };
}

function progress(payload: Payload): Record<string, unknown> {
  return {
    type: "progress",
    source: "tm_course",
    stage: "course_binding",
    content: "",
    metadata: { tm_course_proposal: payload },
  };
}

function ids(rows: ReadonlyArray<unknown>): string[] {
  return rows.map((row) => String((row as Payload).proposal_id));
}

test("all five proposal kinds are extracted with their fields intact", async () => {
  const { extractCourseProposals, shouldPromptOutline, courseAdoptedPath } = await binding();
  const messages = [
    {
      events: [
        progress(proposal({ proposal_id: "p_attach", kind: "attach_notice" })),
        progress(
          proposal({
            proposal_id: "p_candidates",
            kind: "candidates",
            current: null,
            candidates: [
              { course_id: "crs_a", canonical_name: "线性代数", discipline: "math", p: 0.62 },
              { course_id: "crs_b", canonical_name: "矩阵论", discipline: "math", p: null },
              { course_id: "crs_c", canonical_name: "数值分析", discipline: "math", p: 0.41 },
            ],
            fallback: true,
          }),
        ),
        progress(
          proposal({
            proposal_id: "p_create",
            kind: "create",
            current: null,
            suggested_name: "",
            suggested_discipline: "",
          }),
        ),
        progress(
          proposal({
            proposal_id: "p_shift",
            kind: "shift",
            current: { course_id: "crs_old", canonical_name: "概率论", discipline: "math" },
            candidates: [{ course_id: "crs_new", canonical_name: "线性代数", discipline: "math", p: 0.9 }],
          }),
        ),
        progress(
          proposal({
            proposal_id: "p_upgrade",
            kind: "upgrade",
            current: null,
            suggested_name: "线性代数",
            suggested_discipline: "",
            legacy_path_id: "path_legacy",
          }),
        ),
      ],
    },
  ];
  const rows = extractCourseProposals(arg(messages)) as Payload[];
  assert.deepEqual(ids(rows), ["p_attach", "p_candidates", "p_create", "p_shift", "p_upgrade"]);
  assert.deepEqual(
    rows.map((row) => row.kind),
    ["attach_notice", "candidates", "create", "shift", "upgrade"],
  );
  const candidates = rows[1];
  assert.equal(candidates.fallback, true);
  assert.equal((candidates.candidates as Payload[])[1].p, null);
  assert.equal(rows[2].suggested_discipline, "");
  assert.equal(rows[4].legacy_path_id, "path_legacy");
  assert.equal(rows[4].suggested_discipline, "");
});

test("a proposal is de-duplicated by proposal_id and the latest copy wins", async () => {
  const { extractCourseProposals, shouldPromptOutline, courseAdoptedPath } = await binding();
  const messages = [
    { events: [progress(proposal({ proposal_id: "p1", kind: "create", suggested_name: "" }))] },
    { events: [progress(proposal({ proposal_id: "p1", kind: "create", suggested_name: "线性代数" }))] },
  ];
  const rows = extractCourseProposals(arg(messages)) as Payload[];
  assert.deepEqual(ids(rows), ["p1"]);
  assert.equal(rows[0].suggested_name, "线性代数");
});

test("within one message the last copy of a proposal wins", async () => {
  const { extractCourseProposals, shouldPromptOutline, courseAdoptedPath } = await binding();
  const messages = [
    {
      events: [
        progress(proposal({ proposal_id: "p2", suggested_name: "旧" })),
        progress(proposal({ proposal_id: "p2", suggested_name: "新" })),
      ],
    },
  ];
  const rows = extractCourseProposals(arg(messages)) as Payload[];
  assert.deepEqual(ids(rows), ["p2"]);
  assert.equal(rows[0].suggested_name, "新");
});

test("a superseded copy is not rendered; a proposal superseded last is dropped", async () => {
  const { extractCourseProposals, shouldPromptOutline, courseAdoptedPath } = await binding();
  const messages = [
    {
      events: [
        progress(proposal({ proposal_id: "p3", status: "superseded" })),
        progress(proposal({ proposal_id: "p4", status: "open" })),
      ],
    },
    {
      events: [
        progress(proposal({ proposal_id: "p3", status: "open" })),
        progress(proposal({ proposal_id: "p4", status: "superseded" })),
        progress(proposal({ proposal_id: "p5", status: "superseded" })),
      ],
    },
  ];
  const rows = extractCourseProposals(arg(messages)) as Payload[];
  assert.deepEqual(ids(rows), ["p3"]);
  assert.equal(rows[0].status, "open");
});

test("empty progress events and non-proposal events produce no proposal row", async () => {
  const { extractCourseProposals, shouldPromptOutline, courseAdoptedPath } = await binding();
  const messages = [
    {
      events: [
        { type: "progress", source: "tm_course", stage: "course_binding", content: "" },
        { type: "progress", source: "tm_course", stage: "course_binding", content: "", metadata: {} },
        { type: "progress", source: "chat", stage: "responding", content: "thinking" },
        { type: "content", source: "chat", stage: "responding", content: "你好" },
        { type: "session_meta", metadata: { tm_course: { status: "bound", course_id: "crs_1" } } },
      ],
    },
    { events: undefined },
    {},
  ];
  assert.deepEqual(extractCourseProposals(arg(messages)), []);
  assert.deepEqual(extractCourseProposals(arg([])), []);
});

test("the outline prompt shows only when all four conditions hold", async () => {
  const { extractCourseProposals, shouldPromptOutline, courseAdoptedPath } = await binding();
  const base = {
    pathStatus: "draft",
    moduleCount: 0,
    outlinePromptedAt: null,
    hasTeachingTurns: true,
  };
  assert.equal(shouldPromptOutline(arg(base)), true);
  assert.equal(shouldPromptOutline(arg({ ...base, pathStatus: "designing" })), false);
  assert.equal(shouldPromptOutline(arg({ ...base, pathStatus: "co-designed" })), false);
  assert.equal(shouldPromptOutline(arg({ ...base, pathStatus: "final" })), false);
  assert.equal(shouldPromptOutline(arg({ ...base, moduleCount: 2 })), false);
  assert.equal(shouldPromptOutline(arg({ ...base, outlinePromptedAt: 1_760_000_000 })), false);
  assert.equal(shouldPromptOutline(arg({ ...base, hasTeachingTurns: false })), false);
});

test("the conversation takes the course path once the turn is idle", async () => {
  const { extractCourseProposals, shouldPromptOutline, courseAdoptedPath } = await binding();
  const pathId = courseAdoptedPath(
    arg({
      status: "bound",
      course: { path_id: "path_42" },
      sessionId: "sess_9",
      turnRunning: false,
    }),
  );
  assert.equal(pathId, "path_42");
});

test("no path taken while the turn runs, when unbound, or without a path", async () => {
  const { extractCourseProposals, shouldPromptOutline, courseAdoptedPath } = await binding();
  const bound = { status: "bound", course: { path_id: "path_42" }, sessionId: "sess_9" };
  assert.equal(courseAdoptedPath(arg({ ...bound, turnRunning: true })), null);
  for (const status of ["pending", "declined", "none"]) {
    assert.equal(courseAdoptedPath(arg({ ...bound, status, turnRunning: false })), null, status);
  }
  assert.equal(courseAdoptedPath(arg({ status: "bound", course: null, sessionId: "sess_9", turnRunning: false })), null);
  assert.equal(
    courseAdoptedPath(arg({ status: "bound", course: { path_id: "" }, sessionId: "sess_9", turnRunning: false })),
    null,
  );
});
