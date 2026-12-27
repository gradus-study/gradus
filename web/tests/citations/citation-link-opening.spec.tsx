// MIT-licensed project file (not derived from DeepTutor sources).
import {
  createEvent,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import AssistantResponse from "@/components/common/AssistantResponse";
import { ReaderTabProvider } from "@/context/ReaderTabContext";
import { ChatMessageList } from "@/features/chat/messages";
import { compactTracePreview } from "@/features/chat/trace/memory";
import { readerPageRoute } from "@/lib/learning-routes";
import {
  ControllerProbe,
  bookSourcesEvent,
  bookTarget,
  clickAndKeepDefault,
  mixedSourcesEvent,
  webSourcesEvent,
} from "../helpers/citations";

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
    const content = 'A grounded claim $x^2$ [1](#references "citation").';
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
        content:
          "A book claim [1](#references) and a web claim [2](#references).",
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
