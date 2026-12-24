// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * An empty course_binding progress event produces no visible trace row.
 *
 * Checked through the existing selector groupHasTraceSubstance (web/features/chat/trace/selectors.ts), which decides
 * whether a trace group has anything to show. The coder may route the proposal through another path; if the
 * rendering pipeline changes, revise this test rather than weaken it.
 */
import { describe, expect, it } from "vitest";

import { groupHasTraceSubstance } from "@/features/chat/trace/selectors";

const arg = (value: unknown) => value as never;

describe("empty course_binding progress events are not trace substance", () => {
  it("a bare empty tm_course progress event is not substance", () => {
    const events = [{ type: "progress", source: "tm_course", stage: "course_binding", content: "" }];
    expect(groupHasTraceSubstance(arg(events))).toBe(false);
  });

  it("a proposal-carrying progress event with empty content is not trace substance", () => {
    const events = [
      {
        type: "progress",
        source: "tm_course",
        stage: "course_binding",
        content: "",
        metadata: {
          tm_course_proposal: {
            schema: "deeptutor.course_proposal.v1",
            proposal_id: "prop_1",
            kind: "attach_notice",
            status: "open",
          },
        },
      },
    ];
    expect(groupHasTraceSubstance(arg(events))).toBe(false);
  });
});
