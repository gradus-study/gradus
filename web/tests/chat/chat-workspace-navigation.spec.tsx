// Modified by the Gradus project, 2026.
// Conversation navigation preserves the active session, scopes attachments, and exposes header, search and panel controls.
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { jsonResponse } from "@/tests/helpers/boundary";
import { GRADUS_HEADER_ACTION_LABELS } from "../tm-header-actions";
import {
  admit,
  attachmentNames,
  chat,
  cleanupChatPage,
  commands,
  goTo,
  openChat,
  pasteFiles,
  recorded,
  saveSession,
  saved,
  sendFromComposer,
  server,
  setupChatPage,
  settle,
  streamed,
} from "./helpers/chat-page";

vi.mock("next/navigation", async (importOriginal) =>
  (await import("./helpers/chat-page-route")).chatNavigation(importOriginal));
vi.mock("next/dynamic", async () => (await import("./helpers/chat-page-route")).appDynamic());

/** The browser's image decoder: a photo is measured when a test says so, by its file name. */
const decoder = { requested: [] as string[], waiting: new Map<string, () => void>() };
class SlowImage {
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  naturalWidth = 0;
  naturalHeight = 0;
  set src(url: string) {
    const name = url.replace(/^blob:/, "");
    decoder.requested.push(name);
    decoder.waiting.set(name, () => {
      this.naturalWidth = 64;
      this.naturalHeight = 48;
      this.onload?.();
    });
  }
}
const measured = (name: string) =>
  act(async () => {
    decoder.waiting.get(name)!();
    decoder.waiting.delete(name);
  });

