// MIT-licensed project file (not derived from DeepTutor sources).
// A conversation open in two pages: what this page sends, and what it shows
// once the server has put its message after turns it never saw.
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import { ChatStateAdapterProvider, useChatStateAdapter } from "@/features/chat/ChatStateAdapter";
import { initI18n } from "@/i18n/init";
import { readFailedSubmissions } from "@/lib/failed-submissions";
import { buildVisiblePath } from "@/lib/message-branches";
import * as notifications from "@/lib/notifications";
import { onPageRefused } from "@/lib/page-build";
import { updateRecoveryPrincipal } from "@/lib/recovery-principal";

initI18n("en");

type Row = {
  id: number;
  role: "user" | "assistant";
  content: string;
  parent: number | null;
  submission?: string;
};

const fixture = vi.hoisted(() => ({
  connected: true,
  sent: [] as Array<Record<string, unknown>>,
  emit: (_event: Record<string, unknown>) => {},
  rows: [] as Row[],
  branches: {} as Record<string, number>,
  reads: 0,
  savedBranches: [] as Array<Record<string, number>>,
  replacements: [] as Array<Record<string, unknown>>,
  replaced: [] as string[],
  refuseReplacement: "",
}));

vi.mock("@/features/chat/transport/UnifiedTurnClient", () => ({
  UnifiedTurnClient: class {
    closed = false;
    constructor(emit: (event: Record<string, unknown>) => void) {
      fixture.emit = (event) => {
        if (!this.closed) emit(event);
      };
    }
    get connected() {
      return fixture.connected;
    }
    connect() {}
    disconnect() {
      this.closed = true;
    }
    setResumeState() {}
    async sendAwaitingAck(message: Record<string, unknown>) {
      fixture.sent.push(message);
      return true;
    }
    send(message: Record<string, unknown>) {
      fixture.sent.push(message);
    }
  },
}));

vi.mock("@/lib/session-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/session-api")>();
  return {
  ...actual,
  supportsSubmissionReplacement: async () => true,
  replaceSubmission: async (original: string, request: Record<string, unknown>) => {
    fixture.replacements.push(request);
    fixture.replaced.push(original);
    if (fixture.refuseReplacement) {
      const detail = { code: "conversation_changed", message: fixture.refuseReplacement };
      vi.stubGlobal("fetch", async () => new Response(JSON.stringify({ detail }), { status: 409 }));
      try {
        return await actual.replaceSubmission(original, request as never);
      } finally {
        vi.unstubAllGlobals();
      }
    }
    return { status: "started", session_id: "s1", submission_id: "x", turn: { id: "t9", status: "running" } };
  },
  updateBranchSelection: async (_session: string, branches: Record<string, number>) => {
    fixture.savedBranches.push(branches);
  },
  getSession: async () => {
    fixture.reads += 1;
    return {
      id: "s1",
      session_id: "s1",
      title: "Chat",
      created_at: 1,
      updated_at: Date.now() / 1000,
      status: "completed",
      preferences: {
        selected_branches: { ...fixture.branches },
        llm_selection: { profile_id: "p", model_id: "old" },
        knowledge_bases: ["old-kb"],
        persona: "old-persona",
      },
      messages: fixture.rows.map((row) => ({
        id: row.id,
        session_id: "s1",
        role: row.role,
        content: row.content,
        events: [],
        attachments: [],
        created_at: row.id,
        parent_message_id: row.parent,
        metadata: {
          ...(row.submission ? { client_submission_id: row.submission } : {}),
          ...(row.role === "user"
            ? { request_snapshot: { content: row.content, capability: "chat", language: "en" } }
            : {}),
        },
      })),
    };
  },
  };
});

const FIRST: Row[] = [
  { id: 1, role: "user", content: "Q1", parent: null },
  { id: 2, role: "assistant", content: "A1", parent: 1 },
];
const SENT_ELSEWHERE: Row[] = [
  { id: 3, role: "user", content: "Q2", parent: 2 },
  { id: 4, role: "assistant", content: "A2", parent: 3 },
];

