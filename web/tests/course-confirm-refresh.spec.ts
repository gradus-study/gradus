// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Confirming a course draft must refresh the course lists.
 *
 * The sidebar's course map and "My learning" render a course as planning until `path_status`
 * becomes final, and read it again on `COURSE_SESSION_CHANGED_EVENT` — the mechanism rename,
 * archive and restore already use. `confirmCourse` therefore announces the change once the server
 * accepted it, and stays silent when the confirm is refused.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import { COURSE_SESSION_CHANGED_EVENT, confirmCourse } from "@/lib/course-api";

const originalFetch = globalThis.fetch;

function stubFetch(status: number, payload: unknown): string[] {
  const seen: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    seen.push(
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url,
    );
    return Response.json(payload, { status });
  }) as typeof fetch;
  return seen;
}

afterEach(() => {
  globalThis.fetch = originalFetch;
});

describe("confirming a course draft", () => {
  it("posts to /confirm and announces the list refresh", async () => {
    const seen = stubFetch(200, { course: { course_id: "crs_1", path_status: "final" } });
    const events: CustomEvent[] = [];
    const listener = (event: Event) => events.push(event as CustomEvent);
    window.addEventListener(COURSE_SESSION_CHANGED_EVENT, listener);
    try {
      const result = await confirmCourse("crs_1");

      expect(result.course.path_status).toBe("final");
      expect(seen[0]).toContain("/api/courses/crs_1/confirm");
      expect(events).toHaveLength(1);
    } finally {
      window.removeEventListener(COURSE_SESSION_CHANGED_EVENT, listener);
    }
  });

  it("leaves the lists alone when the server refuses the confirm", async () => {
    stubFetch(409, { detail: { code: "mode_not_applicable", message: "no outline" } });
    const listener = vi.fn();
    window.addEventListener(COURSE_SESSION_CHANGED_EVENT, listener);
    try {
      await expect(confirmCourse("crs_1")).rejects.toMatchObject({
        code: "mode_not_applicable",
      });
      expect(listener).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener(COURSE_SESSION_CHANGED_EVENT, listener);
    }
  });
});
