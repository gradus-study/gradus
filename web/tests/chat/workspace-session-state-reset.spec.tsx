// MIT-licensed project file (not derived from DeepTutor sources).
// Returning to a draft reapplies launch intent and resets conversation-scoped page state.
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { jsonResponse } from "@/tests/helpers/boundary";
import {
  admit,
  attachmentNames,
  chat,
  cleanupChatPage,
  goTo,
  openChat,
  saveSession,
  saved,
  sendFromComposer,
  server,
  setupChatPage,
  settle,
} from "./helpers/chat-page";

vi.mock("next/navigation", async (importOriginal) =>
  (await import("./helpers/chat-page-route")).chatNavigation(importOriginal));
vi.mock("next/dynamic", async () => (await import("./helpers/chat-page-route")).appDynamic());

const research = { preferences: { capability: "deep_research" } };

/** Pick what Research needs and confirm it, in the side panel's Activity card. */
async function confirmResearch() {
  const mode = await screen.findByRole("combobox", { name: "Mode" });
  await act(async () => {
    fireEvent.change(mode, { target: { value: "report" } });
    fireEvent.change(screen.getByRole("combobox", { name: "Depth" }), { target: { value: "quick" } });
  });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
  });
  expect(screen.getByRole("button", { name: "Confirmed" })).toBeDisabled();
}

const referred = (title: string) => screen.queryByRole("button", { name: `Chat History · ${title}` });

/** Refer to another chat from the composer's Add menu. */
async function referTo(title: string) {
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
  });
  await act(async () => {
    fireEvent.click(screen.getByRole("menuitem", { name: "Refer to a chat" }));
  });
  const dialog = await screen.findByRole("dialog", { name: "Refer to a chat" });
  const row = (await within(dialog).findByText(title)).closest<HTMLElement>(".tm-ref-row")!;
  fireEvent.click(within(row).getByRole("checkbox"));
  await act(async () => {
    fireEvent.click(within(dialog).getByRole("button", { name: "Refer to 1" }));
  });
  await waitFor(() => expect(referred(title)).not.toBeNull());
}

describe("ChatWorkspace persistent session switching", () => {
  beforeEach(setupChatPage);
  afterEach(cleanupChatPage);

  it("re-applies ?agent and launch intent (?capability) when navigating from /chat/<id> back to /chat while mounted", async () => {
    server.capabilities = ["chat", "deep_research"];
    server.knowledgeList = () => jsonResponse([{ name: "agent-alpha", metadata: { type: "subagent" } }]);
    saveSession("session-a", [saved(1, "user", "First")]);
    await openChat(undefined, "?capability=deep_research");
    await waitFor(() => expect(chat.state.activeCapability).toBe("deep_research"));

    await goTo("session-a");
    await waitFor(() => expect(chat.state.sessionId).toBe("session-a"));
    expect(chat.state.activeCapability).not.toBe("deep_research");

    // The same launch query again, now with an agent, while the page stayed mounted.
    await act(async () =>
      window.history.pushState(null, "", "/chat?capability=deep_research&agent=agent-alpha"));
    await waitFor(() => {
      expect(chat.state.sessionId).toBeNull();
      expect(chat.state.activeCapability).toBe("deep_research");
      expect(chat.state.knowledgeBases).toEqual(["agent-alpha"]);
    });
  });

  it("resets per-session attachments, references, and capabilityConfigConfirmed across session switches without leaking into the next session's localStorage key", async () => {
    server.capabilities = ["chat", "deep_research"];
    saveSession("session-a", [saved(1, "user", "First")], research);
    saveSession("session-b", [saved(1, "user", "Second")], research);
    saveSession("other", [saved(1, "user", "Elsewhere")], { title: "Another chat" });
    await openChat("session-a");

    await act(async () => {
      fireEvent.change(document.querySelector('input[type="file"]')!, {
        target: { files: [new File(["x"], "notes.pdf", { type: "application/pdf" })] },
      });
    });
    await waitFor(() => expect(attachmentNames()).toContain("notes.pdf"));
    await referTo("Another chat");
    await confirmResearch();

    await goTo("session-b");
    await waitFor(() => expect(chat.state.sessionId).toBe("session-b"));
    expect(attachmentNames()).toEqual([]);
    await waitFor(() => expect(referred("Another chat")).toBeNull());
    expect(await screen.findByRole("button", { name: "Confirm" })).toBeInTheDocument();

    const savedForB = window.localStorage.getItem("dt:chat:capability-config:session-b");
    expect(savedForB).not.toBeNull();
    expect(JSON.parse(savedForB as string).capabilityConfigConfirmed).toBe(false);
  });

  it("does not redirect back to the previous session when switching from /chat/<id> to /chat, and redirects once a new session id is assigned", async () => {
    saveSession("session-a", [saved(1, "user", "First")]);
    await openChat("session-a");

    await goTo(null);
    await waitFor(() => expect(chat.state.sessionId).toBeNull());
    await settle();
    expect(window.location.pathname).toBe("/chat");

    await sendFromComposer("Why?");
    await admit("t1", "s-new");
    await waitFor(() => expect(window.location.pathname).toBe("/chat/s-new"));
  });

  it("closes the Compose tab on a real conversation switch", async () => {
    saveSession("session-a", [saved(1, "user", "First")]);
    saveSession("session-b", [saved(1, "user", "Second")]);
    await openChat("session-a");
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Expand editor" }));
    });
    await settle();
    expect(await screen.findByRole("button", { name: "Compose" })).toBeInTheDocument();
    expect(await screen.findByText("Editing in the side panel")).toBeInTheDocument();

    await goTo("session-b");
    await waitFor(() => expect(chat.state.sessionId).toBe("session-b"));
    expect(screen.queryByRole("button", { name: "Compose" })).toBeNull();
    expect(screen.queryByText("Editing in the side panel")).toBeNull();
  });
});
