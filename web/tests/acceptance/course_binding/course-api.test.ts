// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * REST client web/lib/course-api.ts, with fetch stubbed.
 *
 * Binding names (only the module path is fixed). Each returns the parsed JSON body of a success response:
 *   listCourses({ q?, discipline?, status? })              GET    /api/courses?q=&discipline=&status=
 *   lookupCourse({ name, discipline })                     POST   /api/courses/lookup
 *   createCourse(body)                                     POST   /api/courses
 *   suggestCourseName({ session_id?, proposal_id?, legacy_path_id? })   POST /api/courses/suggest-name
 *   getCourseSession(sessionId)                            GET    /api/courses/sessions/{sid}
 *   putCourseBinding(sessionId, { course_id, mode, proposal_id? })      PUT    /api/courses/sessions/{sid}
 *   declineCourse(sessionId, { proposal_id? })             POST   /api/courses/sessions/{sid}/decline
 *   dismissCourseProposal(sessionId, proposalId)           POST   /api/courses/sessions/{sid}/proposals/{pid}/dismiss
 *   markCourseOutlinePrompted(courseId)                    POST   /api/courses/{course_id}/outline-prompted
 *
 * Errors: a non-2xx response rejects. The rejection exposes `.code` (the snake_case value of detail.code)
 * and `.status`. For 409 course_exists it also exposes `.existing` (the Course). The shared ApiError does not carry
 * detail.code or the existing course, so course-api.ts must map them.
 */
import assert from "node:assert/strict";
import test from "node:test";

// Loaded per test (not statically) so a missing module fails each test, not the whole file.
const API_MODULE = "../../../lib/course-api";
type CourseApiModule = Record<string, (...args: never[]) => Promise<unknown>>;
const client = async (): Promise<CourseApiModule> => (await import(API_MODULE)) as CourseApiModule;

type Seen = { url: string; method: string; body: unknown };

// Compare the pathname only: apiFetch appends ?dt_workspace=... to every request (queries are tolerated).
const pathOf = (url: string): string => new URL(url, "http://localhost").pathname;

function stubFetch(status: number, payload: unknown): { seen: Seen[]; restore: () => void } {
  const seen: Seen[] = [];
  const original = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const raw = init?.body;
    seen.push({
      url,
      method: (init?.method ?? "GET").toUpperCase(),
      body: typeof raw === "string" ? JSON.parse(raw) : raw ?? null,
    });
    return Response.json(payload, { status });
  }) as typeof fetch;
  return {
    seen,
    restore: () => {
      globalThis.fetch = original;
    },
  };
}

async function withStub<T>(status: number, payload: unknown, run: (seen: Seen[]) => Promise<T>): Promise<T> {
  const stub = stubFetch(status, payload);
  try {
    return await run(stub.seen);
  } finally {
    stub.restore();
  }
}

async function rejection(promise: Promise<unknown>): Promise<Record<string, unknown>> {
  try {
    await promise;
  } catch (error) {
    return error as Record<string, unknown>;
  }
  assert.fail("expected the request to reject");
}

test("lookup posts name and discipline and returns the three-way answer", async () => {
  const course = (await client()) as Record<string, (...args: unknown[]) => Promise<unknown>>;
  const body = { exact: null, alias_hit: null, similar: [] };
  await withStub(200, body, async (seen) => {
    const result = await course.lookupCourse({ name: "线性代数", discipline: "math" });
    assert.deepEqual(result, body);
    assert.equal(seen.length, 1);
    assert.equal(seen[0].method, "POST");
    assert.ok(pathOf(seen[0].url).endsWith("/api/courses/lookup"), seen[0].url);
    assert.deepEqual(seen[0].body, { name: "线性代数", discipline: "math" });
  });
});

test("create posts the body and returns course and binding", async () => {
  const course = (await client()) as Record<string, (...args: unknown[]) => Promise<unknown>>;
  const body = {
    course: { course_id: "crs_9", path_id: "path_9" },
    binding: { binding_id: "bind_9", course_id: "crs_9" },
  };
  const request = {
    discipline: "medical",
    discipline_sub: "physiology",
    canonical_name: "生理学",
    session_id: "sess_1",
    proposal_id: "prop_1",
  };
  await withStub(201, body, async (seen) => {
    assert.deepEqual(await course.createCourse(request), body);
    assert.equal(seen[0].method, "POST");
    assert.ok(pathOf(seen[0].url).endsWith("/api/courses"), seen[0].url);
    assert.deepEqual(seen[0].body, request);
  });
});

test("409 course_exists rejects with code and the existing course", async () => {
  const course = (await client()) as Record<string, (...args: unknown[]) => Promise<unknown>>;
  const existing = { course_id: "crs_1", canonical_name: "线性代数", discipline: "math" };
  await withStub(
    409,
    { detail: { code: "course_exists", message: "exists", existing } },
    async () => {
      const error = await rejection(course.createCourse({ discipline: "math", canonical_name: "线性代数" }));
      assert.equal(error.code, "course_exists");
      assert.equal(error.status, 409);
      assert.equal((error.existing as { course_id: string }).course_id, "crs_1");
    },
  );
});