describe("ChatWorkspace navigation", () => {
  beforeEach(setupChatPage);
  afterEach(cleanupChatPage);

  it("Gradus header actions: notes · side panel · ⋯ (the set the learning pages share)", async () => {
    await openChat();
    const actions = document.querySelector("[data-page-actions]");
    const labels = [...(actions?.querySelectorAll("button") ?? [])].map((button) =>
      button.getAttribute("aria-label"),
    );
    expect(labels).toEqual(GRADUS_HEADER_ACTION_LABELS);
  });

  it("leaves the photos of a conversation behind when switching to another", async () => {
    decoder.requested = [];
    decoder.waiting = new Map();
    vi.stubGlobal("Image", SlowImage);
    vi.spyOn(URL, "createObjectURL").mockImplementation((file) => `blob:${(file as File).name}`);
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
    const preparing = () => document.querySelector('[data-keep-page="true"]') !== null;
    saveSession("a");
    saveSession("b");

    await openChat("a");
    await act(async () => pasteFiles("a1.jpg", "a2.jpg"));
    expect(preparing()).toBe(true);

    await goTo("b");
    expect(preparing()).toBe(false);

    // The old work ends while the new conversation prepares a photo of its own.
    await act(async () => pasteFiles("b1.jpg"));
    await measured("a1.jpg");
    await waitFor(() => expect(decoder.requested).toEqual(["a1.jpg", "b1.jpg", "a2.jpg"]));
    expect(preparing()).toBe(true);
    await measured("a2.jpg");
    expect(preparing()).toBe(true);
    await measured("b1.jpg");
    await waitFor(() => expect(attachmentNames()).toEqual(["b1.jpg"]));
  });

  it("keeps the libraries and tools it has when asking again fails", async () => {
    server.knowledgeList = () => jsonResponse([{ name: "calculus" }]);
    server.tools = () => jsonResponse({ enabled_optional_tools: ["reason"], tools: [] });
    saveSession("s1", [], { preferences: { knowledge_bases: ["calculus"] } });
    await openChat("s1");
    await waitFor(() => expect(chat.state.enabledTools).toEqual(["reason"]));
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    fireEvent.click(screen.getByRole("menuitem", { name: /Knowledge bases/ }));
    expect(screen.getByRole("menuitemcheckbox", { name: "calculus" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Add" }));

    const toolsBefore = recorded.filter((call) => call.pathname === "/api/tools").length;
    server.knowledgeList = () => Promise.reject(new Error("busy"));
    server.tools = () => Promise.reject(new Error("busy"));
    await act(async () => void window.dispatchEvent(new Event("focus")));
    await waitFor(() =>
      expect(recorded.filter((call) => call.pathname === "/api/tools").length).toBeGreaterThan(toolsBefore),
    );
    await settle();
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    fireEvent.click(screen.getByRole("menuitem", { name: /Knowledge bases/ }));
    expect(screen.getByRole("menuitemcheckbox", { name: "calculus" })).toBeInTheDocument();
    expect(chat.state.enabledTools).toEqual(["reason"]);
    expect(chat.state.knowledgeBases).toEqual(["calculus"]);
  });

  it.each([
    ["cannot say", false, ["calculus", "account:u-2:kb:Notes"]],
    ["says that it is gone", true, ["calculus"]],
  ])("with a library of another account missing from the list, the server %s", async (_, gone, kept) => {
    const checkedRefs: string[] = [];
    server.knowledgeList = () => jsonResponse([{ name: "calculus" }]);
    server.knowledgeCheck = (ref) => {
      checkedRefs.push(ref);
      return jsonResponse({}, gone ? 404 : 200);
    };
    saveSession("s1", [], {
      preferences: { knowledge_bases: ["calculus", "deleted", "account:u-2:kb:Notes"] },
    });
    await openChat("s1");
    await waitFor(() => expect(chat.state.knowledgeBases).toEqual(kept));
    await settle();
    expect(chat.state.knowledgeBases).toEqual(kept);
    expect(checkedRefs).toContain("account:u-2:kb:Notes");
    expect(checkedRefs).not.toContain("deleted");
  });

  it("leaves the conversation alone that was opened before the server answered", async () => {
    let answer!: (gone: boolean) => void;
    server.knowledgeList = () => jsonResponse([{ name: "calculus" }, { name: "algebra" }]);
    saveSession("a", [saved(1, "user", "About limits")], {
      preferences: { knowledge_bases: ["calculus", "account:u-2:kb:Notes"] },
    });
    saveSession("b", [saved(1, "user", "About groups")], {
      preferences: { knowledge_bases: ["algebra"] },
    });
    // Conversation b was open before, so the page can show it again at once.
    await openChat("b");
    server.knowledgeCheck = () =>
      new Promise<Response>((resolve) => {
        answer = (gone) => resolve(jsonResponse({}, gone ? 404 : 200));
      });
    await goTo("a");
    await waitFor(() => expect(answer).toBeTypeOf("function"));

    await act(async () => {
      // Conversation b is opened, and the server answers about a before the page is drawn again.
      expect(chat.showCachedSession("b")).toBe(true);
      answer(true);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(chat.state.sessionId).toBe("b");
    expect(chat.state.knowledgeBases).toEqual(["algebra"]);
    // The answer was about the first conversation: its gone library is dropped there.
    await act(async () => void chat.showCachedSession("a"));
    expect(chat.state.knowledgeBases).toEqual(["calculus"]);
  });

  it("knows a new conversation by the same key once it is saved", async () => {
    saveSession("s2", [saved(1, "user", "Elsewhere")]);
    await openChat();
    await sendFromComposer("Why?");
    const rowOf = () => {
      const scroll = document.querySelector("[data-chat-scroll-root]") as HTMLElement;
      return within(scroll).getByText("Why?").closest("[data-chat-message-id]");
    };
    const draftRow = rowOf();
    expect(draftRow).not.toBeNull();
    expect(chat.state.sessionId).toBeNull();

    // The server names the conversation: the same one, under its saved key.
    await admit("t1");
    await waitFor(() => expect(chat.state.sessionId).toBe("s1"));
    expect(rowOf()).toBe(draftRow);

    await goTo("s2");
    const transcript = document.querySelector("[data-chat-scroll-root]") as HTMLElement;
    await within(transcript).findByText("Elsewhere");
    expect(within(transcript).queryByText("Why?")).toBeNull();
  });

  it("opens the conversation find bar with Ctrl/Cmd+F and closes it with Escape", async () => {
    saveSession("s-find", [saved(1, "user", "Hello there")]);
    await openChat("s-find");

    const findButton = screen.getByRole("button", { name: "Find in this conversation" });
    expect(findButton).toHaveAttribute("aria-keyshortcuts", "Control+F Meta+F");

    // The shortcut works without clicking into the chat first.
    expect(
      fireEvent.keyDown(window, { key: "f", code: "KeyF", ctrlKey: true, metaKey: true }),
    ).toBe(false);
    const searchbox = screen.getByRole("searchbox", { name: "Find in this conversation" });
    expect(searchbox).toHaveFocus();

    // Focus can leave the bar (e.g. back to prose); the shortcut must return
    // it to the query instead of treating the already-open state as a no-op.
    searchbox.blur();
    expect(searchbox).not.toHaveFocus();
    expect(
      fireEvent.keyDown(window, { key: "f", code: "KeyF", ctrlKey: true, metaKey: true }),
    ).toBe(false);
    expect(searchbox).toHaveFocus();

    // The header button is the same entry point and must re-focus as well.
    searchbox.blur();
    fireEvent.click(findButton);
    expect(searchbox).toHaveFocus();

    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("searchbox", { name: "Find in this conversation" })).toBeNull();
  });

  it("offers jump to latest as an icon-only button with an accessible label", async () => {
    // jsdom lays nothing out: the conversation is taller than its window.
    vi.spyOn(Element.prototype, "clientHeight", "get").mockReturnValue(200);
    vi.spyOn(Element.prototype, "scrollHeight", "get").mockReturnValue(1000);
    saveSession("s-jump", [saved(1, "user", "Hello there")]);
    await openChat("s-jump");

    const scroll = document.querySelector("[data-chat-scroll-root]") as HTMLElement;
    scroll.scrollTop = 0;
    fireEvent.scroll(scroll);

    const jump = await screen.findByRole("button", { name: "Jump to latest" });
    expect(jump).toHaveAttribute("aria-label", "Jump to latest");
    // Icon-only: the label lives on the button, not in visible text.
    expect(jump).toHaveTextContent("");

    fireEvent.click(jump);
    expect(screen.queryByRole("button", { name: "Jump to latest" })).toBeNull();
  });

  /** Expand the composer into the side panel's Compose tab. */
  async function expandComposer() {
    await openChat();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Expand editor" }));
    });
    // The side panel is loaded on first use; its Compose tab appears once it has loaded.
    await screen.findByRole("button", { name: "Compose" });
  }

  it("wires the composer expand to the sidebar Compose tab", async () => {
    await expandComposer();
    expect(screen.getByRole("button", { name: "Compose" })).toBeInTheDocument();
    // The inline composer stands for the tab meanwhile.
    expect(screen.getByText("Editing in the side panel")).toBeInTheDocument();
  });

  it("routes the top-bar panel button through the shared close path", async () => {
    await expandComposer();
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "Activity" })[0]);
    });
    await settle();
    // Closing the panel must close the Compose tab too, or the inline
    // composer keeps showing its summary after the panel is gone.
    expect(screen.queryByRole("button", { name: "Compose" })).toBeNull();
    expect(screen.queryByText("Editing in the side panel")).toBeNull();
  });

  it("marks the transcript busy while streaming and announces when the reply ends", async () => {
    await openChat();
    await sendFromComposer("Hello");
    await admit("t1");
    const scroll = document.querySelector("[data-chat-scroll-root]");
    expect(scroll).toHaveAttribute("aria-busy", "true");
    const live = document.querySelector('[aria-live="polite"].sr-only');
    expect(live).toHaveTextContent("Generating…");

    await streamed("t1", "content", {}, "Hi.");
    await streamed("t1", "done", { status: "completed", user_message_id: 1, assistant_message_id: 2 });
    await waitFor(() => expect(live).toHaveTextContent("Reply complete"));
    expect(scroll).not.toHaveAttribute("aria-busy");
  });

  it("the course chip follows the route, and is locked while the page still holds the previous conversation", async () => {
    server.courses = true;
    const onCourse = { preferences: { mastery_path_id: "p_calc" } };
    saveSession("chat-a", [saved(1, "user", "First")], onCourse);
    saveSession("chat-b", [saved(1, "user", "Second")], onCourse);
    await openChat("chat-a");
    await screen.findByRole("button", { name: "Course: Calculus" });
    // Reading the next conversation takes until the test lets it.
    let release!: () => void;
    server.read = (id) =>
      id === "chat-b" ? new Promise<void>((resolve) => (release = resolve)) : Promise.resolve();

    await goTo("chat-b");
    const lockedChip = await screen.findByRole("button", { name: "Course: Calculus" });
    expect(chat.state.sessionId).toBe("chat-a");
    expect(lockedChip).toBeDisabled();

    await act(async () => release());
    await waitFor(() => expect(chat.state.sessionId).toBe("chat-b"));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Course: Calculus" })).toBeEnabled(),
    );
    expect(chat.state.masteryPathId).toBe("p_calc");
    // Leaving the course clears the conversation's course path for its next turn.
    fireEvent.click(screen.getByRole("button", { name: "Course: Calculus" }));
    await act(async () => {
      fireEvent.click(screen.getByRole("menuitem", { name: "Remove from course" }));
    });
    await settle();
    expect(
      recorded.some(
        (call) => call.pathname === "/api/courses/sessions/chat-b/unbind" && call.method === "POST",
      ),
    ).toBe(true);
    expect(chat.state.masteryPathId).toBeNull();
    await sendFromComposer();
    await waitFor(() => expect(commands("start_turn")).toHaveLength(1));
    expect(commands("start_turn")[0]).toMatchObject({ session_id: "chat-b", mastery_path_id: null });
  });
});
