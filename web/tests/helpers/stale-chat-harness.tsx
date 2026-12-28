// MIT-licensed project file (not derived from DeepTutor sources).
// Controls shared by stale conversation page tests.

import { useChatStateAdapter } from "@/features/chat/ChatStateAdapter";
import { buildVisiblePath } from "@/core/turn/message-branches";
import { ChatStateAdapterProvider } from "@/features/chat/ChatStateAdapter";
import { render } from "@testing-library/react";

export function openStalePage() {
  render(
    <ChatStateAdapterProvider>
      <Harness />
    </ChatStateAdapterProvider>,
  );
}

export function Harness() {
  const {
    state,
    setLLMSelection,
    setKBs,
    setPersonaSelection,
    cancelStreamingTurn,
    regenerateLastMessage,
    switchBranch,
    sendMessage,
    editMessage,
    loadSession,
    queueMessage,
    retryFailedSubmission,
  } = useChatStateAdapter();
  const unsent = state.messages.find((message) => message.failedSubmission);
  return (
    <>
      <button onClick={() => void loadSession("s1")}>Load</button>
      <button onClick={() => void sendMessage("Next")}>Send</button>
      <button onClick={() => queueMessage("Queued", ["Queued"], false)}>Queue</button>
      <button onClick={() => void editMessage(1, "Q1 reworded")}>Edit first</button>
      <button
        onClick={() => {
          const last = state.messages.findLast((message) => message.role === "user")!;
          void editMessage(last.id!, `${last.content} again`);
        }}
      >
        Edit last
      </button>
      <button onClick={() => void editMessage(unsent!.id!, "Q1 reworded again")}>Reword unsent</button>
      <button onClick={() => void retryFailedSubmission(unsent!.id!)}>Resend unsent</button>
      <button onClick={() => regenerateLastMessage()}>Regenerate</button>
      <button onClick={() => switchBranch(2, 3)}>First version</button>
      <button onClick={() => void cancelStreamingTurn()}>Stop</button>
      <button
        onClick={() => {
          setLLMSelection({ profile_id: "p", model_id: "new" });
          setKBs(["new-kb"]);
          setPersonaSelection("new-persona");
        }}
      >
        Pick
      </button>
      <output data-testid="errors">
        {state.messages.flatMap((m) => m.events ?? []).filter((e) => e.type === "error").length}{" "}
        {state.lastTurnFailed ? "failed" : "completed"}
      </output>
      <output data-testid="settings">
        {JSON.stringify([state.llmSelection?.model_id, state.knowledgeBases, state.personaSelection])}
      </output>
      <output data-testid="path">
        {JSON.stringify(
          buildVisiblePath(state.messages, state.selectedBranches).messages.map((m) => m.content),
        )}
      </output>
    </>
  );
}
