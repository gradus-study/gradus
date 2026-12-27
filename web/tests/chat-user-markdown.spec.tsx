// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ChatMessageList } from "@/features/chat/messages";
import { initI18n } from "@/i18n/init";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

initI18n("en");

const content = "## 一、选择题\n\n1. 计算 $z = \\frac{1+i}{1-i}$，再求 $\\oint_C z\\,dz$。\n2. $\\sum_{k=1}^n k$ 与 $\\lim_{x\\to0}\\frac{\\sin x}{x}$。";

beforeEach(() => {
  // No connected subagents: the message's reference list stays plain.
  stubFetch((request) =>
    request.pathname === "/api/subagents/connections" ? jsonResponse({ connections: [] }) : undefined,
  );
});
afterEach(() => {
  vi.unstubAllGlobals();
});

/** Render, and let the message read the connected subagents before going on. */
async function renderUserMessage(
  text: string,
  onEditMessage?: (messageId: number, newContent: string) => void | boolean | Promise<void | boolean>,
) {
  const view = render(
    <ChatMessageList
      messages={[{ id: 1, role: "user", content: text, parentMessageId: null }]}
      isStreaming={false}
      onCopyAssistantMessage={async () => undefined}
      onRegenerateMessage={() => undefined}
      onEditMessage={onEditMessage}
    />,
  );
  await act(async () => undefined);
  return view;
}

describe("student message Markdown", () => {
  it("renders headings, lists and inline KaTeX", async () => {
    const { container } = await renderUserMessage(content);
    await waitFor(() => {
      expect(container.querySelector("h2")?.textContent).toContain("一、选择题");
      expect(container.querySelector("ol")).not.toBeNull();
      expect(container.querySelector(".katex")).not.toBeNull();
      expect(container.textContent).not.toContain("$");
    });
  });

  it("keeps the original source when editing", async () => {
    const onEdit = vi.fn(async () => undefined);
    await renderUserMessage(content, onEdit);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    expect(screen.getByRole("textbox")).toHaveValue(content);
  });

  it("keeps plain text as a zero-margin paragraph and treats HTML as text", async () => {
    const { container, rerender } = await renderUserMessage("A plain line.");
    const renderer = container.querySelector(".md-renderer");
    expect(renderer).not.toBeNull();
    expect(renderer?.parentElement).toHaveClass("chat-user-markdown");
    expect(container.querySelector(".md-renderer > p")).toHaveTextContent("A plain line.");
    await act(async () => {
      rerender(
        <ChatMessageList
          messages={[{ id: 1, role: "user", content: "<img src=x onerror=alert(1)>", parentMessageId: null }]}
          isStreaming={false}
          onCopyAssistantMessage={async () => undefined}
          onRegenerateMessage={() => undefined}
        />,
      );
    });
    await waitFor(() => expect(container.textContent).toContain("<img src=x onerror=alert(1)>"));
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("[onerror]")).toBeNull();
  });

  it("preserves single line breaks in student messages", async () => {
    const { container } = await renderUserMessage("第一行\n第二行");
    await waitFor(() => {
      const paragraph = container.querySelector(".md-renderer > p");
      expect(paragraph).not.toBeNull();
      expect(paragraph?.querySelector("br")).not.toBeNull();
      expect(paragraph?.textContent?.replace(/\s/g, "")).toBe("第一行第二行");
    });
  });
});
