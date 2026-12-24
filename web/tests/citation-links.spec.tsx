// MIT-licensed project file (not derived from DeepTutor sources).

import {
  cleanup,
  createEvent,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import AssistantResponse from "@/components/common/AssistantResponse";
import {
  ReaderTabProvider,
  useReaderTabOpener,
  type ReaderTabController,
} from "@/context/ReaderTabContext";
import { ChatMessageList } from "@/features/chat/messages";
import { compactTracePreview } from "@/features/chat/trace/memory";
import { initI18n } from "@/i18n/init";
import { readerPageRoute } from "@/lib/learning-routes";
import {
  CitationNavigation,
  CitationResolver,
  encodeReaderBookId,
  type ReaderTabTarget,
} from "@/lib/reader";

initI18n("en");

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

function webSourcesEvent() {
  return [
    {
      type: "sources",
      stage: "responding",
      metadata: {
        sources: [
          {
            type: "web",
            url: "https://example.com/paper",
            title: "Web paper",
          },
        ],
      },
    },
  ] as never;
}

function bookSourcesEvent() {
  return [
    {
      type: "sources",
      stage: "responding",
      metadata: {
        sources: [
          {
            type: "rag",
            kb_name: "math kb",
            document_key: "unit/source.pdf",
            page: 12,
            file_name: "source.pdf",
          },
        ],
      },
    },
  ] as never;
}

function mixedSourcesEvent() {
  return [
    {
      type: "sources",
      stage: "responding",
      metadata: {
        sources: [
          { type: "web", url: "https://example.com/paper", title: "Web paper" },
          {
            type: "rag",
            kb_name: "math kb",
            document_key: "unit/source.pdf",
            page: 12,
            file_name: "source.pdf",
          },
        ],
      },
    },
  ] as never;
}

const bookTarget: ReaderTabTarget = {
  bookId: encodeReaderBookId("math kb", "unit/source.pdf"),
  pageId: "12",
  citedPageId: "12",
  label: "source.pdf",
};

/**
 * Clicks an anchor and reports whether the browser default survived. The
 * window listener runs after the renderer's handler and stops jsdom from
 * actually navigating, which would otherwise log a "not implemented" error.
 */
function clickAndKeepDefault(
  link: HTMLElement,
  init: MouseEventInit = {},
): boolean {
  let prevented = true;
  const stopNavigation = (event: Event) => {
    prevented = (event as MouseEvent).defaultPrevented;
    event.preventDefault();
  };
  window.addEventListener("click", stopNavigation);
  try {
    fireEvent(link, createEvent.click(link, init));
  } finally {
    window.removeEventListener("click", stopNavigation);
  }
  return !prevented;
}

const originalScrollIntoView = Object.getOwnPropertyDescriptor(
  Element.prototype,
  "scrollIntoView",
);

beforeEach(() => {
  // jsdom does not implement smooth scrolling.
  Object.defineProperty(Element.prototype, "scrollIntoView", {
    configurable: true,
    writable: true,
    value: vi.fn(),
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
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

describe("in-text citation links", () => {
  it("opens a web source in the side panel's web tab", async () => {
    const openWeb = vi.fn(() => true);
    render(
      <ReaderTabProvider>
        <ControllerProbe
          onReady={(controller) => controller.setWebOpenHandler(openWeb)}
        />
        <AssistantResponse
          content={'A grounded claim [1](#references "citation").'}
          events={webSourcesEvent()}
        />
      </ReaderTabProvider>,
    );

    const link = await screen.findByRole("link", { name: "1" });
    // The marker keeps a real destination so a modified click can open it in
    // the browser, outside the panel.
    expect(link).toHaveAttribute("href", "https://example.com/paper");
    expect(link).toHaveAttribute("target", "_blank");

    fireEvent.click(link);
    expect(openWeb).toHaveBeenCalledWith("https://example.com/paper");
  });

  it("emphasises the reference entry when no source can be opened", async () => {
    render(
      <AssistantResponse
        content={
          'A claim with no known source [1](#references "citation").\n\n' +
          "## References\n\n- [1] Unknown source\n"
        }
      />,
    );

    const link = await screen.findByRole("link", { name: "1" });
    fireEvent.click(link);

    const entry = document.querySelector(".citation-entry-emphasis");
    expect(entry).not.toBeNull();
    expect(entry?.textContent).toContain("[1] Unknown source");
    expect(Element.prototype.scrollIntoView).toHaveBeenCalledWith(
      expect.objectContaining({ block: "start" }),
    );
  });

  it("opens a book source in the side reader at the page its href names", async () => {
    const open = vi.fn(() => true);
    render(
      <ReaderTabProvider>
        <ControllerProbe
          onReady={(controller) => controller.setOpenHandler(open)}
        />
        <AssistantResponse
          content={'A grounded claim [1](#references "citation").'}
          events={bookSourcesEvent()}
        />
      </ReaderTabProvider>,
    );

    const link = await screen.findByRole("link", { name: "1" });
    // The link and the click share one resolution, so the browser destination
    // is exactly the page the panel opens.
    expect(link).toHaveAttribute(
      "href",
      readerPageRoute(bookTarget.bookId, "12"),
    );

    fireEvent.click(link);
    expect(open).toHaveBeenCalledWith(bookTarget);
  });

  it("resolves each number in a mixed web and book message", async () => {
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
        <AssistantResponse
          content={
            'A web claim [1](#references "citation") and a book claim ' +
            '[2](#references "citation").'
          }
          events={mixedSourcesEvent()}
        />
      </ReaderTabProvider>,
    );

    const web = await screen.findByRole("link", { name: "1" });
    const book = await screen.findByRole("link", { name: "2" });
    expect(web).toHaveAttribute("href", "https://example.com/paper");
    expect(book).toHaveAttribute(
      "href",
      readerPageRoute(bookTarget.bookId, "12"),
    );

    fireEvent.click(web);
    expect(openWeb).toHaveBeenCalledWith("https://example.com/paper");
    expect(open).not.toHaveBeenCalled();

    fireEvent.click(book);
    expect(open).toHaveBeenCalledWith(bookTarget);
    expect(openWeb).toHaveBeenCalledTimes(1);
  });

  it("retargets a marker when sources arrive after the first render", async () => {
    const open = vi.fn(() => true);
    const content = 'A grounded claim [1](#references "citation").';
    const view = (events?: unknown[]) => (
      <ReaderTabProvider>
        <ControllerProbe
          onReady={(controller) => controller.setOpenHandler(open)}
        />
        <AssistantResponse content={content} events={events as never} />
      </ReaderTabProvider>
    );

    const { rerender } = render(view());
    // The first paint has no `sources` event yet: the marker is still the
    // reference-list anchor the answer wrote.
    expect(await screen.findByRole("link", { name: "1" })).toHaveAttribute(
      "href",
      "#references",
    );

    rerender(view(bookSourcesEvent()));
    const link = screen.getByRole("link", { name: "1" });
    await waitFor(() =>
      expect(link).toHaveAttribute(
        "href",
        readerPageRoute(bookTarget.bookId, "12"),
      ),
    );
    // The click goes through the current resolver, not the one the first
    // render's component map closed over.
    fireEvent.click(link);
    expect(open).toHaveBeenCalledWith(bookTarget);
  });

  it("retargets a rich-rendered marker when its sources land later", async () => {
    const content =
      'A grounded claim $x^2$ [1](#references "citation").';
    const view = (events?: unknown[]) => (
      <AssistantResponse content={content} events={events as never} />
    );

    const { rerender } = render(view());
    expect(await screen.findByRole("link", { name: "1" })).toHaveAttribute(
      "href",
      "#references",
    );

    rerender(view(bookSourcesEvent()));
    await waitFor(() =>
      expect(screen.getByRole("link", { name: "1" })).toHaveAttribute(
        "href",
        readerPageRoute(bookTarget.bookId, "12"),
      ),
    );
  });

  it("resolves markers from a reopened message whose preview kept only sources", async () => {
    // A history row arrives as the server's collapsed preview: the answer's
    // own text streams were dropped, and only the resolver's rows survive.
    // The markers must still land without expanding the trace.
    const events = [
      {
        type: "content",
        source: "chat",
        stage: "responding",
        content: "A book claim [1](#references) and a web claim [2](#references).",
        metadata: {},
        seq: 1,
        timestamp: 1,
      },
      {
        type: "sources",
        source: "chat",
        stage: "responding",
        content: "",
        metadata: {
          sources: [
            {
              n: 1,
              type: "rag",
              kb_name: "math kb",
              document_key: "unit/source.pdf",
              page: 12,
              file_name: "source.pdf",
            },
            { n: 2, type: "web", url: "https://example.com/paper" },
          ],
        },
        seq: 2,
        timestamp: 2,
      },
      {
        type: "done",
        source: "chat",
        stage: "",
        content: "",
        metadata: { status: "completed" },
        seq: 3,
        timestamp: 3,
      },
    ] as never;
    const preview = compactTracePreview(events);
    // The preview really is collapsed: the text event is gone, the rows are
    // not.
    expect(preview.events.map((event) => event.type)).toEqual([
      "done",
      "sources",
    ]);

    render(
      <ChatMessageList
        messages={[
          {
            id: 1,
            role: "assistant",
            content:
              'A book claim [1](#references "citation") and a web claim ' +
              '[2](#references "citation").',
            parentMessageId: null,
            events: preview.events,
          },
        ]}
        isStreaming={false}
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />,
    );

    const book = await screen.findByRole("link", { name: "1" });
    const web = await screen.findByRole("link", { name: "2" });
    expect(book).toHaveAttribute(
      "href",
      readerPageRoute(bookTarget.bookId, "12"),
    );
    expect(web).toHaveAttribute("href", "https://example.com/paper");
  });

  it("keeps the browser default for modified clicks and middle click", async () => {
    const openWeb = vi.fn(() => true);
    render(
      <ReaderTabProvider>
        <ControllerProbe
          onReady={(controller) => controller.setWebOpenHandler(openWeb)}
        />
        <AssistantResponse
          content={'A grounded claim [1](#references "citation").'}
          events={webSourcesEvent()}
        />
      </ReaderTabProvider>,
    );

    const link = await screen.findByRole("link", { name: "1" });
    for (const init of [
      { ctrlKey: true },
      { metaKey: true },
      { shiftKey: true },
    ]) {
      const event = createEvent.click(link, init);
      fireEvent(link, event);
      expect(event.defaultPrevented).toBe(false);
    }
    // A browser reports the middle button as `auxclick`; it never fires
    // `click` for button 1, so the guard has to live on that event too.
    const middle = new MouseEvent("auxclick", {
      bubbles: true,
      cancelable: true,
      button: 1,
    });
    fireEvent(link, middle);
    expect(middle.defaultPrevented).toBe(false);
    expect(Element.prototype.scrollIntoView).not.toHaveBeenCalled();
    expect(openWeb).not.toHaveBeenCalled();
  });

  it("keeps the browser default when the web handler declines", async () => {
    const openWeb = vi.fn(() => false);
    render(
      <ReaderTabProvider>
        <ControllerProbe
          onReady={(controller) => controller.setWebOpenHandler(openWeb)}
        />
        <AssistantResponse
          content={'A grounded claim [1](#references "citation").'}
          events={webSourcesEvent()}
        />
      </ReaderTabProvider>,
    );

    const link = await screen.findByRole("link", { name: "1" });
    const event = createEvent.click(link);
    fireEvent(link, event);

    expect(openWeb).toHaveBeenCalledWith("https://example.com/paper");
    expect(event.defaultPrevented).toBe(false);
  });

  it("keeps the browser default when the reader handler declines", async () => {
    const open = vi.fn(() => false);
    render(
      <ReaderTabProvider>
        <ControllerProbe
          onReady={(controller) => controller.setOpenHandler(open)}
        />
        <AssistantResponse
          content={'A grounded claim [1](#references "citation").'}
          events={bookSourcesEvent()}
        />
      </ReaderTabProvider>,
    );

    const link = await screen.findByRole("link", { name: "1" });
    expect(link).toHaveAttribute(
      "href",
      readerPageRoute(bookTarget.bookId, "12"),
    );
    // The panel declined the target, so the marker's own full reader route is
    // what the browser follows.
    expect(clickAndKeepDefault(link)).toBe(true);
    expect(open).toHaveBeenCalledWith(bookTarget);
  });

  it("opens the full-page reader when no side reader is mounted", async () => {
    render(
      <AssistantResponse
        content={'A grounded claim [1](#references "citation").'}
        events={bookSourcesEvent()}
      />,
    );

    const link = await screen.findByRole("link", { name: "1" });
    expect(link).toHaveAttribute(
      "href",
      readerPageRoute(bookTarget.bookId, "12"),
    );
    // With no panel to intercept the click the marker is a plain reader link,
    // so the browser's own navigation is the full-page reader.
    expect(clickAndKeepDefault(link)).toBe(true);
  });

  it("keeps the browser default for a web source without a web handler", async () => {
    render(
      <ReaderTabProvider>
        <ControllerProbe
          onReady={(controller) => controller.setOpenHandler(vi.fn())}
        />
        <AssistantResponse
          content={'A grounded claim [1](#references "citation").'}
          events={webSourcesEvent()}
        />
      </ReaderTabProvider>,
    );

    const link = await screen.findByRole("link", { name: "1" });
    expect(link).toHaveAttribute("href", "https://example.com/paper");
    expect(link).toHaveAttribute("target", "_blank");
    expect(clickAndKeepDefault(link)).toBe(true);
  });

  it("lands on the chunk anchor inside a merged reference entry", async () => {
    // Merged entries for one book page keep one `#ref-cit-…` anchor per
    // chunk; the marker names the chunk, so that line is what scrolls in.
    const scrolled: Element[] = [];
    Element.prototype.scrollIntoView = vi.fn(function (this: Element) {
      scrolled.push(this);
    }) as unknown as typeof Element.prototype.scrollIntoView;

    render(
      <AssistantResponse
        content={
          'A claim [1](#ref-cit-1-01 "citation").\n\n## References\n\n' +
          '<ul><li>[1] Book title<ul><li id="ref-cit-1-01">Chunk one</li></ul></li></ul>\n'
        }
      />,
    );
    const link = await screen.findByRole("link", { name: "1" });
    expect(link).toHaveAttribute("href", "#ref-cit-1-01");
    // The rich renderer parses raw HTML after its own plugin chunk loads, so
    // wait for the anchor the answer wrote before clicking the marker.
    const anchor = await waitFor(() => {
      const element = document.getElementById("ref-cit-1-01");
      expect(element).not.toBeNull();
      return element as HTMLElement;
    });
    expect(anchor.textContent).toContain("Chunk one");

    fireEvent.click(link);
    expect(scrolled).toHaveLength(1);
    expect(scrolled[0].id).toBe("ref-cit-1-01");
    // The numbered entry still flashes, so the reader can see which source
    // the cited chunk belongs to.
    expect(document.querySelector(".citation-entry-emphasis")?.id).toBe(
      "ref-cit-1-01",
    );
  });
});

describe("sources events", () => {
  function sourcesEvent(rows: unknown[]) {
    return {
      type: "sources",
      stage: "responding",
      metadata: { sources: rows },
    };
  }

  it("resolves two tools' local [1] markers through their turn-global n", () => {
    // Each tool's text counted from one, so both calls wrote a local `[1]`.
    // The turn ledger rewrote them in listing order and put the same number
    // on the row, which is what the answer cites.
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([
        {
          n: 1,
          type: "rag",
          kb_name: "math kb",
          document_key: "unit/source.pdf",
          page: 12,
          file_name: "source.pdf",
        },
      ]),
      sourcesEvent([
        {
          n: 2,
          type: "web",
          url: "https://example.com/paper",
          title: "Web paper",
        },
      ]),
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "web",
      href: "https://example.com/paper",
    });
  });

  it("resolves a legacy turn's markers against its final aggregated event", () => {
    // Turns recorded before the ledger carry no `n` on any row. Each event
    // numbered its own rows from one and the last complete list replaced the
    // earlier numbering, so the seed's [A, B] is superseded by the final
    // [A, B, C]: marker [3] names C, not the seed's first row.
    const rowA = { type: "web", url: "https://first.example/a", title: "A" };
    const rowB = { type: "web", url: "https://first.example/b", title: "B" };
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([rowA, rowB]),
      sourcesEvent([
        rowA,
        rowB,
        {
          type: "rag",
          kb_name: "math kb",
          document_key: "unit/source.pdf",
          page: 12,
          file_name: "source.pdf",
        },
      ]),
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "web",
      href: "https://first.example/a",
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "web",
      href: "https://first.example/b",
    });
    expect(resolver.resolve("3")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
  });

  it("never slides a legacy marker onto the page of a dropped row", () => {
    // A legacy marker names a position in the reference list. Dropping only
    // the over-long middle row would put the third row at position two, so
    // marker [2] would open the wrong book page. The preview drops the whole
    // legacy group and lets the markers fall back.
    const oversized = `https://example.com/${"b".repeat(5_000)}`;
    const preview = compactTracePreview([
      sourcesEvent([
        { type: "web", url: "https://example.com/first", title: "first" },
        { type: "web", url: oversized, title: "middle" },
        {
          type: "rag",
          kb_name: "math kb",
          document_key: "unit/source.pdf",
          page: 12,
          file_name: "source.pdf",
        },
      ]),
      { type: "done", stage: "", metadata: { status: "completed" } },
    ] as never);

    expect(preview.truncated).toBe(true);
    const resolver = CitationResolver.fromEvents(preview.events);
    expect(resolver.resolve("2")).toBeNull();
    expect(resolver.resolve("3")).toBeNull();
  });

  it("rejects a boolean n instead of reading it as number one", () => {
    // Python rejects booleans; `Number(true)` is 1 in JavaScript. Accepting
    // it made the boolean row claim the number the real `n: 1` row owns, so
    // that row vanished and the boolean row resolved in its place.
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([
        {
          n: true,
          type: "web",
          url: "https://example.com/bool",
          title: "bool",
        },
        { n: 1, type: "web", url: "https://example.com/one", title: "one" },
      ]),
    ] as never);

    // The boolean row is legacy: the numbered row owns one and the boolean
    // row follows at the next free position, as Python numbers them.
    expect(resolver.resolve("1")).toEqual({
      kind: "web",
      href: "https://example.com/one",
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "web",
      href: "https://example.com/bool",
    });
  });

  it("never lets an unnumbered row take a number a numbered row claims", () => {
    // A mixed turn: legacy rows arrive first without `n`, then the ledger's
    // rows claim one and two. The legacy rows fall back to positions three
    // and four instead of shadowing the numbered rows.
    const legacyRow = (page: number) => ({
      type: "rag",
      kb_name: "math kb",
      document_key: "unit/source.pdf",
      page,
      file_name: "source.pdf",
    });
    const numberedRow = (n: number, page: number) => ({
      ...legacyRow(page),
      n,
    });
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([legacyRow(12), legacyRow(13)]),
      sourcesEvent([numberedRow(1, 20), numberedRow(2, 21)]),
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "20"),
      target: { ...bookTarget, pageId: "20", citedPageId: "20" },
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "21"),
      target: { ...bookTarget, pageId: "21", citedPageId: "21" },
    });
    expect(resolver.resolve("3")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(resolver.resolve("4")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "13"),
      target: { ...bookTarget, pageId: "13", citedPageId: "13" },
    });
  });

  it("numbers disjoint legacy events in emission order", () => {
    // The KB seed event and the loop's tool event carry disjoint rows. A
    // marker is a position in their concatenation, so [1] is the seed's
    // first row and [2] is the tool's first, not the last event's row one.
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([
        { type: "web", url: "https://first.example/a", title: "A" },
        { type: "web", url: "https://first.example/b", title: "B" },
      ]),
      sourcesEvent([
        {
          type: "rag",
          kb_name: "math kb",
          document_key: "unit/source.pdf",
          page: 12,
          file_name: "source.pdf",
        },
      ]),
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "web",
      href: "https://first.example/a",
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "web",
      href: "https://first.example/b",
    });
    expect(resolver.resolve("3")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(resolver.resolve("4")).toBeNull();
  });

  it("gives the KB seed and the loop's tool sources separate numbers", () => {
    // Shapes taken from the two emitters. The seed
    // (`deeptutor/agents/loop/pipeline.py`, `_retrieve_kb_seed_block`) forwards
    // rows from the `rag` tool's `_rag_sources`; the loop
    // (`deeptutor/agents/loop/agent_loop.py`, the final `stream.sources`)
    // emits `state.sources`, the tools it dispatched itself. The ledger
    // numbers the two events as one list, seed first, and the same number
    // rides on each row as `n`.
    const seedRow = (n: number, page: number) => ({
      n,
      type: "rag",
      kb_name: "math kb",
      file_name: "source.pdf",
      document_key: "unit/source.pdf",
      title: "unit/source.pdf",
      content: `seeded passage on page ${page}`,
      source: "unit/source.pdf",
      page,
      chunk_id: `seed-${page}`,
      score: 0.9,
    });
    const toolRow = (n: number, page: number) => ({
      n,
      type: "rag",
      kb_name: "math kb",
      file_name: "source.pdf",
      document_key: "unit/source.pdf",
      title: "unit/source.pdf",
      content: `retrieved passage on page ${page}`,
      source: "unit/source.pdf",
      page,
      chunk_id: `tool-${page}`,
      score: 0.8,
    });
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([seedRow(1, 12), seedRow(2, 13)]),
      sourcesEvent([
        {
          n: 3,
          type: "web",
          url: "https://example.com/paper",
          title: "Web paper",
        },
        toolRow(4, 20),
      ]),
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "13"),
      target: { ...bookTarget, pageId: "13", citedPageId: "13" },
    });
    expect(resolver.resolve("3")).toEqual({
      kind: "web",
      href: "https://example.com/paper",
    });
    expect(resolver.resolve("4")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "20"),
      target: { ...bookTarget, pageId: "20", citedPageId: "20" },
    });
  });

  it("numbers a recorded legacy turn in emission order", () => {
    // A legacy turn's `sources` events in `seq` order: the KB seed first
    // (`deeptutor/agents/loop/pipeline.py:1552-1583`), then the loop's
    // aggregated `state.sources` at the end
    // (`deeptutor/agents/loop/agent_loop.py:275-281`). The emitted rows carry
    // no `n`, so the markers name positions in the concatenation: the seed's
    // two rows first, then the web row and the tool's new page. The seed's
    // page-12 row repeated by the final event keeps its first position.
    const seedChunk = {
      type: "rag",
      kb_name: "math kb",
      document_key: "unit/source.pdf",
      file_name: "source.pdf",
      page: 12,
      chunk_id: "unit/source.pdf:12:3",
      score: 0.91,
      content: "the seed's passage on page twelve",
    };
    const seedNeighbour = {
      ...seedChunk,
      page: 13,
      chunk_id: "unit/source.pdf:13:1",
      content: "the seed's passage on page thirteen",
    };
    const webRow = {
      type: "web",
      url: "https://example.com/paper",
      title: "Web paper",
    };
    const toolChunk = {
      ...seedChunk,
      page: 14,
      chunk_id: "unit/source.pdf:14:2",
      content: "a later rag call's passage",
    };
    const event = (seq: number, type: string, metadata: unknown = {}) => ({
      type,
      seq,
      turn_id: "turn-1",
      metadata,
    });

    const resolver = CitationResolver.fromEvents([
      event(1, "tool_call", { tool: "rag" }),
      // The seed event: one `rag` call per attached KB, rows in that order.
      event(2, "sources", { sources: [seedChunk, seedNeighbour] }),
      event(3, "tool_result", { tool: "search_material" }),
      event(4, "tool_result", { tool: "web_search" }),
      event(5, "tool_result", { tool: "rag" }),
      event(6, "content", { trace_kind: "llm_output" }),
      // `state.sources`: web_search's row, the chunk the rag call read again,
      // then its new passage — in dispatch order.
      event(7, "sources", { sources: [webRow, seedChunk, toolChunk] }),
      event(8, "done"),
    ] as never);

    // The seed event is the first half of the reference list, and the final
    // event appends only rows the seed did not carry.
    expect(resolver.resolve("1")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "13"),
      target: { ...bookTarget, pageId: "13", citedPageId: "13" },
    });
    expect(resolver.resolve("3")).toEqual({
      kind: "web",
      href: "https://example.com/paper",
    });
    expect(resolver.resolve("4")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "14"),
      target: { ...bookTarget, pageId: "14", citedPageId: "14" },
    });
    expect(resolver.resolve("5")).toBeNull();
  });

  it("keeps the seed rows when a legacy tool event is disjoint", () => {
    // A TypeScript-native turn emits no `n`: the KB seed event carries the
    // rows the model read before the loop, and the loop's final event carries
    // only the tools it dispatched. The answer's [1] and [2] name the seed's
    // rows; the tool's row follows as [3].
    const seedChunk = (page: number) => ({
      type: "rag",
      kb_name: "math kb",
      file_name: "source.pdf",
      document_key: "unit/source.pdf",
      title: "unit/source.pdf",
      content: `seeded passage on page ${page}`,
      source: "unit/source.pdf",
      page,
      chunk_id: `unit/source.pdf:${page}:1`,
      score: 0.9,
    });
    const toolChunk = {
      type: "rag",
      kb_name: "math kb",
      file_name: "source.pdf",
      document_key: "unit/source.pdf",
      title: "unit/source.pdf",
      content: "a later rag call's passage",
      source: "unit/source.pdf",
      page: 20,
      chunk_id: "unit/source.pdf:20:2",
      score: 0.8,
    };
    const events = [
      {
        type: "sources",
        seq: 2,
        turn_id: "turn-1",
        metadata: { sources: [seedChunk(12), seedChunk(13)] },
      },
      {
        type: "sources",
        seq: 7,
        turn_id: "turn-1",
        // The same seed chunk retrieved again: a re-read keeps its chunk id
        // while its score changes, so it is the same position, not a new one.
        metadata: {
          sources: [{ ...seedChunk(12), score: 0.4 }, toolChunk],
        },
      },
    ] as never;

    const resolver = CitationResolver.fromEvents(events);
    expect(resolver.resolve("1")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "13"),
      target: { ...bookTarget, pageId: "13", citedPageId: "13" },
    });
    expect(resolver.resolve("3")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "20"),
      target: { ...bookTarget, pageId: "20", citedPageId: "20" },
    });

    // The settled preview must keep both events' rows, or a reopened answer
    // resolves [1] and [2] against a list that starts at the tool's row.
    const preview = compactTracePreview([
      ...events,
      { type: "done", seq: 8, turn_id: "turn-1", metadata: {} },
    ] as never);
    expect(preview.truncated).toBe(false);
    const previewResolver = CitationResolver.fromEvents(preview.events);
    for (const key of ["1", "2", "3"]) {
      expect(previewResolver.resolve(key)).toEqual(resolver.resolve(key));
    }
  });

  it("drops an event the stream delivered twice", () => {
    // The chat reducer rejects a re-delivered frame by `turn_id` + `seq`
    // (`web/features/chat/ChatStateAdapter.tsx:830-842`); the resolver keeps
    // the same rule so its numbering also survives a hand-built events array.
    // The re-delivered seed frame arrives after the later event; its row is
    // the same position, not a third one.
    const seedA = {
      type: "web",
      url: "https://first.example/a",
      title: "A",
    };
    const seedB = {
      type: "web",
      url: "https://first.example/b",
      title: "B",
    };
    const seedEvent = {
      type: "sources",
      seq: 2,
      turn_id: "turn-1",
      metadata: { sources: [seedA] },
    };
    const resolver = CitationResolver.fromEvents([
      seedEvent,
      {
        type: "sources",
        seq: 7,
        turn_id: "turn-1",
        metadata: { sources: [seedB] },
      },
      seedEvent,
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "web",
      href: "https://first.example/a",
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "web",
      href: "https://first.example/b",
    });
    expect(resolver.resolve("3")).toBeNull();
  });

  it("ignores a final event that repeats earlier rows with the same n", () => {
    // A later aggregate can re-list rows the earlier events carried. The
    // ledger's number is the row's identity, so the repeat adds no entry and
    // every marker still names the same source.
    const book = (n: number, page: number) => ({
      n,
      type: "rag",
      kb_name: "math kb",
      document_key: "unit/source.pdf",
      page,
      file_name: "source.pdf",
    });
    const web = {
      n: 3,
      type: "web",
      url: "https://example.com/paper",
      title: "Web paper",
    };
    const events = [
      sourcesEvent([book(1, 12), book(2, 13)]),
      sourcesEvent([web]),
    ];
    const withoutRepeat = CitationResolver.fromEvents(events as never);
    const withRepeat = CitationResolver.fromEvents([
      ...events,
      sourcesEvent([book(1, 12), book(2, 13), web]),
    ] as never);

    for (const key of ["1", "2", "3", "4", "5"]) {
      expect(withRepeat.resolve(key)).toEqual(withoutRepeat.resolve(key));
    }
    expect(withRepeat.resolve("1")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(withRepeat.resolve("3")).toEqual({
      kind: "web",
      href: "https://example.com/paper",
    });
    expect(withRepeat.resolve("4")).toBeNull();
  });

  it("keeps the legacy numbering when the last event repeats the whole list", () => {
    // Before turn-global numbering every event was numbered from one and the
    // later, complete list replaced the earlier numbering
    // (origin/dev:web/lib/reader/citation-targets.ts, `citationTargetsFromEvents`).
    // A final aggregate that repeats every earlier row still resolves to
    // those entries.
    const rows = [
      {
        type: "rag",
        kb_name: "math kb",
        document_key: "unit/source.pdf",
        page: 12,
        file_name: "source.pdf",
      },
      { type: "web", url: "https://example.com/paper", title: "Web paper" },
      {
        type: "rag",
        kb_name: "math kb",
        document_key: "unit/source.pdf",
        page: 13,
        file_name: "source.pdf",
      },
    ];
    const once = CitationResolver.fromEvents([sourcesEvent(rows)] as never);
    const repeated = CitationResolver.fromEvents([
      sourcesEvent(rows),
      sourcesEvent(rows),
    ] as never);

    for (const key of ["1", "2", "3"]) {
      expect(repeated.resolve(key)).toEqual(once.resolve(key));
    }
    expect(repeated.resolve("1")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(repeated.resolve("2")).toEqual({
      kind: "web",
      href: "https://example.com/paper",
    });
    expect(repeated.resolve("3")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "13"),
      target: { ...bookTarget, pageId: "13", citedPageId: "13" },
    });
  });

  it("numbers two chunks on one page without collapsing them", () => {
    // `tm_fts` emits one row per chunk, not per page: both rows below name
    // page 12 and have no chunk id, so they hold numbers one and two and the
    // web row lands on three.
    const chunk = (blockId: string) => ({
      type: "rag",
      kb_name: "math kb",
      document_key: "unit/source.pdf",
      page: 12,
      file_name: "source.pdf",
      block_ids: [blockId],
      snippet: `passage from ${blockId}`,
    });
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([
        chunk("block-1"),
        chunk("block-2"),
        { type: "web", url: "https://example.com/paper", title: "Web paper" },
      ]),
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(resolver.resolve("3")).toEqual({
      kind: "web",
      href: "https://example.com/paper",
    });
    expect(resolver.resolve("4")).toBeNull();
  });

  it("resolves every prefix the display layer accepts", () => {
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([
        {
          type: "rag",
          kb_name: "math kb",
          document_key: "unit/source.pdf",
          page: 12,
          file_name: "source.pdf",
        },
        { type: "web", url: "https://example.com/paper", title: "Web paper" },
      ]),
    ] as never);

    const book = {
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    };
    const web = { kind: "web", href: "https://example.com/paper" };
    for (const key of ["1", "src-1", "rag-1", "code-1"]) {
      expect(resolver.resolve(key)).toEqual(book);
    }
    for (const key of ["2", "src-2", "web-2", "code-2"]) {
      expect(resolver.resolve(key)).toEqual(web);
    }
  });

  it("keeps the earlier rows when a later event is empty", () => {
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([
        { type: "web", url: "https://first.example/a", title: "A" },
      ]),
      sourcesEvent([]),
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "web",
      href: "https://first.example/a",
    });
  });
});

