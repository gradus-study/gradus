import { render } from "@testing-library/react";
import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

import { ChatMessageList } from "@/features/chat/messages";
import { initI18n } from "@/i18n/init";

initI18n("en");

describe("long transcript row visibility", () => {
  it("defines row containment with an intrinsic estimate", () => {
    const css = readFileSync(
      path.resolve(process.cwd(), "app/globals.css"),
      "utf8",
    );
    const rule = css.match(/\.dt-chat-row\s*\{[^}]*\}/)?.[0] ?? "";
    expect(rule).toContain("content-visibility: auto");
    expect(rule).toContain("contain-intrinsic-size: auto 180px");
  });

  it("virtualises settled rows but keeps the last row live", () => {
    const { container } = render(
      <ChatMessageList
        messages={[
          { id: 1, role: "user", content: "Question", parentMessageId: null },
          {
            id: 2,
            role: "assistant",
            content: "First reply",
            parentMessageId: 1,
          },
          { id: 3, role: "user", content: "Follow-up", parentMessageId: 2 },
          {
            id: 4,
            role: "assistant",
            content: "Second reply",
            parentMessageId: 3,
          },
        ]}
        isStreaming={false}
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />,
    );
    const rows = [...container.querySelectorAll<HTMLElement>("[data-chat-row]")];
    expect(rows).toHaveLength(4);
    expect(rows.slice(0, 3).map((row) => row.dataset.chatRow)).toEqual([
      "virtual",
      "virtual",
      "virtual",
    ]);
    expect(rows.slice(0, 3).every((row) => row.classList.contains("dt-chat-row"))).toBe(
      true,
    );
    expect(rows[3].dataset.chatRow).toBe("live");
    expect(rows[3].classList.contains("dt-chat-row")).toBe(false);
  });

  it("puts the turn anchor on the row for both roles", () => {
    const { container } = render(
      <ChatMessageList
        messages={[
          { id: 1, role: "user", content: "Question", parentMessageId: null },
          {
            id: 2,
            role: "assistant",
            content: "First reply",
            parentMessageId: 1,
          },
          { id: 3, role: "user", content: "Follow-up", parentMessageId: 2 },
          {
            id: 4,
            role: "assistant",
            content: "Second reply",
            parentMessageId: 3,
          },
        ]}
        isStreaming={false}
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />,
    );
    const rows = [...container.querySelectorAll<HTMLElement>("[data-chat-row]")];
    expect(rows.map((row) => row.dataset.turnKey)).toEqual([
      "m1",
      "m2",
      "m3",
      "m4",
    ]);
    // The inner bubbles are not anchors: a row skipped by content-visibility
    // still has its intrinsic layout box, while an unrendered child does not.
    expect(container.querySelector("[data-turn-key] [data-turn-bubble]")).not.toBe(
      null,
    );
    expect(container.querySelector("[data-turn-bubble][data-turn-key]")).toBeNull();
  });

  it("leaves synthesised quiz rows without a turn anchor", () => {
    const { container } = render(
      <ChatMessageList
        messages={[
          { id: 1, role: "user", content: "Quiz me", parentMessageId: null },
          {
            id: 2,
            role: "assistant",
            content: "Here you go.",
            parentMessageId: 1,
          },
          {
            id: 3,
            role: "user",
            content: "[Quiz Performance] 3/5 correct",
            parentMessageId: 2,
          },
          {
            id: 4,
            role: "assistant",
            content: "Review these.",
            parentMessageId: 3,
          },
        ]}
        isStreaming={false}
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />,
    );
    const anchors = [...container.querySelectorAll<HTMLElement>("[data-turn-key]")];
    expect(anchors.map((el) => el.dataset.turnKey)).toEqual(["m1", "m2", "m4"]);
  });

  it("keeps the streaming reply out of the virtualised set", () => {
    const { container } = render(
      <ChatMessageList
        messages={[
          { id: 1, role: "user", content: "Question", parentMessageId: null },
          {
            id: 2,
            role: "assistant",
            content: "Streaming reply",
            parentMessageId: 1,
          },
        ]}
        isStreaming
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />,
    );
    const rows = [...container.querySelectorAll<HTMLElement>("[data-chat-row]")];
    expect(rows.at(-1)?.dataset.chatRow).toBe("live");
    expect(rows.at(-1)?.classList.contains("dt-chat-row")).toBe(false);
  });

  it("marks the assistant bubble, not just its row, for the arrival flash", () => {
    const { container } = render(
      <ChatMessageList
        messages={[
          { id: 1, role: "user", content: "Question", parentMessageId: null },
          {
            id: 2,
            role: "assistant",
            content: "First reply",
            parentMessageId: 1,
          },
        ]}
        isStreaming={false}
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />,
    );

    const row = container.querySelector<HTMLElement>('[data-turn-key="m2"]');
    expect(row).not.toBeNull();
    const bubble = row?.querySelector<HTMLElement>("[data-turn-bubble]");
    expect(bubble).not.toBeNull();
    expect(bubble).not.toBe(row);
  });
});
