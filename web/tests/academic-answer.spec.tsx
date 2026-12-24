// MIT-licensed project file (not derived from DeepTutor sources).
import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import { ChatMessageList } from "@/features/chat/messages";
import type { StreamEvent } from "@/features/chat/model/protocol";
import { initI18n } from "@/i18n/init";

initI18n("en");

function event(type: string, source: string, stage: string, metadata = {}): StreamEvent {
  return { type, source, stage, content: "", timestamp: 1, metadata } as StreamEvent;
}

const planning = event("progress", "tm_mastery", "planning", { tm_event: "status", tm_done: false });

function list(content: string, isStreaming: boolean, events: StreamEvent[] = []) {
  return (
    <ChatMessageList
      messages={[
        { id: 1, role: "user", content: "When does term start?", parentMessageId: null },
        {
          id: 2,
          role: "assistant",
          capability: "tm_mastery",
          answeredBy: "academic",
          content,
          events,
          parentMessageId: 1,
        },
      ]}
      isStreaming={isStreaming}
      sessionId="s1"
      onCopyAssistantMessage={async () => undefined}
      onRegenerateMessage={() => undefined}
    />
  );
}

it.each([true, false])("keeps the links of its answer (streaming: %s)", async (streaming) => {
  render(list("See [the calendar](https://example.edu/a).", streaming));
  const link = await screen.findByRole("link", { name: /the calendar/ });
  expect(link).toHaveAttribute("href", "https://example.edu/a");
});

it("shows its own progress instead of the last stage of teaching", () => {
  render(
    list("", true, [
      planning,
      event("progress", "academic", "responding"),
      event("tool_call", "academic", "responding", { call_kind: "agent_loop_round" }),
    ]),
  );
  expect(screen.getByText("Tool Calling…")).toBeInTheDocument();
});
