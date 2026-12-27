// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Gradus message actions: reply exports and the hover action row.
 */
// Reply naming and Markdown downloads.
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ReplyActions } from "@/features/ui-layout/tm/chat/ReplyActions";
import { replyMarkdown, replyTitle, type ReplyTurn } from "@/features/ui-layout/tm/chat/message-export";
import { initI18n } from "@/i18n/init";

vi.mock("@/components/Mermaid", async () => (await import("@/tests/helpers/tm-reply-support")).mermaidMock);
vi.mock("@/components/common/RichCodeBlock", async () => (await import("@/tests/helpers/tm-reply-support")).richCodeMock);

initI18n("en");

const turn: ReplyTurn = {
  question: "How does damping change overshoot?\nAsk with an example.",
  answer: "Less damping, more overshoot.",
  sessionId: "s1",
  messageId: 7,
};

describe("a reply taken out of the conversation", () => {
  it("is named by the first line of its question", () => {
    expect(replyTitle(turn, "Chat reply")).toBe("How does damping change overshoot?");
    expect(replyTitle({ ...turn, question: "  " }, "Chat reply")).toBe("Chat reply");
    expect(replyTitle({ ...turn, question: "x".repeat(200) }, "")).toHaveLength(80);
  });

  it("exports as Markdown with its question and answer, or the answer alone", () => {
    const at = new Date("2026-11-16T00:00:00Z");
    const both = replyMarkdown(turn, "T", at);
    expect(both).toContain("## User\n\nHow does damping change overshoot?");
    expect(both).toContain("## Assistant\n\nLess damping, more overshoot.");
    expect(replyMarkdown({ ...turn, question: "" }, "T", at)).not.toContain("## User");
  });
});

describe("export", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("downloads the question and reply as Markdown", async () => {
    const user = userEvent.setup();
    let capturedBlob: Blob | null = null;
    let capturedDownload = "";
    const createObjectURL = vi.spyOn(URL, "createObjectURL").mockImplementation((obj: Blob | MediaSource) => {
      capturedBlob = obj as Blob;
      return "blob:markdown-export";
    });
    const revokeObjectURL = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      capturedDownload = this.download;
    });

    render(<ReplyActions turn={turn} />);
    await user.click(screen.getByRole("button", { name: "Export" }));
    const menu = screen.getByRole("menu", { name: "Export" });
    expect(within(menu).getAllByRole("menuitem").map((item) => item.textContent)).toEqual(["Markdown", "PDF"]);
    await user.click(within(menu).getByRole("menuitem", { name: "Markdown" }));

    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(click).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:markdown-export");
    expect(capturedDownload).toMatch(/^How-does-damping-change-overshoot-\d{4}-\d{2}-\d{2}\.md$/);
    const markdown = await capturedBlob!.text();
    expect(markdown).toContain("# How does damping change overshoot?");
    expect(markdown).toContain(`## User\n\n${turn.question}`);
    expect(markdown).toContain(`## Assistant\n\n${turn.answer}`);
    expect(screen.queryByRole("menu", { name: "Export" })).toBeNull();
  });
});
