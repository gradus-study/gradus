import { describe, expect, it } from "vitest";

import { questionJumpAnchor } from "@/lib/chat-outline";

// Ticks in reading order: Q1, practice on the assistant reply, Q2,
// practice card on the final assistant reply.
const ticks = ["m1", "m2:card", "m3", "m5:card"];

describe("Alt+arrow question stepping", () => {
  it("steps from a practice tick to the questions on either side", () => {
    expect(questionJumpAnchor(ticks, "m2:card", "up")).toBe("m1");
    expect(questionJumpAnchor(ticks, "m2:card", "down")).toBe("m3");
  });

  it("steps from a practice-card tick like any other assistant row", () => {
    expect(questionJumpAnchor(ticks, "m5:card", "up")).toBe("m3");
    expect(questionJumpAnchor(ticks, "m5:card", "down")).toBeNull();
  });

  it("keeps walking question to question", () => {
    expect(questionJumpAnchor(ticks, "m1", "up")).toBe("m1");
    expect(questionJumpAnchor(ticks, "m1", "down")).toBe("m3");
    expect(questionJumpAnchor(ticks, "m3", "up")).toBe("m1");
    expect(questionJumpAnchor(ticks, "m3", "down")).toBeNull();
  });
});
