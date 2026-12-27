// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ReaderTabProvider } from "@/context/ReaderTabContext";
import { ChatMessageList } from "@/features/chat/messages";
import { readerPageRoute } from "@/lib/learning-routes";
import { encodeReaderBookId } from "@/lib/reader";
import { ControllerProbe, clickAndKeepDefault } from "../helpers/citations";

describe("reference list reader action", () => {
  it("opens the side reader instead of navigating the conversation away", async () => {
    const bookId = encodeReaderBookId("我的资料", "题库/错题.pdf");
    const open = vi.fn(() => true);
    render(
      <ReaderTabProvider>
        <ControllerProbe
          onReady={(controller) => controller.setOpenHandler(open)}
        />
        <ChatMessageList
          messages={[
            {
              id: 1,
              role: "user",
              content: "Summarise this chapter",
              parentMessageId: null,
              requestSnapshot: {
                content: "Summarise this chapter",
                enabledTools: [],
                knowledgeBases: [],
                language: "en",
                bookReferences: [{ book_id: bookId, page_ids: ["2"] }],
              },
            },
          ]}
          isStreaming={false}
          onCopyAssistantMessage={async () => undefined}
          onRegenerateMessage={() => undefined}
        />
      </ReaderTabProvider>,
    );

    const link = await screen.findByRole("link", { name: "Open in reader" });
    expect(link).toHaveAttribute("href", readerPageRoute(bookId, "2"));

    fireEvent.click(link);
    expect(open).toHaveBeenCalledWith({
      bookId,
      pageId: "2",
      citedPageId: "2",
      label: "题库/错题.pdf",
    });
  });

  it("keeps the browser default for a modified click", async () => {
    const bookId = encodeReaderBookId("我的资料", "题库/错题.pdf");
    const open = vi.fn(() => true);
    render(
      <ReaderTabProvider>
        <ControllerProbe
          onReady={(controller) => controller.setOpenHandler(open)}
        />
        <ChatMessageList
          messages={[
            {
              id: 1,
              role: "user",
              content: "Summarise this chapter",
              parentMessageId: null,
              requestSnapshot: {
                content: "Summarise this chapter",
                enabledTools: [],
                knowledgeBases: [],
                language: "en",
                bookReferences: [{ book_id: bookId, page_ids: ["2"] }],
              },
            },
          ]}
          isStreaming={false}
          onCopyAssistantMessage={async () => undefined}
          onRegenerateMessage={() => undefined}
        />
      </ReaderTabProvider>,
    );

    const link = await screen.findByRole("link", { name: "Open in reader" });
    for (const init of [
      { ctrlKey: true },
      { metaKey: true },
      { shiftKey: true },
      { altKey: true },
      { button: 1 },
    ]) {
      expect(clickAndKeepDefault(link, init)).toBe(true);
    }
    expect(open).not.toHaveBeenCalled();
  });
});
