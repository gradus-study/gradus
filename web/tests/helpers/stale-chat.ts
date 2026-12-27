// MIT-licensed project file (not derived from DeepTutor sources).
// Shared stale page settings and stopped-turn setup.

export const PICKED = ["new", ["new-kb"], "new-persona"];

interface Row {
  id: number;
  role: "user" | "assistant";
  content: string;
  parent: number | null;
  submission?: string;
}

interface Fixture {
  sent: Array<Record<string, unknown>>;
  rows: Row[];
}

interface ScreenReader {
  getByTestId(id: string): { textContent: string | null };
}

/** Stop the answer to "Next"; the server has saved it as rows 3 and 4. */
export function createStaleChatHelpers({
  fixture,
  screen,
  emit,
  click,
}: {
  fixture: Fixture;
  screen: ScreenReader;
  emit: (event: Record<string, unknown>) => Promise<void>;
  click: (name: string) => Promise<void>;
}) {
  const settings = () =>
    JSON.parse(screen.getByTestId("settings").textContent ?? "[]") as unknown[];

  async function stop() {
    await emit({
      type: "session",
      session_id: "s1",
      turn_id: "t3",
      metadata: { session_id: "s1" },
    });
    await emit({ type: "content", content: "Half", seq: 1, turn_id: "t3", metadata: {} });
    const command = fixture.sent.findLast((message) => message.type === "start_turn")!;
    await click("Stop");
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
