import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import ChatMarkdownNoteTab from "@/components/chat/home/ChatMarkdownNoteTab";
import { initI18n } from "@/i18n/init";

initI18n("en");

const created: unknown[] = [];

beforeEach(() => {
  created.length = 0;
  window.localStorage.clear();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/auth/status")) {
        return Response.json({ enabled: false, authenticated: false });
      }
      if (url.includes("/api/documents") && init?.method === "POST") {
        created.push(JSON.parse(String(init.body)));
        return Response.json({ detail: "stop here" }, { status: 500 });
      }
      return Response.json({});
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("creates the conversation note without a parent page", async () => {
  render(<ChatMarkdownNoteTab sessionId="s1" />);
  const button = await screen.findByRole("button", { name: "Create a note" });
  await vi.waitFor(() => expect(button.hasAttribute("disabled")).toBe(false));
  fireEvent.click(button);
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(created).toEqual([{ title: "Conversation notes", content: "" }]);
});
