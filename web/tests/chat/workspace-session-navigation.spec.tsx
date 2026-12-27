// MIT-licensed project file (not derived from DeepTutor sources).
// Conversation navigation locks course actions during failed loads and keeps the reader's place.
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  chat,
  cleanupChatPage,
  goTo,
  openChat,
  recorded,
  saveSession,
  saved,
  server,
  setupChatPage,
  settle,
} from "./helpers/chat-page";

vi.mock("next/navigation", async (importOriginal) =>
  (await import("./helpers/chat-page-route")).chatNavigation(importOriginal));
vi.mock("next/dynamic", async () => (await import("./helpers/chat-page-route")).appDynamic());

const scrollRoot = () => document.querySelector<HTMLElement>("[data-chat-scroll-root]")!;

/** jsdom lays nothing out: give the transcript a height to scroll in. */
function layOut(root: HTMLElement) {
  Object.defineProperty(root, "scrollHeight", { configurable: true, value: 2000 });
  Object.defineProperty(root, "clientHeight", { configurable: true, value: 500 });
}

/** The reader turns the wheel up to `top`. */
async function scrollTo(top: number) {
  await act(async () => {
    fireEvent.wheel(scrollRoot(), { deltaY: -100 });
    scrollRoot().scrollTop = top;
    fireEvent.scroll(scrollRoot());
  });
}

describe("ChatWorkspace persistent session switching", () => {
  beforeEach(setupChatPage);
  afterEach(cleanupChatPage);

  it("keeps the course chip locked when the next conversation fails to load while the page holds the previous one", async () => {
    server.courses = true;
    const onCourse = { preferences: { mastery_path_id: "p_calc" } };
    saveSession("session-a", [saved(1, "user", "First")], onCourse);
    saveSession("session-b", [saved(1, "user", "Second")], onCourse);
    await openChat("session-a");
    const chip = () => screen.getByRole("button", { name: "Course: Calculus" });
    await waitFor(() => expect(chip()).toBeEnabled());

    let fail!: () => void;
    server.read = (id) =>
      id === "session-b"
        ? new Promise<void>((_, reject) => (fail = () => reject(new Error("boom"))))
        : Promise.resolve();
    await goTo("session-b");
    expect(chip()).toBeDisabled();

    await act(async () => fail());
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
    // The address names session-b while the page still holds session-a.
    expect(window.location.pathname).toBe("/chat/session-b");
    expect(chat.state.sessionId).toBe("session-a");
    expect(chip()).toBeDisabled();
  });

  it("scrolls to bottom on cached session switch and does not yank if user scrolls up before revalidate settles", async () => {
    saveSession("session-a", [saved(1, "user", "Session A question"), saved(2, "assistant", "Session A answer", 1)]);
    saveSession("session-b", [saved(10, "user", "Session B question"), saved(11, "assistant", "Session B answer", 10)]);
    // Opened once, so the page holds session-b when it comes back to it.
    await openChat("session-b");
    await goTo("session-a");
    await waitFor(() => expect(scrollRoot()).toHaveTextContent("Session A answer"));
    layOut(scrollRoot());

    // Reader scrolls up inside session A.
    await scrollTo(200);
    expect(scrollRoot().scrollTop).toBe(200);

    // (a) Switch to cached session B: shown at once, at the bottom, while the server is asked again.
    let release!: () => void;
    server.read = (id) =>
      id === "session-b" ? new Promise<void>((resolve) => (release = resolve)) : Promise.resolve();
    const reads = recorded.filter((call) => call.pathname === "/api/sessions/session-b").length;
    await goTo("session-b");
    expect(scrollRoot()).toHaveTextContent("Session B answer");
    expect(recorded.filter((call) => call.pathname === "/api/sessions/session-b")).toHaveLength(reads + 1);
    layOut(scrollRoot());
    await settle();
    expect(scrollRoot().scrollTop).toBe(2000);

    // (b) Reader scrolls up inside session B before the server answers.
    await scrollTo(300);
    saveSession("session-b", [
      saved(10, "user", "Session B question"),
      saved(11, "assistant", "Session B answer", 10),
      saved(12, "user", "Session B follow-up", 11),
      saved(13, "assistant", "Session B revalidated", 12),
    ]);
    await act(async () => release());
    await waitFor(() => expect(scrollRoot()).toHaveTextContent("Session B revalidated"));
    await settle();

    expect(scrollRoot().scrollTop).toBe(300);
  });
});
