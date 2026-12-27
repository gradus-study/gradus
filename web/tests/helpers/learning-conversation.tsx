// MIT-licensed project file (not derived from DeepTutor sources).
// A saved learning conversation open in the real chat state, read from a stubbed server.

import { act, render } from "@testing-library/react";
import { useLayoutEffect, type ReactElement } from "react";

import {
  ChatStateAdapterProvider,
  useChatStateAdapter,
} from "@/features/chat/ChatStateAdapter";
import type { SessionDetail } from "@/core/turn/session-message";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

type Chat = ReturnType<typeof useChatStateAdapter>;

export const conversation = { chat: null as Chat | null };

function ChatProbe() {
  const chat = useChatStateAdapter();
  useLayoutEffect(() => {
    conversation.chat = chat;
  });
  return null;
}

/**
 * Render ``ui`` beside the learning conversation ``sessionId``, opened the way
 * the chat page opens it: the real chat state reads it from the server. The
 * caller restores the stubbed fetch (``vi.unstubAllGlobals``).
 */
export async function renderInLearningConversation(ui: ReactElement, sessionId: string) {
  stubFetch((request) => {
    if (request.pathname === `/api/sessions/${sessionId}`) {
      // The shape GET /api/sessions/{id} answers with for an idle conversation.
      return jsonResponse({
        id: sessionId,
        session_id: sessionId,
        title: "",
        created_at: 1_700_000_000,
        updated_at: 1_700_000_000,
        status: "idle",
        active_turn_id: "",
        compressed_summary: "",
        summary_up_to_msg_id: 0,
        preferences: { workspace_mode: "mastery_path" },
        messages: [],
        active_turns: [],
      } satisfies SessionDetail);
    }
    return undefined;
  });
  const view = render(
    <ChatStateAdapterProvider>
      <ChatProbe />
      {ui}
    </ChatStateAdapterProvider>,
  );
  await act(async () => {
    await conversation.chat!.loadSession(sessionId);
  });
  return view;
}
