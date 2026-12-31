// MIT-licensed project file (not derived from DeepTutor sources).
// A tutoring (tm_mastery) answer's [n] opens the side reader.

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import AssistantResponse from "@/components/common/AssistantResponse";
import {
  ReaderTabProvider,
  useReaderTabOpener,
  type ReaderTabController,
} from "@/context/ReaderTabContext";
import { initI18n } from "@/i18n/init";
import { readerPageRoute } from "@/lib/learning-routes";
import { encodeReaderBookId, type ReaderTabTarget } from "@/lib/reader";

initI18n("zh");

function ControllerProbe({
  onReady,
}: {
  onReady: (controller: ReaderTabController) => void;
}) {
  const controller = useReaderTabOpener();
  useEffect(() => {
    if (controller) onReady(controller);
  }, [controller, onReady]);
  return null;
}

/** A TM answer as tm-service writes it: bare [n] in the text and a 参考与引用 list. */
const TM_ANSWER =
  "导数描述变化率 [1]。网页上也有说明 [2]。另一本书 [3]。\n\n" +
  "### 参考与引用\n" +
  "[1] Synthetic Calculus, p.12（知识库）\n" +
  "[2] example.com（网络）\n" +
  "[3] Synthetic Algebra, p.40（知识库）\n";

/**
 * The host `sources` event the tm_mastery adapter emits for that answer
 * (`deeptutor/adapters/tm_service/citation_sources.py`), numbered by tm.
 * Row 3 arrives before row 1 on purpose: `n`, not position, decides.
 */
function tmSourcesEvents() {
  return [
    { type: "session_meta", metadata: {} },
    {
      type: "sources",
      source: "tm_mastery",
      stage: "responding",
      turn_id: "turn-1",
      seq: 7,
      metadata: {
        sources: [
          {
            n: 3,
            type: "rag",
            title: "Synthetic Algebra",
            kb_name: "kb-a",
            document_id: "doc-synthetic-b",
            page: 40,
            chunk_id: "chunk-0101",
          },
          {
            n: 1,
            type: "rag",
            title: "Synthetic Calculus",
            kb_name: "kb-a",
            document_id: "doc-synthetic-a",
            page: 12,
            chunk_id: "chunk-0001",
            chunk_ids: ["chunk-0001", "chunk-0002"],
          },
          { n: 2, type: "web", title: "", url: "https://example.com/a" },
        ],
      },
    },
    { type: "done", metadata: {} },
  ] as never;
}

const calculus: ReaderTabTarget = {
  bookId: encodeReaderBookId("kb-a", "doc-synthetic-a", "doc-synthetic-a"),
  pageId: "12",
  citedPageId: "12",
  label: "Synthetic Calculus",
};

const algebra: ReaderTabTarget = {
  bookId: encodeReaderBookId("kb-a", "doc-synthetic-b", "doc-synthetic-b"),
  pageId: "40",
  citedPageId: "40",
  label: "Synthetic Algebra",
};

const originalScrollIntoView = Object.getOwnPropertyDescriptor(
  Element.prototype,
  "scrollIntoView",
);

beforeEach(() => {
  Object.defineProperty(Element.prototype, "scrollIntoView", {
    configurable: true,
    writable: true,
    value: vi.fn(),
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  if (originalScrollIntoView) {
    Object.defineProperty(
      Element.prototype,
      "scrollIntoView",
      originalScrollIntoView,
    );
  } else {
    delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
  }
});

function renderAnswer(events: never | undefined) {
  const open = vi.fn(() => true);
  const openWeb = vi.fn(() => true);
  render(
    <ReaderTabProvider>
      <ControllerProbe
        onReady={(controller) => {
          controller.setOpenHandler(open);
          controller.setWebOpenHandler(openWeb);
        }}
      />
      <AssistantResponse content={TM_ANSWER} events={events} />
    </ReaderTabProvider>,
  );
  return { open, openWeb };
}

function inTextMarker(n: string): HTMLElement {
  // The first link named [n] is the in-text marker; the reference list follows.
  const [marker] = screen.getAllByRole("link", { name: n });
  return marker;
}

describe("TM answer citations", () => {
  it("opens the reader at the page tm numbered, for every [n]", async () => {
    const { open, openWeb } = renderAnswer(tmSourcesEvents());
    await screen.findAllByRole("link", { name: "1" });

    expect(inTextMarker("1")).toHaveAttribute(
      "href",
      readerPageRoute(calculus.bookId, "12"),
    );
    fireEvent.click(inTextMarker("1"));
    expect(open).toHaveBeenLastCalledWith(calculus);

    fireEvent.click(inTextMarker("3"));
    expect(open).toHaveBeenLastCalledWith(algebra);

    fireEvent.click(inTextMarker("2"));
    expect(openWeb).toHaveBeenCalledWith("https://example.com/a");
    expect(open).toHaveBeenCalledTimes(2);
  });

  it("does not open a book for a row tm sent without a document_key", async () => {
    const { open } = renderAnswer([
      {
        type: "sources",
        source: "tm_mastery",
        stage: "responding",
        turn_id: "turn-1",
        seq: 3,
        metadata: {
          sources: [
            // As the adapter maps it: no `file_name`, which the resolver
            // would otherwise read as the book's document key.
            { n: 1, type: "rag", title: "Synthetic Calculus", kb_name: "kb-a", page: 12 },
          ],
        },
      },
    ] as never);
    await screen.findAllByRole("link", { name: "1" });
    expect(inTextMarker("1")).not.toHaveAttribute(
      "href",
      expect.stringContaining("reader"),
    );
    fireEvent.click(inTextMarker("1"));
    expect(open).not.toHaveBeenCalled();
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled();
  });

  it("keeps the reference-list fallback when tm sent no sources", async () => {
    const { open } = renderAnswer(
      [{ type: "session_meta", metadata: {} }, { type: "done", metadata: {} }] as never,
    );
    await screen.findAllByRole("link", { name: "1" });
    fireEvent.click(inTextMarker("1"));
    expect(open).not.toHaveBeenCalled();
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled();
  });
});
