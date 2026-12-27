// MIT-licensed project file (not derived from DeepTutor sources).
// A conversation open in two pages: edits, resends and regenerations of what this page no longer holds in full.
import { screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { readFailedSubmissions } from "@/core/turn/failed-submissions";
import * as notifications from "@/lib/notifications";
import { updateRecoveryPrincipal } from "@/core/account/recovery-principal";
import {
  CHANGED,
  FIRST,
  PICKED,
  SENT_ELSEWHERE,
  click,
  createStaleChatHelpers,
  emit as sendEvent,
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
const refuse = (reason: string, content: string) => refuseStaleChat(emit, reason, content);
const { settings, stop } = createStaleChatHelpers({ fixture, screen, emit, click });

beforeEach(() => {
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  localStorage.clear();
  sessionStorage.clear();
  vi.restoreAllMocks();
  resetStaleChat(fixture, FIRST);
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
