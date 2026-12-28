// MIT-licensed project file (not derived from DeepTutor sources).
// Saving a draft preserves compose and announcement state until a real conversation switch.
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { UI_LAYOUT_STORAGE_KEY } from "@/lib/ui-layout";
import { jsonResponse } from "@/tests/helpers/boundary";
import {
  admit,
  chat,
  cleanupChatPage,
  commands,
  goTo,
  openChat,
  saveSession,
  saved,
  server,
  setupChatPage,
  settle,
  streamed,
} from "./helpers/chat-page";

vi.mock("next/navigation", async (importOriginal) =>
  (await import("./helpers/chat-page-route")).chatNavigation(importOriginal));
vi.mock("next/dynamic", async () => (await import("./helpers/chat-page-route")).appDynamic());

/** The screen reader's announcement of the reply. */
const announcement = () => document.querySelector('[aria-live="polite"].sr-only')!;

/** Write in the textbox that has focus, and send it with Enter. */
async function sendFrom(textbox: HTMLElement, content: string) {
  const { replaceComposerText } = await import("@/tests/helpers/composer-editor");
  await act(async () => replaceComposerText(textbox, content));
  await act(async () => {
    fireEvent.keyDown(textbox, { key: "Enter" });
  });
  await settle();
}

describe("ChatWorkspace persistent session switching", () => {
  beforeEach(setupChatPage);
  afterEach(cleanupChatPage);

  it("preserves the Compose tab and the reply announcement when the draft is saved by the server, and resets them only on a real conversation switch", async () => {
    await openChat();
    await sendFrom(screen.getByRole("textbox"), "Why?");
    await waitFor(() => expect(commands("start_turn")).toHaveLength(1));
    expect(announcement()).toHaveTextContent("Generating…");
    // Writing the next question in the side panel meanwhile.
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Expand editor" }));
    });
    await settle();
    await waitFor(() => expect(screen.getByRole("button", { name: "Compose" })).toBeInTheDocument());

    // The server saves the draft as s1, and the address follows.
    await admit("t1", "s1");
    await waitFor(() => expect(window.location.pathname).toBe("/chat/s1"));
    expect(chat.state.sessionId).toBe("s1");
    await waitFor(() => expect(screen.getByRole("button", { name: "Compose" })).toBeInTheDocument());
    expect(announcement()).toHaveTextContent("Generating…");

    saveSession("s1", [saved(1, "user", "Why?"), saved(2, "assistant", "Because.", 1)]);
    await streamed("t1", "content", {}, "Because.");
    await streamed("t1", "done", { status: "completed", user_message_id: 1, assistant_message_id: 2 });
    await waitFor(() => expect(announcement()).toHaveTextContent("Reply complete"));

    await goTo(null);
    await waitFor(() => expect(chat.state.sessionId).toBeNull());
    expect(screen.queryByRole("button", { name: "Compose" })).toBeNull();
    expect(announcement()).toHaveTextContent("");
  });

  it.each([
    ["failed", "Reply failed"],
    ["cancelled", "Reply stopped"],
  ] as const)("announces a %s reply state", async (status, announcementText) => {
    await openChat();
    await sendFrom(screen.getByRole("textbox"), "Why?");
    await waitFor(() => expect(commands("start_turn")).toHaveLength(1));
    await streamed("t1", "done", { status });
    await waitFor(() => expect(announcement()).toHaveTextContent(announcementText));
  });

  it("opens a saved conversation containing a visual without displayable content", async () => {
    saveSession("visual-only", [
      saved(1, "user", "Show the chart"),
      saved(2, "assistant", "The chart was unavailable.", 1, {
        events: [{
          type: "result",
          source: "visualize",
          stage: "",
          content: "",
          metadata: { render_type: "chartjs" },
          timestamp: 1,
          session_id: "visual-only",
          turn_id: "t1",
          seq: 1,
        }],
      }),
    ]);
    await openChat("visual-only");
    expect(await screen.findByText("The chart was unavailable.")).toBeInTheDocument();
  });

  it("restores the configured subagent budget and rotates the welcome greeting when switching conversations", async () => {
    let hour = 9;
    vi.spyOn(Date.prototype, "getHours").mockImplementation(() => hour);
    vi.spyOn(Math, "random").mockReturnValue(0);
    localStorage.setItem(UI_LAYOUT_STORAGE_KEY, "classic");
    server.knowledgeList = () => jsonResponse([{ name: "agent-alpha", metadata: { type: "subagent" } }]);
    saveSession("session-b");

    /** Ask agent-alpha, and say how many rounds Gradus may ask it. */
    async function askAlpha() {
      const agents = await screen.findByRole("button", { name: /^Agents/ });
      await act(async () => {
        fireEvent.click(agents);
      });
      const option = await screen.findByRole("option", { name: /agent-alpha/ });
      if (option.getAttribute("aria-selected") !== "true") {
        await act(async () => {
          fireEvent.click(option);
        });
      }
    }
    const rounds = () => document.querySelector(".dt-tray-budget-value")?.textContent;

    await openChat();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Good morning.");
    await askAlpha();
    await waitFor(() => expect(rounds()).toBe("3"));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "More rounds" }));
    });
    expect(rounds()).toBe("4");
    // Closed again before leaving.
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /^Agents/ }));
    });
    expect(screen.queryByRole("option", { name: /agent-alpha/ })).toBeNull();

    hour = 20;
    await goTo("session-b");
    await waitFor(() => expect(chat.state.sessionId).toBe("session-b"));
    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Good evening."));
    await askAlpha();
    await waitFor(() => expect(rounds()).toBe("3"));
  });

  it("keeps the side panel open across conversation switches when its preference is on, without writing the preference", async () => {
    localStorage.setItem("dt:chat:viewer-panel", "1");
    saveSession("session-a", [saved(1, "user", "First")]);
    saveSession("session-b", [saved(1, "user", "Second")]);
    const panel = () => document.querySelector("[data-viewer-open]")?.getAttribute("data-viewer-open");
    await openChat("session-a");
    await waitFor(() => expect(panel()).toBe("true"));

    const setItem = vi.spyOn(localStorage, "setItem");
    await goTo("session-b");
    await waitFor(() => expect(chat.state.sessionId).toBe("session-b"));
    expect(panel()).toBe("true");
    expect(localStorage.getItem("dt:chat:viewer-panel")).toBe("1");
    expect(setItem).not.toHaveBeenCalledWith("dt:chat:viewer-panel", expect.anything());
  });

  it("keeps a confirmed Research setup when the draft is saved under an id with an older record", async () => {
    server.capabilities = ["chat", "deep_research"];
    localStorage.setItem(
      "dt:chat:capability-config:session-reused",
      JSON.stringify({ capabilityConfigConfirmed: false }),
    );
    await openChat(undefined, "?capability=deep_research");
    await waitFor(() => expect(chat.state.activeCapability).toBe("deep_research"));

    const mode = await screen.findByRole("combobox", { name: "Mode" });
    await act(async () => {
      fireEvent.change(mode, { target: { value: "report" } });
      fireEvent.change(screen.getByRole("combobox", { name: "Depth" }), { target: { value: "quick" } });
    });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
    });
    expect(screen.getByRole("button", { name: "Confirmed" })).toBeDisabled();

    await sendFrom(screen.getAllByRole("textbox")[0], "Compare the two methods");
    await admit("t1", "session-reused");
    await waitFor(() => expect(chat.state.sessionId).toBe("session-reused"));

    expect(screen.getByRole("button", { name: "Confirmed" })).toBeDisabled();
    await waitFor(() => {
      const record = localStorage.getItem("dt:chat:capability-config:session-reused");
      expect(JSON.parse(record as string).capabilityConfigConfirmed).toBe(true);
    });
  });
});
