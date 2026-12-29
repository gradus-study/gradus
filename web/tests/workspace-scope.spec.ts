// Modified by the Gradus project, 2026.
import { beforeEach, expect, it, vi } from "vitest";
import { activeWorkspaceId, navigateTask, rememberWorkspaceId, scopedUrl } from "@/lib/workspace-scope";
import { apiUrl, wsUrl } from "@/core/http/client";

beforeEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  window.history.replaceState(null, "", "/learning?dt_workspace=");
  activeWorkspaceId();
});

it("uses the default workspace and keeps explicitly scoped URLs immutable", () => {
  expect(activeWorkspaceId()).toBe("");
  expect(apiUrl("/api/books")).toBe("/api/books?dt_workspace=");
  const fixed = scopedUrl("/files/attachments/a/b/file.pdf", "ws_a");
  window.history.replaceState(null, "", "/learning?dt_workspace=ws_b");
  expect(scopedUrl(fixed)).toBe(fixed);
});

it("stays in the tab's workspace when a URL names none, and pins sockets", () => {
  window.history.replaceState(null, "", "/learning?dt_workspace=ws_a");
  expect(activeWorkspaceId()).toBe("ws_a");
  const socket = wsUrl("/ws");
  window.history.replaceState(null, "", "/learning/books");
  expect(activeWorkspaceId()).toBe("ws_a");
  expect(apiUrl("/api/books")).toBe("/api/books?dt_workspace=ws_a");
  // Only an explicit scope leaves it, General included.
  window.history.replaceState(null, "", "/learning?dt_workspace=");
  expect(activeWorkspaceId()).toBe("");
  window.history.replaceState(null, "", "/chat");
  expect(activeWorkspaceId()).toBe("");
  expect(socket).toBe("/ws?dt_workspace=ws_a");
});

it("does not append workspace identity to external or signed URLs", () => {
  expect(scopedUrl("https://example.org/video?signature=abc", "ws_a")).toBe("https://example.org/video?signature=abc");
  expect(scopedUrl("//example.org/video", "ws_a")).toBe("//example.org/video");
});

it("pins same-origin absolute URLs and honors legacy workspace links", () => {
  expect(scopedUrl(`${window.location.origin}/api/books`, "ws_a"))
    .toBe(`${window.location.origin}/api/books?dt_workspace=ws_a`);
  expect(scopedUrl("/chat?workspace=ws_b", "ws_a"))
    .toBe("/chat?workspace=ws_b&dt_workspace=ws_b");
});

it("keeps bare learning navigation in the current workspace", () => {
  window.history.replaceState(null, "", "/chat?dt_workspace=ws_a");
  const push = vi.fn();
  navigateTask("/learning/books", push);
  expect(push).toHaveBeenCalledWith("/learning/books?dt_workspace=ws_a");
});

it("moves between conversations without asking the router", () => {
  window.history.replaceState(null, "", "/chat/s1?dt_workspace=ws_a&readerPage=4");
  const push = vi.fn();
  navigateTask("/chat/s2", push);
  expect(window.location.pathname + window.location.search).toBe("/chat/s2?dt_workspace=ws_a");
  navigateTask("/chat?mode=learning", push);
  expect(window.location.pathname + window.location.search).toBe(
    "/chat?mode=learning&dt_workspace=ws_a",
  );
  expect(push).not.toHaveBeenCalled();
});

it("leaves the router every move into or out of the conversations", () => {
  const push = vi.fn();
  window.history.replaceState(null, "", "/learning/books?dt_workspace=ws_a");
  navigateTask("/chat/s2", push);
  window.history.replaceState(null, "", "/chat/s2?dt_workspace=ws_a");
  navigateTask("/learning/books", push);
  expect(push.mock.calls).toEqual([
    ["/chat/s2?dt_workspace=ws_a"],
    ["/learning/books?dt_workspace=ws_a"],
  ]);
});

it("records the last workspace for the next fresh tab", () => {
  rememberWorkspaceId("ws_last");
  expect(localStorage.getItem("deeptutor:workspace")).toBe("ws_last");
  expect(sessionStorage.getItem("deeptutor:workspace")).toBe("ws_last");
});
