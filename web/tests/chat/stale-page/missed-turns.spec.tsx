// MIT-licensed project file (not derived from DeepTutor sources).
// A conversation open in two pages: what this page sends, and what it shows
// once the server has put its message after turns it never saw.
import { act, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { readFailedSubmissions } from "@/core/turn/failed-submissions";
import { recordToasts } from "@/tests/helpers/toasts";
import { onPageRefused } from "@/lib/page-build";
import { updateRecoveryPrincipal } from "@/core/account/recovery-principal";
import {
  FIRST,
  PICKED,
  SENT_ELSEWHERE,
  click,
  createStaleChatHelpers,
  emit as sendEvent,
  finish as finishStaleChat,
  open as openStaleChat,
  path,
  refuse as refuseStaleChat,
  resetStaleChat,
} from "@/tests/helpers/stale-chat";
import { fixture } from "@/tests/helpers/stale-chat-mocks";

initI18n("en");

vi.mock("@/core/turn/UnifiedTurnClient", async () => {
  const { createUnifiedTurnClientMock, fixture } = await import("@/tests/helpers/stale-chat-mocks");
  return createUnifiedTurnClientMock(fixture);
});

vi.mock("@/lib/session-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/session-api")>();
  const { createSessionApiMock, fixture } = await import("@/tests/helpers/stale-chat-mocks");
  return createSessionApiMock(actual, fixture);
});

const emit = (event: Record<string, unknown>) => sendEvent(fixture, event);
const open = () => openStaleChat(fixture);
const finish = (turn: string, user: number, parent: number | null, content: string) =>
  finishStaleChat(fixture, emit, turn, user, parent, content);
const refuse = (reason: string, content: string) => refuseStaleChat(emit, reason, content);
const { settings, stop } = createStaleChatHelpers({ fixture, screen, emit, click });

beforeEach(() => {
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  localStorage.clear();
  sessionStorage.clear();
  vi.restoreAllMocks();
  resetStaleChat(fixture, FIRST);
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
  const toasts = recordToasts();
  await open();
  await click("Send");
  await refuse("unsupported_protocol_version", "whatever the server said");

  expect(toasts.messages()).toContain(
    "This page has been updated. Please refresh.",
  );
  expect(readFailedSubmissions("s1").map((record) => record.content)).toEqual(["Next"]);
});

it("leaves a refused version to the page that handles it", async () => {
  const toasts = recordToasts();
  const refused = vi.fn();
  const release = onPageRefused(refused);
  await open();
  await click("Send");
  await refuse("unsupported_protocol_version", "whatever the server said");
  release();

  expect(refused).toHaveBeenCalledTimes(1);
  expect(toasts.messages()).toEqual([]);
  expect(readFailedSubmissions("s1").map((record) => record.content)).toEqual(["Next"]);
});

it("keeps the settings picked while the answer was coming when it shows missed turns", async () => {
  await open();
  fixture.rows.push(...SENT_ELSEWHERE);
  await click("Send");
  await click("Pick");
  await finish("t5", 5, 4, "A3");

  await waitFor(() => expect(path()).toEqual(["Q1", "A1", "Q2", "A2", "Next", "A3"]));
  expect(settings()).toEqual(PICKED);
});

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
  // One read for the stored answer of the stopped turn, which can differ from what was streamed.
  // It replaces only that answer: the rest of the conversation is not read again.
  await waitFor(() => expect(fixture.reads).toBe(1));
  expect(path()).toEqual(["Q1", "A1", "Next", "Half"]);
  await click("Send");
  expect(fixture.sent.at(-1)).toMatchObject({ type: "start_turn", parent_message_id: 4 });
  await click("Pick");
  await finish("t5", 5, 4, "A3");

  expect(path()).toEqual(["Q1", "A1", "Next", "Half", "Next", "A3"]);
  expect(fixture.reads).toBe(1);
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
