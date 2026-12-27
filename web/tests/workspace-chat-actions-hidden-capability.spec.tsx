// Modified by the Gradus project, 2026.
import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { CHAT_CAPABILITIES } from "@/features/capabilities/presentation";
import {
  ChatStateAdapterProvider,
  useChatStateAdapter,
} from "@/features/chat/ChatStateAdapter";
import { useWorkspaceChatActions } from "@/hooks/useWorkspaceChatActions";
import { invalidateClientCache } from "@/lib/client-cache";
import { invalidateEnabledOptionalToolsCache } from "@/lib/tools-settings";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

/** Whether the server has answered with its list of actions yet. */
let catalogAnswered = true;

beforeEach(() => {
  catalogAnswered = true;
  invalidateClientCache("");
  invalidateEnabledOptionalToolsCache();
  stubFetch((request) => {
    if (request.pathname === "/api/capabilities/registered") {
      if (!catalogAnswered) return new Promise<Response>(() => {});
      return jsonResponse({
        capabilities: CHAT_CAPABILITIES.map((capability) => ({
          id: capability.value || "chat",
          available: true,
        })),
      });
    }
    if (request.pathname === "/api/tools") {
      return jsonResponse({ enabled_optional_tools: [], tools: [] });
    }
    return undefined;
  });
});

/** A workspace using the real chat state, whose stored action is ``stored`` when it opens. */
async function openWorkspace(
  stored: string,
  options: Parameters<typeof useWorkspaceChatActions>[0] = {},
) {
  const view = renderHook(
    () => ({ chat: useChatStateAdapter(), actions: useWorkspaceChatActions(options) }),
    { wrapper: ChatStateAdapterProvider },
  );
  await act(async () => {
    view.result.current.chat.setCapability(stored);
  });
  await act(async () => {});
  return view.result;
}

describe("useWorkspaceChatActions with a stored action the workspace hides", () => {
  it("sends Chat when Course Study is carried into Reading", async () => {
    const result = await openWorkspace("course_study");

    expect(result.current.actions.activeCapabilityValue).toBe("");
    expect(result.current.chat.state.activeCapability).toBeFalsy();
  });

  it("keeps an action the workspace offers", async () => {
    const result = await openWorkspace("deep_research");

    expect(result.current.actions.activeCapabilityValue).toBe("deep_research");
    expect(result.current.chat.state.activeCapability).toBe("deep_research");
  });

  it("waits for the catalog before resetting an unknown action", async () => {
    catalogAnswered = false;
    const result = await openWorkspace("plugin_only_action");

    expect(result.current.chat.state.activeCapability).toBe("plugin_only_action");
  });

  it("still asserts a pinned action", async () => {
    const result = await openWorkspace("course_study", { pinnedCapability: "mastery_path" });

    expect(result.current.chat.state.activeCapability).toBe("mastery_path");
  });
});
