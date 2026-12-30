// MIT-licensed project file (not derived from DeepTutor sources).
// Reader sidebar URL state and citation target opening.
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import AssistantResponse from "@/components/common/AssistantResponse";
import { ReaderTabProvider } from "@/context/ReaderTabContext";
import {
  CitationResolver,
  clearSidebarReaderState,
  decodeReaderBookId,
  encodeReaderBookId,
  readSidebarReaderState,
  writeSidebarReaderState,
} from "@/lib/reader";
import { ReaderHandlerProbe } from "@/tests/helpers/reader-sidebar";

beforeEach(() => {
  window.history.replaceState(null, "", "/chat?tab=notes");
});

describe("sidebar reader URL state", () => {
  it("round-trips the book, page, cited page and source without dropping other query keys", () => {
    writeSidebarReaderState({
      bookId: "kb1.book.page",
      pageId: "12",
      citedPageId: "9",
      source: "synth",
    });

    expect(window.location.search).toContain("readerBook=kb1.book.page");
    expect(window.location.search).toContain("readerPage=12");
    expect(window.location.search).toContain("readerCited=9");
    expect(window.location.search).toContain("readerSource=synth");
    expect(new URLSearchParams(window.location.search).get("tab")).toBe("notes");
    expect(new URLSearchParams(window.location.search).has("dt_workspace")).toBe(false);
    expect(readSidebarReaderState()).toEqual({
      bookId: "kb1.book.page",
      pageId: "12",
      citedPageId: "9",
      source: "synth",
    });

    clearSidebarReaderState();
    expect(readSidebarReaderState()).toBeNull();
    expect(window.location.search).toBe("?tab=notes");
  });
});

describe("citation targets", () => {
  it("maps the backend's RAG source row to a stable book and page", () => {
    const targets = CitationResolver.fromEvents([
      {
        type: "sources",
        stage: "responding",
        metadata: {
          sources: [
            { type: "web", url: "https://example.com", title: "Web result" },
            {
              type: "rag",
              kb_name: "math kb",
              document_id: "doc-synthetic-source",
              page: 12,
              file_name: "source.pdf",
            },
            {
              type: "rag",
              kb_name: "physics kb",
              document_id: "doc-physics-book",
              file_name: "book.pdf",
              page_index: 2,
            },
            {
              type: "rag",
              kb_name: "visual kb",
              document_id: "doc-visual-plate",
              file_name: "figures/plate.pdf",
              page: 7,
            },
          ],
        },
      },
    ] as never).bookTargets();

    expect(targets.has("1")).toBe(false);
    expect(targets.get("2")).toMatchObject({ pageId: "12", citedPageId: "12" });
    expect(targets.get("rag-2")?.bookId).toBe(
      encodeReaderBookId("math kb", "source.pdf", "doc-synthetic-source"),
    );
    expect(targets.get("src-3")).toMatchObject({ pageId: "3", citedPageId: "3" });
    expect(decodeReaderBookId(targets.get("3")!.bookId)).toEqual({
      kbName: "physics kb",
      documentKey: "book.pdf",
      documentId: "doc-physics-book",
    });
    expect(decodeReaderBookId(targets.get("4")!.bookId)).toEqual({
      kbName: "visual kb",
      documentKey: "figures/plate.pdf",
      documentId: "doc-visual-plate",
    });
  });

  it("opens the side reader from a knowledge-base citation marker", async () => {
    const open = vi.fn();
    render(
      <ReaderTabProvider>
        <ReaderHandlerProbe
          onReady={(controller) => controller.setOpenHandler(open)}
        />
        <AssistantResponse
          content={'A grounded claim [2](#references "citation").'}
          events={[
            {
              type: "sources",
              stage: "responding",
              metadata: {
                sources: [
                  { type: "web", url: "https://example.com", title: "Web" },
                  {
                    type: "rag",
                    kb_name: "math kb",
                    document_id: "doc-synthetic-source",
                    page: 12,
                    file_name: "source.pdf",
                  },
                ],
              },
            },
          ] as never}
        />
      </ReaderTabProvider>,
    );

    fireEvent.click(await screen.findByRole("link", { name: "2" }));
    expect(open).toHaveBeenCalledWith(
      expect.objectContaining({
      bookId: encodeReaderBookId("math kb", "source.pdf", "doc-synthetic-source"),
        pageId: "12",
        citedPageId: "12",
      }),
    );
  });

  it("opens the reader from a citation in a Chinese-named knowledge base", async () => {
    const open = vi.fn();
    render(
      <ReaderTabProvider>
        <ReaderHandlerProbe
          onReady={(controller) => controller.setOpenHandler(open)}
        />
        <AssistantResponse
          content={'A grounded claim [1](#references "citation").'}
          events={[
            {
              type: "sources",
              stage: "responding",
              metadata: {
                sources: [
                  {
                    type: "rag",
                    kb_name: "我的资料",
                    document_id: "doc-wrong-answers",
                    file_name: "题库/错题.pdf",
                    page: 3,
                  },
                ],
              },
            },
          ] as never}
        />
      </ReaderTabProvider>,
    );

    const bookId = encodeReaderBookId("我的资料", "题库/错题.pdf", "doc-wrong-answers");
    expect(decodeReaderBookId(bookId)).toEqual({
      kbName: "我的资料",
      documentKey: "题库/错题.pdf",
      documentId: "doc-wrong-answers",
    });

    fireEvent.click(await screen.findByRole("link", { name: "1" }));
    expect(open).toHaveBeenCalledWith(
      expect.objectContaining({
        bookId,
        pageId: "3",
        citedPageId: "3",
      }),
    );
  });
});

