// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Outline conversations reach DeepTutor's own mastery agent
 * (`mastery_path`, which owns mastery_build, mastery_sources and the course draft); study and review
 * keep running on tm_mastery.
 */
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  ChatStateAdapterProvider,
  useChatStateAdapter,
  type SessionConfiguration,
} from "@/features/chat/ChatStateAdapter";
import { stubFetch } from "@/tests/helpers/boundary";
import {
  learningDraftConfiguration,
  useLearningMode,
} from "@/features/chat/learning/useLearningMode";
import { initI18n } from "@/i18n/init";
import { MASTERY_WORKSPACE_MODE } from "@/core/turn/workspace-mode";
import { masteryOpeningMessage } from "@/lib/mastery-mode";

import {
  LEGACY_MASTERY_CAPABILITY_VALUE,
  TM_MASTERY_CAPABILITY_VALUE,
  masteryCapabilityForMode,
} from "@/core/turn/mastery-capability";

initI18n("en");

vi.mock("@/lib/learning-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/learning-api")>()),
  fetchMasteryTopic: vi.fn(() => new Promise(() => {})),
  fetchProgressEvents: vi.fn(() => new Promise(() => {})),
  setMasterySessionMode: vi.fn(),
}));

/** The path's live activity feed never connects; the capability must not wait for it. */
class SilentSocket extends EventTarget {
  readyState = 0;
  send() {}
  close() {}
}

describe("mastery capability by mode", () => {
  beforeEach(() => {
    vi.stubGlobal("WebSocket", SilentSocket);
    stubFetch(() => undefined);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("routes the outline mode to the mastery_path agent", () => {
    expect(masteryCapabilityForMode("outline")).toBe(LEGACY_MASTERY_CAPABILITY_VALUE);
    expect(LEGACY_MASTERY_CAPABILITY_VALUE).toBe("mastery_path");
  });

  it("opens an outline conversation without implying the learner chose materials", () => {
    const opening = masteryOpeningMessage("outline", (key) => key);
    expect(opening).toBe("Plan this course with me, and help me pick suitable materials.");
    expect(opening).not.toMatch(/I chose/);
  });

  it.each([
    { pathId: "path-1", mode: "outline", initial: "tm_mastery", expected: "mastery_path" },
    { pathId: null, mode: "outline", initial: "tm_mastery", expected: "mastery_path" },
    { pathId: "path-1", mode: "study", initial: "mastery_path", expected: "tm_mastery" },
    { pathId: null, mode: "review", initial: "mastery_path", expected: "tm_mastery" },
  ])(
    "syncs the active tutor loop for $mode (pathId=$pathId)",
    async ({ pathId, mode, initial, expected }) => {
      const { result, unmount } = renderHook(
        () => ({
          chat: useChatStateAdapter(),
          learning: useLearningMode({
            routeSessionId: null,
            sessionLoading: false,
            submit: () => true,
          }),
        }),
        { wrapper: ChatStateAdapterProvider },
      );
      // A new learning conversation whose stored loop is the other one.
      await act(async () => {
        result.current.chat.newSession({
          workspaceMode: MASTERY_WORKSPACE_MODE,
          capability: initial,
          masteryPathId: pathId,
          masterySessionMode: mode,
          knowledgeBases: [],
        });
      });
      await act(async () => {});

      expect(result.current.chat.state.activeCapability).toBe(expected);
      unmount();
    },
  );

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