describe("citation marker forms", () => {
  it("emphasises the entry every numbered marker form names", async () => {
    // The display layer accepts a bare number or a `web-`/`rag-`/`code-`/`src-`
    // prefix (`web/lib/markdown-display.ts:383`). All five spellings name the
    // same numbered entry, so all five flash entry 3.
    for (const marker of ["3", "web-3", "rag-3", "src-3", "code-3"]) {
      const view = render(
        <AssistantResponse
          content={
            `A claim [${marker}](#references "citation").\n\n` +
            "## References\n\n- [3] Third source\n"
          }
        />,
      );
      const link = await screen.findByRole("link", {
        name: marker.replace("-", ""),
      });
      fireEvent.click(link);
      expect(
        document.querySelector(".citation-entry-emphasis")?.textContent,
      ).toContain("[3] Third source");
      view.unmount();
    }
  });

  it("never reads a research marker as a numbered entry", async () => {
    // `CIT-…`/`PLAN-…` write their own `ref-cit-…` anchor
    // (`deeptutor/agents/research/pipeline.py:1422-1458`); they are not
    // reference-entry numbers, so an answer that also has a `[1]` entry must
    // not flash it.
    render(
      <AssistantResponse
        content={
          'Copied evidence [CIT-1-01](#references "citation") and a numbered ' +
          'claim [1](#references "citation").\n\n## References\n\n' +
          "- [1] First source\n"
        }
      />,
    );

    const research = await screen.findByRole("link", { name: "CIT-1-01" });
    fireEvent.click(research);
    expect(document.querySelector(".citation-entry-emphasis")).toBeNull();

    const numbered = screen.getByRole("link", { name: "1" });
    fireEvent.click(numbered);
    expect(
      document.querySelector(".citation-entry-emphasis")?.textContent,
    ).toContain("[1] First source");
  });

  it("finds entries written as paragraphs, table rows and definitions", async () => {
    // Most reference lists are markdown, but the renderer also passes raw
    // HTML through. Any block that starts with `[N]` is an entry, whatever
    // its tag.
    const shapes = [
      { tag: "p", html: "<p>[1] Paragraph source</p>" },
      {
        tag: "tr",
        html: "<table><tbody><tr><td>[1] Table row source</td></tr></tbody></table>",
      },
      { tag: "dd", html: "<dl><dd>[1] Definition source</dd></dl>" },
    ];
    for (const { tag, html } of shapes) {
      const view = render(
        <AssistantResponse
          content={
            'A claim [1](#references "citation").\n\n## References\n\n' +
            `${html}\n`
          }
        />,
      );
      const link = await screen.findByRole("link", { name: "1" });
      const entry = await waitFor(() => {
        const element = Array.from(
          document.querySelectorAll<HTMLElement>(tag),
        ).find((candidate) =>
          (candidate.textContent || "").trim().startsWith("[1]"),
        );
        expect(element).toBeDefined();
        return element as HTMLElement;
      });

      fireEvent.click(link);
      expect(document.querySelector(".citation-entry-emphasis")).toBe(entry);
      view.unmount();
    }
  });

  it("does not read a longer entry number as the marker itself", async () => {
    // `[1]` must stop at its own entry: a long entry 1 title must not lose to
    // the shortest block starting with `[1]`, and `[10]`/`[11]` are their own
    // entries rather than `[1]` matches.
    const expectations = [
      [
        "1",
        "[1] A first source with a considerably longer title than the tenth",
      ],
      ["10", "[10] Tenth source"],
      ["11", "[11] Eleventh source"],
    ] as const;
    for (const [name, text] of expectations) {
      const view = render(
        <AssistantResponse
          content={
            `Claims [${name}](#references "citation").\n\n` +
            "## References\n\n" +
            "- [1] A first source with a considerably longer title than the tenth\n" +
            "- [2] Second source\n" +
            "- [10] Tenth source\n" +
            "- [11] Eleventh source\n"
          }
        />,
      );
      fireEvent.click(await screen.findByRole("link", { name }));
      const emphasised = document.querySelector(".citation-entry-emphasis");
      expect(emphasised?.textContent).toBe(text);
      view.unmount();
    }
  });

  it("keeps a middle click away from the entry jump", async () => {
    render(
      <AssistantResponse
        content={
          'A claim [3](#references "citation").\n\n## References\n\n' +
          "- [3] Third source\n"
        }
      />,
    );
    const link = await screen.findByRole("link", { name: "3" });

    const middle = new MouseEvent("auxclick", {
      bubbles: true,
      cancelable: true,
      button: 1,
    });
    fireEvent(link, middle);
    expect(middle.defaultPrevented).toBe(false);
    expect(document.querySelector(".citation-entry-emphasis")).toBeNull();

    // The same handler still jumps for a plain click, so the middle button
    // was skipped by the guard rather than by a dead listener.
    fireEvent.click(link);
    expect(
      document.querySelector(".citation-entry-emphasis")?.textContent,
    ).toContain("[3] Third source");
  });
});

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

describe("narrow-screen reader destination", () => {
  const target: ReaderTabTarget = {
    bookId: "kb1.book.page",
    pageId: "12",
    citedPageId: "9",
    source: "synth",
  };

  it("uses the full-screen route on a phone", () => {
    const navigate = vi.fn();
    const beside = vi.fn();
    CitationNavigation.openReader(target, {
      narrow: true,
      openBesideConversation: beside,
      navigate,
    });

    expect(beside).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith(
      readerPageRoute(target.bookId, "9", { source: "synth" }),
    );
  });

  it("keeps the side reader on a wide screen", () => {
    const navigate = vi.fn();
    const beside = vi.fn();
    CitationNavigation.openReader(target, {
      narrow: false,
      openBesideConversation: beside,
      navigate,
    });

    expect(navigate).not.toHaveBeenCalled();
    expect(beside).toHaveBeenCalledTimes(1);
  });

  it("reads the shell's phone breakpoint", () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query === "(max-width: 767px)",
      media: query,
    }));
    expect(CitationNavigation.isNarrowViewport()).toBe(true);
  });
});
