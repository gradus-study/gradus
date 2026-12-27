// MIT-licensed project file (not derived from DeepTutor sources).
// Shared stale page settings, session fixtures, and stopped-turn setup.

import { act, fireEvent, screen } from "@testing-library/react";

import { openStalePage } from "@/tests/helpers/stale-chat-harness";
import type { Row, StaleChatFixture } from "@/tests/helpers/stale-chat-mocks";

export const PICKED = ["new", ["new-kb"], "new-persona"];
export const FIRST: Row[] = [
  { id: 1, role: "user", content: "Q1", parent: null },
  { id: 2, role: "assistant", content: "A1", parent: 1 },
];
export const SENT_ELSEWHERE: Row[] = [
  { id: 3, role: "user", content: "Q2", parent: 2 },
  { id: 4, role: "assistant", content: "A2", parent: 3 },
];
export const CHANGED = "This conversation was changed on another page.";

interface ScreenReader {
  getByTestId(id: string): { textContent: string | null };
}

export const path = () => JSON.parse(screen.getByTestId("path").textContent ?? "[]") as string[];
export const click = (name: string) => act(async () => void fireEvent.click(screen.getByText(name)));
export const emit = (fixture: StaleChatFixture, event: Record<string, unknown>) =>
  act(async () => fixture.emit(event));

export function createStaleChatHelpers({
  fixture,
  screen: screenReader,
  click: clickButton,
  emit: sendEvent,
}: {
  fixture: StaleChatFixture;
  screen: ScreenReader;
  click: (name: string) => Promise<void>;
  emit: (event: Record<string, unknown>) => Promise<void>;
}) {
  const settings = () =>
    JSON.parse(screenReader.getByTestId("settings").textContent ?? "[]") as unknown[];

  /** Stop the answer to "Next"; the server has saved it as rows 3 and 4. */
  async function stop() {
    await sendEvent({
      type: "session",
      session_id: "s1",
      turn_id: "t3",
      metadata: { session_id: "s1" },
    });
    await sendEvent({ type: "content", content: "Half", seq: 1, turn_id: "t3", metadata: {} });
    const command = fixture.sent.findLast((message) => message.type === "start_turn")!;
    await clickButton("Stop");
    fixture.rows.push(
      {
        id: 3,
        role: "user",
        content: "Next",
        parent: 2,
        submission: String(command.client_submission_id),
      },
      { id: 4, role: "assistant", content: "Half", parent: 3 },
    );
  }

  return { settings, stop };
}

export async function open(fixture: StaleChatFixture) {
  await openStalePage();
  await click("Load");
  fixture.reads = 0;
}

/** The server finishes the turn this page sent last, saved under `parent`. */
export async function finish(
  fixture: StaleChatFixture,
  sendEvent: (event: Record<string, unknown>) => Promise<void>,
  turn: string,
  user: number,
  parent: number | null,
  content: string,
) {
  const command = fixture.sent.findLast((message) => message.type === "start_turn")!;
  fixture.rows.push(
    {
      id: user,
      role: "user",
      content: String(command.content),
      parent,
      submission: String(command.client_submission_id),
    },
    { id: user + 1, role: "assistant", content, parent: user },
  );
  await sendEvent({ type: "session", session_id: "s1", turn_id: turn, metadata: { session_id: "s1" } });
  await sendEvent({ type: "content", content, seq: 1, turn_id: turn, metadata: {} });
  await sendEvent({
    type: "done",
    seq: 2,
    turn_id: turn,
    metadata: {
      status: "completed",
      user_message_id: user,
      assistant_message_id: user + 1,
      parent_message_id: parent,
    },
  });
}

export async function refuse(
  sendEvent: (event: Record<string, unknown>) => Promise<void>,
  reason: string,
  content: string,
) {
  await sendEvent({
    type: "error",
    content,
    metadata: { turn_terminal: true, status: "failed", reason },
  });
}

export function resetStaleChat(fixture: StaleChatFixture, first: Row[]) {
  fixture.connected = true;
  fixture.sent = [];
  fixture.rows = [...first];
  fixture.branches = {};
  fixture.savedBranches = [];
  fixture.replacements = [];
  fixture.replaced = [];
  fixture.refuseReplacement = "";
}