function Harness() {
  const { state, setLLMSelection, setKBs, setPersonaSelection, cancelStreamingTurn, regenerateLastMessage, switchBranch, sendMessage, editMessage, loadSession, queueMessage, retryFailedSubmission } =
    useChatStateAdapter();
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

const path = () => JSON.parse(screen.getByTestId("path").textContent ?? "[]") as string[];
const click = (name: string) => act(async () => void fireEvent.click(screen.getByText(name)));
const emit = (event: Record<string, unknown>) => act(async () => fixture.emit(event));

async function open() {
  render(
    <ChatStateAdapterProvider>
      <Harness />
    </ChatStateAdapterProvider>,
  );
  await click("Load");
  fixture.reads = 0;
}

/** The server finishes the turn this page sent last, saved under `parent`. */
async function finish(turn: string, user: number, parent: number | null, content: string) {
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
  await emit({ type: "session", session_id: "s1", turn_id: turn, metadata: { session_id: "s1" } });
  await emit({ type: "content", content, seq: 1, turn_id: turn, metadata: {} });
  await emit({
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

const CHANGED = "This conversation was changed on another page.";

async function refuse(reason: string, content: string) {
  await emit({
    type: "error",
    content,
    metadata: { turn_terminal: true, status: "failed", reason },
  });
}

beforeEach(() => {
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  localStorage.clear();
  sessionStorage.clear();
  vi.restoreAllMocks();
  fixture.connected = true;
  fixture.sent = [];
  fixture.rows = [...FIRST];
  fixture.branches = {};
  fixture.savedBranches = [];
  fixture.replacements = [];
  fixture.replaced = [];
  fixture.refuseReplacement = "";
});

it("shows the turns sent from another page once its own answer is done", async () => {
  await open();
  fixture.rows.push(...SENT_ELSEWHERE);
  await click("Send");

  expect(fixture.sent.at(-1)).toMatchObject({ type: "start_turn", parent_message_id: 2 });
  expect(fixture.sent.at(-1)).not.toHaveProperty("edited_message_id");

  await finish("t5", 5, 4, "A3");
  await waitFor(() => expect(path()).toEqual(["Q1", "A1", "Q2", "A2", "Next", "A3"]));
  expect(fixture.savedBranches).toEqual([]);
});

it("does not read the conversation again when it missed nothing", async () => {
  await open();
  await click("Send");
  await finish("t3", 3, 2, "A2");

  expect(path()).toEqual(["Q1", "A1", "Next", "A2"]);
  expect(fixture.reads).toBe(0);
});

it("follows its message into the version the server put it in", async () => {
  await open();
  // Elsewhere Q1 was answered, continued twice and then reworded.
  fixture.rows.push(
    ...SENT_ELSEWHERE,
    { id: 5, role: "user", content: "Q2 reworded", parent: 2 },
    { id: 6, role: "assistant", content: "A2 new", parent: 5 },
  );
  fixture.branches = { "2": 3 };
  await click("Send");
  await finish("t7", 7, 6, "A3");

  await waitFor(() => expect(path()).toEqual(["Q1", "A1", "Q2 reworded", "A2 new", "Next", "A3"]));
  expect(fixture.savedBranches).toEqual([{ "2": 5 }]);
});

it("shows the missed turns after a queued message has gone out too", async () => {
  await open();
  fixture.rows.push(...SENT_ELSEWHERE);
  await click("Send");
  await click("Queue");
  await finish("t5", 5, 4, "A3");

  await waitFor(() => expect(fixture.sent.at(-1)).toMatchObject({ content: "Queued" }));
  expect(fixture.sent.at(-1)).toMatchObject({ parent_message_id: 6 });
  expect(fixture.sent.at(-1)).not.toHaveProperty("edited_message_id");
  await finish("t7", 7, 6, "A4");

  await waitFor(() =>
    expect(path()).toEqual(["Q1", "A1", "Q2", "A2", "Next", "A3", "Queued", "A4"]),
  );
});

it("names the saved message above an unsent one, so the server can place the send", async () => {
  await open();
  await click("Send");
  await refuse("start_turn_rejected", "Session already has an active turn");
  await click("Send");

  expect(fixture.sent.at(-1)).toMatchObject({ content: "Next", parent_message_id: 2 });
});

it("names the message an edit replaces, also when the edit is resent or reworded", async () => {
  await open();
  await click("Edit first");
  expect(fixture.sent.at(-1)).toMatchObject({
    parent_message_id: null,
    edited_message_id: 1,
    newest_seen_message_id: 2,
  });

  await refuse("start_turn_rejected", "Session already has an active turn");
  await click("Resend unsent");
  expect(fixture.sent.at(-1)).toMatchObject({ content: "Q1 reworded", edited_message_id: 1 });

  await refuse("start_turn_rejected", "Session already has an active turn");
  await click("Reword unsent");
  expect(fixture.replacements.at(-1)).toMatchObject({
    content: "Q1 reworded again",
    edited_message_id: 1,
  });
});

it("asks for a refresh when the server speaks another version, and keeps the text", async () => {
  const notify = vi.spyOn(notifications, "notify");
  await open();
  await click("Send");
  await refuse("unsupported_protocol_version", "whatever the server said");

  expect(notify).toHaveBeenCalledWith(
    "This page has been updated. Please refresh.",
    expect.anything(),
  );
  expect(readFailedSubmissions("s1").map((record) => record.content)).toEqual(["Next"]);
});

it("leaves a refused version to the page that handles it", async () => {
  const notify = vi.spyOn(notifications, "notify").mockClear();
  const refused = vi.fn();
  const release = onPageRefused(refused);
  await open();
  await click("Send");
  await refuse("unsupported_protocol_version", "whatever the server said");
  release();

  expect(refused).toHaveBeenCalledTimes(1);
  expect(notify).not.toHaveBeenCalled();
  expect(readFailedSubmissions("s1").map((record) => record.content)).toEqual(["Next"]);
});

const settings = () => JSON.parse(screen.getByTestId("settings").textContent ?? "[]") as unknown[];
const PICKED = ["new", ["new-kb"], "new-persona"];

it("keeps the settings picked while the answer was coming when it shows missed turns", async () => {
  await open();
  fixture.rows.push(...SENT_ELSEWHERE);
  await click("Send");
  await click("Pick");
  await finish("t5", 5, 4, "A3");

  await waitFor(() => expect(path()).toEqual(["Q1", "A1", "Q2", "A2", "Next", "A3"]));
  expect(settings()).toEqual(PICKED);
});

/** Stop the answer to "Next"; the server has saved it as rows 3 and 4. */
async function stop() {
  await emit({ type: "session", session_id: "s1", turn_id: "t3", metadata: { session_id: "s1" } });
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

it("learns what a stopped turn saved, and does not take it for a missed turn", async () => {
  await open();
  await click("Send");
  const stopped = fixture.emit;
  await stop();
  await act(async () =>
    stopped({
      type: "done",
      seq: 3,
      turn_id: "t3",
      metadata: {
        status: "cancelled",
        user_message_id: 3,
        assistant_message_id: 4,
        parent_message_id: 2,
      },
    }),
  );
  await click("Send");
  expect(fixture.sent.at(-1)).toMatchObject({ type: "start_turn", parent_message_id: 4 });
  await click("Pick");
  await finish("t5", 5, 4, "A3");

  expect(path()).toEqual(["Q1", "A1", "Next", "Half", "Next", "A3"]);
  expect(fixture.reads).toBe(0);
  expect(settings()).toEqual(PICKED);
});

it("keeps the settings when the end of a stopped turn never reaches it", async () => {
  await open();
  await click("Send");
  await stop();
  await click("Send");
  expect(fixture.sent.at(-1)).toMatchObject({ type: "start_turn", parent_message_id: 2 });
  await click("Pick");
  await finish("t5", 5, 4, "A3");

  await waitFor(() => expect(fixture.reads).toBe(1));
  expect(path()).toEqual(["Q1", "A1", "Next", "Half", "Next", "A3"]);
  expect(settings()).toEqual(PICKED);
});

it("does not take a turn that saved nothing for a missed one", async () => {
  await open();
  await click("Send");
  await emit({ type: "session", session_id: "s1", turn_id: "t3", metadata: { session_id: "s1" } });
  await emit({ type: "done", seq: 1, turn_id: "t3", metadata: { status: "failed" } });

  expect(fixture.reads).toBe(0);
});

it("names the answer it regenerates, and shows the newer turns when refused", async () => {
  const notify = vi.spyOn(notifications, "notify");
  await open();
  await click("Pick");
  fixture.rows.push(...SENT_ELSEWHERE);
  await click("Regenerate");
  expect(fixture.sent.at(-1)).toMatchObject({ type: "regenerate", message_id: 2, newest_seen_message_id: 2 });

  await refuse("conversation_changed", "This conversation was changed on another page.");
  await waitFor(() => expect(path()).toEqual(["Q1", "A1", "Q2", "A2"]));
  expect(notify).toHaveBeenCalledWith(
    "This conversation was changed on another page.",
    expect.anything(),
  );
  expect(settings()).toEqual(PICKED);
});

it("says why it could not regenerate while an answer is being written", async () => {
  const notify = vi.spyOn(notifications, "notify");
  await open();
  await click("Regenerate");
  await refuse("regenerate_busy", "This conversation is still generating an answer.");

  expect(path()).toEqual(["Q1", "A1"]);
  expect(notify).toHaveBeenCalledWith(
    "This conversation is still generating an answer.",
    expect.anything(),
  );
});

it("regenerates the version on screen, not the one written last", async () => {
  fixture.rows.push(
    ...SENT_ELSEWHERE,
    { id: 5, role: "user", content: "Q2 reworded", parent: 2 },
    { id: 6, role: "assistant", content: "A2 new", parent: 5 },
  );
  await open();
  await click("First version");
  expect(path()).toEqual(["Q1", "A1", "Q2", "A2"]);
  await click("Regenerate");

  expect(fixture.sent.at(-1)).toMatchObject({ type: "regenerate", message_id: 4 });
  expect(path()).toEqual(["Q1", "A1", "Q2", ""]);
  await refuse("regenerate_busy", "busy");
  expect(path()).toEqual(["Q1", "A1", "Q2", "A2"]);
});

it("looks up what was saved before regenerating a turn it stopped", async () => {
  await open();
  await click("Send");
  await stop();
  await click("Regenerate");

  await waitFor(() =>
    expect(fixture.sent.at(-1)).toMatchObject({
      type: "regenerate",
      message_id: 3,
      newest_seen_message_id: 4,
    }),
  );
  expect(path()).toEqual(["Q1", "A1", "Next", ""]);
});

it("asks for a refresh only once", async () => {
  const notify = vi.spyOn(notifications, "notify");
  await open();
  for (let sent = 0; sent < 2; sent += 1) {
    await click("Send");
    await refuse("unsupported_protocol_version", "whatever the server said");
  }

  expect(notify).toHaveBeenCalledTimes(1);
});

it("keeps the text of a refused edit, and resends it once the newer turns are on screen", async () => {
  const notify = vi.spyOn(notifications, "notify");
  await open();
  await click("Pick");
  fixture.rows.push(...SENT_ELSEWHERE);
  await click("Edit first");
  const refused = fixture.sent.at(-1)!;
  await refuse("conversation_changed", CHANGED);

  await waitFor(() => expect(path()).toEqual(["Q1", "A1", "Q2", "A2", "Q1 reworded"]));
  expect(notify.mock.calls.map(([text]) => text)).toEqual([CHANGED]);
  expect(readFailedSubmissions("s1").map((record) => record.content)).toEqual(["Q1 reworded"]);
  expect(settings()).toEqual(PICKED);

  await click("Resend unsent");
  expect(fixture.sent.at(-1)).toEqual({ ...refused, newest_seen_message_id: 4 });
});

it("counts every version it holds as seen", async () => {
  fixture.rows.push(
    ...SENT_ELSEWHERE,
    { id: 5, role: "user", content: "Q2 reworded", parent: 2 },
    { id: 6, role: "assistant", content: "A2 new", parent: 5 },
  );
  await open();
  await click("First version");
  await click("Edit first");

  expect(fixture.sent.at(-1)).toMatchObject({ newest_seen_message_id: 6 });
});

it("can edit a turn right after stopping it", async () => {
  await open();
  await click("Send");
  await click("Pick");
  await stop();
  await click("Edit last");

  await waitFor(() =>
    expect(fixture.sent.at(-1)).toMatchObject({
      content: "Next again",
      edited_message_id: 3,
      newest_seen_message_id: 4,
    }),
  );
  expect(settings()).toEqual(PICKED);
});

it("does not count a turn it first meets while looking up a stopped one as seen", async () => {
  await open();
  await click("Send");
  await stop();
  fixture.rows.push(
    { id: 5, role: "user", content: "Q3 elsewhere", parent: 4 },
    { id: 6, role: "assistant", content: "A3 elsewhere", parent: 5 },
  );
  await click("Edit last");

  await waitFor(() =>
    expect(fixture.sent.at(-1)).toMatchObject({ edited_message_id: 3, newest_seen_message_id: 4 }),
  );
});

it("does not mark the old answer as interrupted when a regenerate is refused", async () => {
  await open();
  await click("Regenerate");
  await refuse("regenerate_busy", "busy");

  expect(screen.getByTestId("errors").textContent).toBe("0 completed");
});

it("does not count an answer written elsewhere when it regenerates a stopped turn", async () => {
  await open();
  await click("Send");
  await stop();
  fixture.rows.push(
    { id: 5, role: "user", content: "Q3 elsewhere", parent: 4 },
    { id: 6, role: "assistant", content: "A3 elsewhere", parent: 5 },
  );
  await click("Regenerate");

  await waitFor(() =>
    expect(fixture.sent.at(-1)).toMatchObject({ type: "regenerate", newest_seen_message_id: 4 }),
  );
});

/** Q2 is edited here, refused, and by then deleted on another page. */
async function editDeletedElsewhere() {
  fixture.rows.push(...SENT_ELSEWHERE);
  await open();
  await click("Edit last");
  const refused = fixture.sent.at(-1)!;
  expect(refused).toMatchObject({ content: "Q2 again", edited_message_id: 3 });
  fixture.rows = [...FIRST];
  await refuse("conversation_changed", CHANGED);
  await waitFor(() => expect(path()).toEqual(["Q1", "A1", "Q2 again"]));
  return refused;
}

it.each([
  ["Resend unsent", "Q2 again"],
  ["Reword unsent", "Q1 reworded again"],
])("sends an edit as a new message once its target is deleted: %s", async (button, content) => {
  const refused = await editDeletedElsewhere();
  await click(button);

  await waitFor(() => expect(fixture.replacements).toHaveLength(1));
  const sent = fixture.replacements[0];
  expect(fixture.replaced).toEqual([refused.client_submission_id]);
  expect(sent).toMatchObject({ content, parent_message_id: 2 });
  expect(sent.edited_message_id ?? null).toBeNull();
  expect(sent.client_submission_id).not.toBe(refused.client_submission_id);
  expect(readFailedSubmissions("s1").map((record) => record.content)).toEqual([content]);
});

it("explains a refused rewording, keeps its text, and resends that as its own message", async () => {
  const notify = vi.spyOn(notifications, "notify");
  await open();
  await click("Edit first");
  await refuse("start_turn_rejected", "busy");
  notify.mockClear();
  fixture.rows.push(...SENT_ELSEWHERE);
  fixture.refuseReplacement = CHANGED;
  await click("Reword unsent");

  await waitFor(() => expect(path()).toEqual(["Q1", "A1", "Q2", "A2", "Q1 reworded again"]));
  const reworded = fixture.replacements[0];
  expect(reworded).toMatchObject({ edited_message_id: 1, newest_seen_message_id: 2 });
  expect(notify.mock.calls.map(([text]) => text)).toEqual([CHANGED]);
  expect(readFailedSubmissions("s1").map((record) => record.content)).toEqual(["Q1 reworded again"]);

  await click("Resend unsent");
  expect(fixture.replacements).toHaveLength(1);
  expect(fixture.sent.at(-1)).toMatchObject({
    type: "start_turn",
    client_submission_id: reworded.client_submission_id,
    edited_message_id: 1,
    newest_seen_message_id: 4,
  });
});
