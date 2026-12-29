// MIT-licensed project file (not derived from DeepTutor sources).
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { describe, expect, vi } from "vitest";
import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import {
  encodeReaderBookId,
  ExistingApiReaderDataSource,
  LocalReaderPositionStore,
  SynthReaderDataSource,
} from "@/lib/reader";
import { readerTest as it } from "../helpers/reader";
import {
  FakeIntersectionObserver,
  ORIGINAL_LABEL,
  REFLOW_LABEL,
  SCROLL_LABEL,
  SYNTH_BOOK,
  intersectPage,
  pageElement,
  positionPagesAt,
  renderReader,
  reportNaturalSize,
  scrollContainer,
  setupReaderSurfaceHooks,
  waitForPageTracker,
} from "../helpers/minimal-reader";

describe("reader surface", () => {
  setupReaderSurfaceHooks();

  it("opens in continuous scroll mode by default", async () => {
    const onPageChange = vi.fn();
    renderReader("synth-p-1", { onPageChange });

    expect(
      await screen.findByRole("heading", { name: "涨潮之前" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/清晨五点/)).toBeInTheDocument();
    expect(screen.getByTitle("Page 1 of 5")).toBeInTheDocument();
    // The whole book is in one column; unloaded pages keep their slots.
    expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(5);
    expect(screen.getByRole("button", { name: SCROLL_LABEL })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    expect(screen.getByRole("button", { name: REFLOW_LABEL })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    expect(onPageChange).not.toHaveBeenCalled();
  });

  it("opens the reader for a book in a Chinese-named knowledge base", async () => {
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
    const bookId = encodeReaderBookId("我的资料", "题库/错题.pdf");
    const source = new ExistingApiReaderDataSource(async (ref) => ({
      kbName: ref.kbName,
      documentKey: ref.documentKey,
      documentId: "doc-zh-1",
      title: "错题精讲",
      authors: ["王老师"],
      language: "zh",
      pageCount: 3,
    }));

    render(
      <ReaderScreen
        bookId={bookId}
        dataSource={source}
        initialPageId="2"
        userId="learner-1"
      />,
    );

    expect(
      await screen.findByRole("region", { name: "错题精讲" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "错题精讲" }),
    ).toBeInTheDocument();
    expect(screen.getByTitle("Page 2 of 3")).toBeInTheDocument();
  });

  it("keeps a page image's URL and slot when the viewport width changes", async () => {
    renderReader("synth-p-2");
    const image = (await screen.findByRole("img", {
      name: "Page 2 of 5",
    })) as HTMLImageElement;
    const source = image.getAttribute("src");
    const slot = pageElement("synth-p-2");
    const previousWidth = window.innerWidth;

    expect(source).not.toMatch(/[?&](w|width|dpr)=/);
    expect(image).not.toHaveAttribute("srcset");
    try {
      Object.defineProperty(window, "innerWidth", {
        configurable: true,
        value: 390,
      });
      fireEvent(window, new Event("resize"));
      expect(image.getAttribute("src")).toBe(source);
      expect(pageElement("synth-p-2")).toBe(slot);
    } finally {
      Object.defineProperty(window, "innerWidth", {
        configurable: true,
        value: previousWidth,
      });
    }
  });

  it("reserves decoded page geometry and does not remount a loaded page as a skeleton", async () => {
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
    const source = new SynthReaderDataSource();
    const first = renderReader("synth-p-2", { dataSource: source });
    const image = (await screen.findByRole("img", {
      name: "Page 2 of 5",
    })) as HTMLImageElement;

    reportNaturalSize(image, 900, 1200);
    await waitFor(() =>
      expect(image.closest("button")?.style.aspectRatio).toBe("900 / 1200"),
    );
    // A page that has not loaded yet gets the same book-wide reserve, so its
    // placeholder is the height its image will actually occupy.
    await waitFor(() =>
      expect(pageElement("synth-p-3").style.aspectRatio).toBe("900 / 1200"),
    );

    first.unmount();
    renderReader("synth-p-2", { dataSource: source });
    await waitFor(() =>
      expect(pageElement("synth-p-2")).toHaveClass(
        "tm-reader-page-slot-original",
      ),
    );
    const remountedSlot = pageElement("synth-p-2");
    expect(remountedSlot).not.toHaveClass("tm-reader-page-placeholder");
    const remountedImage = within(remountedSlot).getByRole("img", {
      name: "Page 2 of 5",
    });
    expect(remountedImage.closest("button")?.style.aspectRatio).toBe(
      "900 / 1200",
    );
    expect(pageElement("synth-p-3").style.aspectRatio).toBe("900 / 1200");
  });

  it("keeps the page slot key stable when the reading mode changes", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    const slot = pageElement("synth-p-1");

    fireEvent.click(screen.getByRole("button", { name: REFLOW_LABEL }));
    expect(
      await screen.findByRole("img", { name: "Page 1 of 5" }),
    ).toBeInTheDocument();
    expect(pageElement("synth-p-1")).toBe(slot);

    fireEvent.click(screen.getByRole("button", { name: ORIGINAL_LABEL }));
    expect(await screen.findByText(/清晨五点/)).toBeInTheDocument();
    expect(pageElement("synth-p-1")).toBe(slot);
  });

  it("remembers the page the learner paged to", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });

    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(await screen.findByTitle("Page 2 of 5")).toBeInTheDocument();
    // Wait for the page itself, not just the counter, so the lazy loader has
    // settled before the test ends.
    expect(
      await screen.findByRole("heading", { name: "风从海上来" }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(new LocalReaderPositionStore().load("learner-1", SYNTH_BOOK)).toBe(
        "synth-p-2",
      ),
    );
  });

  it("only fetches pages near the viewport and updates the page from scroll position", async () => {
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
    const source = new SynthReaderDataSource();
    const getPage = vi.spyOn(source, "getPage");
    const onPageChange = vi.fn();
    renderReader("synth-p-1", { dataSource: source, onPageChange });

    await screen.findByRole("heading", { name: "涨潮之前" });
    await waitForPageTracker();
    expect(getPage.mock.calls.map((call) => call[1])).toEqual(["synth-p-1"]);
    expect(pageElement("synth-p-3")).toBeInTheDocument();
    expect(screen.getByTitle("Page 1 of 5")).toBeInTheDocument();

    // The top edge is now over page 3, so its place in the book is reported
    // and the page is fetched on demand.
    intersectPage("synth-p-3");
    expect(
      await screen.findByRole("heading", { name: "夜航记录" }),
    ).toBeInTheDocument();
    expect(await screen.findByTitle("Page 3 of 5")).toBeInTheDocument();
    expect(onPageChange).toHaveBeenCalledWith("synth-p-3");
    expect(new Set(getPage.mock.calls.map((call) => call[1]))).toEqual(
      new Set(["synth-p-1", "synth-p-3"]),
    );
    expect(getPage.mock.calls.map((call) => call[1])).not.toContain(
      "synth-p-2",
    );
  });

  it("tracks the page on scroll in both directions", async () => {
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) =>
      window.setTimeout(() => callback(0), 0),
    );
    vi.stubGlobal("cancelAnimationFrame", (handle: number) =>
      window.clearTimeout(handle),
    );
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    await waitForPageTracker();

    intersectPage("synth-p-3");
    expect(await screen.findByTitle("Page 3 of 5")).toBeInTheDocument();

    // Scrolling up produces no new intersection, but the top edge has moved
    // back into page 2: the scroll listener must report it on its own.
    positionPagesAt("synth-p-2");
    fireEvent.scroll(scrollContainer());
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.getByTitle("Page 2 of 5")).toBeInTheDocument();
    expect(
      await screen.findByRole("heading", { name: "风从海上来" }),
    ).toBeInTheDocument();
  });
});