test("503 suggestion_unavailable rejects with that code and status", async () => {
  const course = (await client()) as Record<string, (...args: unknown[]) => Promise<unknown>>;
  await withStub(503, { detail: { code: "suggestion_unavailable", message: "down" } }, async (seen) => {
    const error = await rejection(course.suggestCourseName({ session_id: "sess_1", proposal_id: "prop_1" }));
    assert.equal(error.code, "suggestion_unavailable");
    assert.equal(error.status, 503);
    assert.ok(pathOf(seen[0].url).endsWith("/api/courses/suggest-name"), seen[0].url);
    assert.equal(seen[0].method, "POST");
  });
});

test("409 turn_running rejects with code turn_running on a binding change", async () => {
  const course = (await client()) as Record<string, (...args: unknown[]) => Promise<unknown>>;
  await withStub(409, { detail: { code: "turn_running", message: "busy" } }, async () => {
    const error = await rejection(
      course.putCourseBinding("sess_1", { course_id: "crs_1", mode: "correct", proposal_id: "prop_1" }),
    );
    assert.equal(error.code, "turn_running");
  });
});

test("resolve, correct and switch use PUT on the session with mode and proposal_id", async () => {
  const course = (await client()) as Record<string, (...args: unknown[]) => Promise<unknown>>;
  for (const mode of ["resolve", "correct", "switch"]) {
    const body = { binding: { state: "bound" }, backfilled_rows: 0, mastery_rows_left_on_previous_path: 0 };
    await withStub(200, body, async (seen) => {
      const request = { course_id: "crs_1", mode, proposal_id: "prop_1" };
      assert.deepEqual(await course.putCourseBinding("sess_1", request), body);
      assert.equal(seen[0].method, "PUT");
      assert.ok(pathOf(seen[0].url).endsWith("/api/courses/sessions/sess_1"), seen[0].url);
      assert.deepEqual(seen[0].body, request);
    });
  }
});

test("decline posts the proposal id to the decline route", async () => {
  const course = (await client()) as Record<string, (...args: unknown[]) => Promise<unknown>>;
  await withStub(200, { binding: { state: "declined" } }, async (seen) => {
    await course.declineCourse("sess_1", { proposal_id: "prop_1" });
    assert.equal(seen[0].method, "POST");
    assert.ok(pathOf(seen[0].url).endsWith("/api/courses/sessions/sess_1/decline"), seen[0].url);
    assert.deepEqual(seen[0].body, { proposal_id: "prop_1" });
  });
});

test("dismiss posts to the proposal route", async () => {
  const course = (await client()) as Record<string, (...args: unknown[]) => Promise<unknown>>;
  await withStub(200, { proposal: { proposal_id: "prop_1", status: "dismissed" } }, async (seen) => {
    await course.dismissCourseProposal("sess_1", "prop_1");
    assert.equal(seen[0].method, "POST");
    assert.ok(
      pathOf(seen[0].url).endsWith("/api/courses/sessions/sess_1/proposals/prop_1/dismiss"),
      seen[0].url,
    );
  });
});

test("the session view is read with GET and returns binding, course and proposals", async () => {
  const course = (await client()) as Record<string, (...args: unknown[]) => Promise<unknown>>;
  const body = { binding: null, course: null, proposals: [] };
  await withStub(200, body, async (seen) => {
    assert.deepEqual(await course.getCourseSession("sess_1"), body);
    assert.equal(seen[0].method, "GET");
    assert.ok(pathOf(seen[0].url).endsWith("/api/courses/sessions/sess_1"), seen[0].url);
  });
});

test("an unknown session rejects with status 404", async () => {
  const course = (await client()) as Record<string, (...args: unknown[]) => Promise<unknown>>;
  await withStub(404, { detail: { code: "session_not_found", message: "missing" } }, async () => {
    const error = await rejection(course.getCourseSession("sess_missing"));
    assert.equal(error.status, 404);
  });
});

test("course list sends q, discipline and status as query parameters", async () => {
  const course = (await client()) as Record<string, (...args: unknown[]) => Promise<unknown>>;
  await withStub(200, { courses: [] }, async (seen) => {
    await course.listCourses({ q: "线性", discipline: "math", status: "active" });
    assert.equal(seen[0].method, "GET");
    const url = new URL(seen[0].url, "http://localhost");
    assert.ok(url.pathname.endsWith("/api/courses"), url.pathname);
    assert.equal(url.searchParams.get("q"), "线性");
    assert.equal(url.searchParams.get("discipline"), "math");
    assert.equal(url.searchParams.get("status"), "active");
  });
});

test("marking the outline prompt posts to the v1.1 endpoint and returns the course", async () => {
  const course = (await client()) as Record<string, (...args: unknown[]) => Promise<unknown>>;
  const body = { course: { course_id: "crs_1", outline_prompted_at: 1_760_000_000 } };
  await withStub(200, body, async (seen) => {
    assert.deepEqual(await course.markCourseOutlinePrompted("crs_1"), body);
    assert.equal(seen[0].method, "POST");
    assert.ok(pathOf(seen[0].url).endsWith("/api/courses/crs_1/outline-prompted"), seen[0].url);
  });
});
