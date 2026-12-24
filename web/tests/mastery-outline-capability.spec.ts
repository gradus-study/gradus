// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Outline conversations reach DeepTutor's own mastery agent
 * (`mastery_path`, which owns mastery_build, mastery_sources and the course draft); study and review
 * keep running on tm_mastery.
 */
import { readFileSync } from "node:fs";
import path from "node:path";

import { describe, expect, it } from "vitest";

import type { SessionConfiguration } from "@/features/chat/ChatStateAdapter";
import { learningDraftConfiguration } from "@/features/chat/learning/useLearningMode";
import { MASTERY_WORKSPACE_MODE } from "@/lib/workspace-mode";
import { masteryOpeningMessage } from "@/lib/mastery-mode";

import {
  LEGACY_MASTERY_CAPABILITY_VALUE,
  TM_MASTERY_CAPABILITY_VALUE,
  masteryCapabilityForMode,
} from "@/lib/mastery-capability";

describe("mastery capability by mode", () => {
  it("routes the outline mode to the mastery_path agent", () => {
    expect(masteryCapabilityForMode("outline")).toBe(LEGACY_MASTERY_CAPABILITY_VALUE);
    expect(LEGACY_MASTERY_CAPABILITY_VALUE).toBe("mastery_path");
  });

  it("opens an outline conversation without implying the learner chose materials", () => {
    const opening = masteryOpeningMessage("outline", (key) => key);
    expect(opening).toBe("Plan this course with me, and help me pick suitable materials.");
    expect(opening).not.toMatch(/I chose/);
  });

  it("a learning conversation's tutor loop follows its type, with or without a course", () => {
    const source = readFileSync(
      path.join(process.cwd(), "features/chat/learning/useLearningMode.ts"),
      "utf8",
    );
    expect(source).toMatch(/masteryCapabilityForMode\(sessionMode\)/);
    expect(source).not.toMatch(/MASTERY_CAPABILITY_VALUE/);
  });

  it("a new learning conversation is configured with its type's loop", () => {
    const outline: SessionConfiguration = learningDraftConfiguration({ pathId: "p", kind: "outline" });
    expect(outline.capability).toBe("mastery_path");
    expect(outline.workspaceMode).toBe(MASTERY_WORKSPACE_MODE);
    expect(outline.masteryPathId).toBe("p");
    expect(learningDraftConfiguration({ kind: "study" }).capability).toBe("tm_mastery");
    // Unfiled: no path.
    expect(learningDraftConfiguration().masteryPathId).toBeNull();
    expect(learningDraftConfiguration().capability).toBe("tm_mastery");
  });

  it("keeps study, review and an unknown mode on tm_mastery", () => {
    for (const mode of ["study", "review", "", null, undefined, "something_new"]) {
      expect(masteryCapabilityForMode(mode)).toBe(TM_MASTERY_CAPABILITY_VALUE);
    }
  });
});
