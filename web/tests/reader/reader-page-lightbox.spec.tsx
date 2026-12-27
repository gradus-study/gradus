// MIT-licensed project file (not derived from DeepTutor sources).
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { describe, expect, vi } from "vitest";
import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { SynthReaderDataSource } from "@/lib/reader";
import { readerTest as it } from "../helpers/reader";
import {
  GalleryReaderDataSource,
  SYNTH_BOOK,
  TurnOnContentsArrival,
  renderReader,
  scrollContainer,
  setupReaderSurfaceHooks,
} from "../helpers/minimal-reader";

describe("reader surface", () => {
  setupReaderSurfaceHooks();

  it("navigates every loaded image in the lightbox and returns focus on close", async () => {
    renderReader("g-p-1", {
      layout: "paged",
      dataSource: new GalleryReaderDataSource(),
      userId: "lightbox-user",
    });
    await screen.findByRole("button", { name: "Figure A" });

    // Load the other two pages so the gallery covers the whole book.
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    await screen.findByRole("button", { name: /Page 2 of 3/ });
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    await screen.findByRole("button", { name: "Figure B" });
    fireEvent.click(screen.getByRole("button", { name: "Previous page" }));
    fireEvent.click(screen.getByRole("button", { name: "Previous page" }));
    const figure = await screen.findByRole("button", { name: "Figure A" });
    // Reflowed figures get role=button on the image itself, so the trigger is
    // the same element unless the markup wraps it in a real control.
    const trigger =
      figure.tagName === "IMG"
        ? (figure as HTMLImageElement)
        : figure.querySelector("img");
    if (!(trigger instanceof HTMLImageElement)) {
      throw new Error("Figure A is not an image");
    }
    await waitFor(() => expect(trigger).toHaveAttribute("tabindex", "0"));

    fireEvent.click(figure);
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(
      within(dialog).getByRole("button", { name: "Previous image" }),
    ).toBeDisabled();
    expect(within(dialog).getByRole("img")).toHaveAttribute("alt", "Figure A");
    await waitFor(() =>
      expect(dialog.contains(document.activeElement)).toBe(true),
    );

    fireEvent.click(within(dialog).getByRole("button", { name: "Zoom in" }));
    expect(within(dialog).getByText("125%")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Zoom out" }));
    expect(within(dialog).getByText("100%")).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole("button", { name: "Next image" }));
    expect(within(dialog).getByRole("img")).toHaveAttribute("alt", "扫描页");

    fireEvent.keyDown(dialog, { key: "ArrowRight" });
    expect(within(dialog).getByRole("img")).toHaveAttribute("alt", "Figure B");
    expect(
      within(dialog).getByRole("button", { name: "Next image" }),
    ).toBeDisabled();

    fireEvent.keyDown(dialog, { key: "ArrowLeft" });
    expect(within(dialog).getByRole("img")).toHaveAttribute("alt", "扫描页");

    // A left swipe at fit size is the phone's next-page gesture.
    const slide = within(dialog).getByRole("img");
    fireEvent.pointerDown(slide, {
      pointerId: 7,
      button: 0,
      clientX: 320,
      clientY: 240,
    });
    fireEvent.pointerUp(slide, { pointerId: 7, clientX: 220, clientY: 240 });
    expect(within(dialog).getByRole("img")).toHaveAttribute("alt", "Figure B");

    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(document.activeElement).toHaveAttribute("alt", "Figure A");
    expect(document.activeElement).toHaveAttribute(
      "data-reader-image",
      "g-p-1:image:0",
    );
    expect(screen.getByTitle("Page 1 of 3")).toBeInTheDocument();
  });

  it("opens a fallback page image in the lightbox as one picture", async () => {
    renderReader("g-p-2", {
      layout: "paged",
      dataSource: new GalleryReaderDataSource(),
      userId: "lightbox-user",
    });
    const pageImage = await screen.findByRole("button", {
      name: /Page 2 of 3/,
    });
    fireEvent.click(pageImage);

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("img")).toHaveAttribute("alt", "扫描页");
    expect(
      within(dialog).queryByRole("button", { name: "Previous image" }),
    ).toBeNull();
    expect(
      within(dialog).queryByRole("button", { name: "Next image" }),
    ).toBeNull();
  });

  it("uses the same compact page when the reflowed view falls back or original is chosen", async () => {
    const first = renderReader("synth-p-2");
    await screen.findByRole("img", { name: "Page 2 of 5" });
    expect(document.querySelector("[data-reader-original]")).not.toBeNull();
    await screen.findByRole("heading", { name: "最后一班夜岗" });
    first.unmount();

    renderReader("synth-p-1", { mode: "original" });
    const image = await screen.findByRole("img", { name: "Page 1 of 5" });
    expect(document.querySelector("[data-reader-original]")).not.toBeNull();
    expect(
      screen.queryByRole("img", {
        name: "This page has no reflowed text yet. Showing the original page.",
      }),
    ).not.toBeInTheDocument();
    expect(image.closest("[data-reader-original]")).not.toBeNull();
    await screen.findByRole("img", { name: "Page 5 of 5" });
  });

  it("opens a book + page deep link directly", async () => {
    const scrollTo = vi.fn();
    const intoViewSpy = vi.fn();
    const originalScrollTo = Object.getOwnPropertyDescriptor(
      Element.prototype,
      "scrollTo",
    );
    const originalScrollIntoView = Object.getOwnPropertyDescriptor(
      Element.prototype,
      "scrollIntoView",
    );
    Object.defineProperty(Element.prototype, "scrollTo", {
      configurable: true,
      writable: true,
      value: scrollTo,
    });
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      configurable: true,
      writable: true,
      value: intoViewSpy,
    });
    try {
      renderReader("synth-p-3");

      expect(
        await screen.findByRole("heading", { name: "夜航记录" }),
      ).toBeInTheDocument();
      expect(screen.getByTitle("Page 3 of 5")).toBeInTheDocument();
      await waitFor(() =>
        expect(scrollTo).toHaveBeenCalledWith({ top: expect.any(Number) }),
      );
      expect(scrollTo.mock.contexts).toContain(scrollContainer());
      expect(intoViewSpy).not.toHaveBeenCalled();
      expect(
        screen.getByText(
          "This page’s reflow is low quality. Showing the original page.",
        ),
      ).toBeInTheDocument();
    } finally {
      if (originalScrollTo) {
        Object.defineProperty(Element.prototype, "scrollTo", originalScrollTo);
      } else {
        delete (Element.prototype as { scrollTo?: unknown }).scrollTo;
      }
      if (originalScrollIntoView) {
        Object.defineProperty(
          Element.prototype,
          "scrollIntoView",
          originalScrollIntoView,
        );
      } else {
        delete (Element.prototype as { scrollIntoView?: unknown })
          .scrollIntoView;
      }
    }
  });

  it("keeps a page turn made as the contents arrive", async () => {
    render(
      <>
        <ReaderScreen
          bookId={SYNTH_BOOK}
          dataSource={new SynthReaderDataSource()}
          initialPageId="synth-p-1"
          userId="learner-1"
        />
        <TurnOnContentsArrival label="Next page" />
      </>,
    );

    // The contents landed naming page one, and the learner turned the page in
    // that same tick. The stale route must not pull the reader back.
    await waitFor(() =>
      expect(screen.getByTitle("Page 2 of 5")).toBeInTheDocument(),
    );
    expect(
      await screen.findByRole("heading", { name: "夜航记录" }),
    ).toBeInTheDocument();
  });
});
