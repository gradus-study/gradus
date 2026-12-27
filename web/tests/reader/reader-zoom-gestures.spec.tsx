// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, vi } from "vitest";
import { LocalReaderFontSizeStore } from "@/lib/reader";
import { readerTest as it } from "../helpers/reader";
import {
  FakeIntersectionObserver,
  afterZoomGestureSettled,
  fireAuxClick,
  flushReaderEffects,
  intersectPage,
  makeScrollable,
  renderReader,
  scrollContainer,
  setupReaderSurfaceHooks,
  waitForMiddleButtonPan,
  waitForPageTracker,
} from "../helpers/minimal-reader";

describe("reader surface", () => {
  setupReaderSurfaceHooks();

  it("zooms the original page with ctrl+wheel and lets a plain wheel scroll", async () => {
    renderReader("synth-p-1", { mode: "original" });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    const scroll = scrollContainer();
    const zoomValue = () => document.querySelector("[data-reader-zoom-value]");

    // One mouse wheel notch is one step, and the page zoom is cancelled.
    expect(fireEvent.wheel(scroll, { deltaY: -100, ctrlKey: true })).toBe(
      false,
    );
    expect(zoomValue()).toHaveTextContent("125%");

    // A Mac pinch can report the Meta key instead of Ctrl.
    expect(fireEvent.wheel(scroll, { deltaY: 100, metaKey: true })).toBe(false);
    expect(zoomValue()).toHaveTextContent("100%");

    // Without the modifier the wheel still scrolls: no cancel, no zoom.
    expect(fireEvent.wheel(scroll, { deltaY: -100 })).toBe(true);
    expect(zoomValue()).toHaveTextContent("100%");

    // A line-mode notch (Firefox) is discrete too: one notch, one step.
    expect(
      fireEvent.wheel(scroll, { deltaY: -3, deltaMode: 1, ctrlKey: true }),
    ).toBe(false);
    expect(zoomValue()).toHaveTextContent("125%");

    // The wheel-driven step obeys the toolbar's 50–300% range.
    for (let step = 0; step < 12; step += 1) {
      fireEvent.wheel(scroll, { deltaY: -100, ctrlKey: true });
    }
    expect(zoomValue()).toHaveTextContent("300%");
    for (let step = 0; step < 12; step += 1) {
      fireEvent.wheel(scroll, { deltaY: 100, ctrlKey: true });
    }
    expect(zoomValue()).toHaveTextContent("50%");
  });

  it("accumulates small trackpad deltas into a single zoom step", async () => {
    renderReader("synth-p-1", { mode: "original" });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    const scroll = scrollContainer();
    const zoomValue = () => document.querySelector("[data-reader-zoom-value]");

    for (const deltaY of [-20, -20]) {
      fireEvent.wheel(scroll, { deltaY, ctrlKey: true });
    }
    expect(zoomValue()).toHaveTextContent("100%");
    fireEvent.wheel(scroll, { deltaY: -20, ctrlKey: true });
    expect(zoomValue()).toHaveTextContent("125%");

    // A pinch that turns around starts over instead of paying off the
    // leftover travel from the first direction.
    fireEvent.wheel(scroll, { deltaY: -30, ctrlKey: true });
    fireEvent.wheel(scroll, { deltaY: 20, ctrlKey: true });
    fireEvent.wheel(scroll, { deltaY: 20, ctrlKey: true });
    expect(zoomValue()).toHaveTextContent("125%");
  });

  it("zooms with ctrl+wheel without turning the page", async () => {
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
    const onPageChange = vi.fn();
    renderReader("synth-p-1", { mode: "original", onPageChange });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    await waitForPageTracker();
    const scroll = makeScrollable(scrollContainer());
    const zoomValue = () => document.querySelector("[data-reader-zoom-value]");
    const pageLabel = () => {
      const input = document.querySelector<HTMLInputElement>(
        "[data-reader-page-input]",
      );
      const total =
        document.querySelector("[data-reader-page-total]")?.textContent ?? "";
      return input ? `${input.value}/${total.replace("/", "").trim()}` : null;
    };

    intersectPage("synth-p-1");
    await waitFor(() => expect(pageLabel()).toBe("1/5"));

    // The gesture belongs to the reader: the browser's own zoom is cancelled.
    expect(fireEvent.wheel(scroll, { deltaY: -100, ctrlKey: true })).toBe(
      false,
    );
    expect(zoomValue()).toHaveTextContent("125%");

    // Zooming reflows every slot; the page under the top edge may change, and
    // that measurement must not be reported as a page turn.
    intersectPage("synth-p-3");
    expect(pageLabel()).toBe("1/5");
    expect(onPageChange).not.toHaveBeenCalled();

    // Once the gesture settles, real scrolling reports the page again.
    afterZoomGestureSettled(() => intersectPage("synth-p-3"));
    await waitFor(() => expect(pageLabel()).toBe("3/5"));
    expect(onPageChange).toHaveBeenCalledWith("synth-p-3");
  });

  it("leaves a plain wheel in scroll mode scrolling, never zooming or paging", async () => {
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
    const onPageChange = vi.fn();
    renderReader("synth-p-1", { mode: "original", onPageChange });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    await waitForPageTracker();
    const scroll = makeScrollable(scrollContainer());

    // Not cancelled: the scroll container does the scrolling, as before.
    expect(fireEvent.wheel(scroll, { deltaY: 120 })).toBe(true);
    expect(fireEvent.wheel(scroll, { deltaY: -120 })).toBe(true);
    expect(
      document.querySelector("[data-reader-zoom-value]"),
    ).toHaveTextContent("100%");
    expect(
      document.querySelector<HTMLInputElement>("[data-reader-page-input]")
        ?.value,
    ).toBe("1");
    expect(onPageChange).not.toHaveBeenCalled();
  });

  it("widens the reading column itself for original-mode zoom", async () => {
    const { unmount } = renderReader("synth-p-1", { mode: "original" });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    const column = () =>
      document.querySelector<HTMLElement>("[data-reader-column]");
    const scroll = makeScrollable(scrollContainer());

    // Fit keeps the plain centred column, and the page fills its slot: the
    // overflowing box must be the column, not a page spilling out of a
    // centred wrapper.
    expect(column()).not.toBeNull();
    expect(column()!.hasAttribute("data-reader-zoom")).toBe(false);
    expect(
      column()!.querySelector<HTMLElement>(".tm-reader-original-image-button")
        ?.style.width,
    ).toBe("");

    fireEvent.wheel(scroll, { deltaY: -100, ctrlKey: true });
    expect(
      document.querySelector("[data-reader-zoom-value]"),
    ).toHaveTextContent("125%");
    expect(column()).toHaveAttribute("data-reader-zoom", "125");
    expect(column()!.style.getPropertyValue("--reader-page-zoom")).toBe("1.25");

    fireEvent.wheel(scroll, { deltaY: 100, ctrlKey: true });
    expect(column()!.hasAttribute("data-reader-zoom")).toBe(false);
    unmount();

    // Paged layout shares the column, so it zooms the same way.
    renderReader("synth-p-1", { mode: "original", layout: "paged" });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    fireEvent.wheel(makeScrollable(scrollContainer()), {
      deltaY: -100,
      ctrlKey: true,
    });
    expect(column()).toHaveAttribute("data-reader-zoom", "125");
  });

  it("zooms reflowed text with ctrl+wheel without resizing the page column", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    const scroll = makeScrollable(scrollContainer());

    expect(fireEvent.wheel(scroll, { deltaY: -100, ctrlKey: true })).toBe(
      false,
    );
    expect(document.querySelector("[data-reader-font-size]")).toHaveTextContent(
      "115%",
    );
    // Reflow zoom is text size: the column keeps its fit width.
    expect(
      document
        .querySelector("[data-reader-column]")
        ?.hasAttribute("data-reader-zoom"),
    ).toBe(false);
  });

  it("steps reflow text size with ctrl+wheel and remembers it", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    const scroll = scrollContainer();
    const sizeValue = () => document.querySelector("[data-reader-font-size]");

    expect(fireEvent.wheel(scroll, { deltaY: -100, ctrlKey: true })).toBe(
      false,
    );
    expect(sizeValue()).toHaveTextContent("115%");
    expect(new LocalReaderFontSizeStore().load("learner-1")).toBe(115);

    // A partial trackpad delta alone does not step.
    fireEvent.wheel(scroll, { deltaY: -20, ctrlKey: true });
    expect(sizeValue()).toHaveTextContent("115%");

    // Ctrl+0 with focus in the reader returns to 100% and persists it.
    scroll.focus();
    expect(fireEvent.keyDown(scroll, { key: "0", ctrlKey: true })).toBe(false);
    expect(sizeValue()).toHaveTextContent("100%");
    expect(new LocalReaderFontSizeStore().load("learner-1")).toBe(100);
  });

  it("applies Ctrl+=, Ctrl+- and Ctrl+0 only while the reader has focus", async () => {
    renderReader("synth-p-1", { mode: "original" });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    const scroll = scrollContainer();
    const zoomValue = () => document.querySelector("[data-reader-zoom-value]");

    // Focus is outside the reader: the browser's page zoom stays untouched.
    expect(fireEvent.keyDown(document.body, { key: "=", ctrlKey: true })).toBe(
      true,
    );
    expect(zoomValue()).toHaveTextContent("100%");

    scroll.focus();
    expect(fireEvent.keyDown(scroll, { key: "=", ctrlKey: true })).toBe(false);
    expect(zoomValue()).toHaveTextContent("125%");
    fireEvent.keyDown(scroll, { key: "+", ctrlKey: true });
    expect(zoomValue()).toHaveTextContent("150%");
    expect(fireEvent.keyDown(scroll, { key: "-", ctrlKey: true })).toBe(false);
    expect(zoomValue()).toHaveTextContent("125%");

    fireEvent.keyDown(scroll, { key: "0", ctrlKey: true });
    expect(zoomValue()).toHaveTextContent("100%");
  });

  it("pans a zoomed reader with the middle button", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    await flushReaderEffects();
    const scroll = makeScrollable(scrollContainer());
    await waitForMiddleButtonPan(scroll);
    scroll.scrollLeft = 300;
    scroll.scrollTop = 900;

    // Middle press on a scrollable column: cancelled, so the browser neither
    // starts autoscroll nor pastes the primary selection (Linux).
    expect(
      fireEvent.pointerDown(scroll, {
        button: 1,
        pointerType: "mouse",
        pointerId: 11,
        clientX: 400,
        clientY: 300,
      }),
    ).toBe(false);
    expect(document.body.style.cursor).toBe("grabbing");
    expect(document.body.style.userSelect).toBe("none");
    // The app sets `scroll-behavior: smooth` on <html>; a pan must not animate.
    expect(scroll.style.scrollBehavior).toBe("auto");

    // The content follows the pointer exactly: 50px right and 40px down.
    fireEvent.pointerMove(scroll, {
      pointerId: 11,
      clientX: 350,
      clientY: 340,
    });
    expect(scroll.scrollLeft).toBe(350);
    expect(scroll.scrollTop).toBe(860);
    fireEvent.pointerMove(scroll, {
      pointerId: 11,
      clientX: 250,
      clientY: 260,
    });
    expect(scroll.scrollLeft).toBe(450);
    expect(scroll.scrollTop).toBe(940);

    // A different pointer's moves are not this drag.
    fireEvent.pointerMove(scroll, { pointerId: 12, clientX: 0, clientY: 0 });
    expect(scroll.scrollLeft).toBe(450);

    fireEvent.pointerUp(scroll, { pointerId: 11, clientX: 250, clientY: 260 });
    expect(document.body.style.cursor).toBe("");
    expect(document.body.style.userSelect).toBe("");
    expect(scroll.style.scrollBehavior).toBe("");

    // The same press ends cleanly on cancel, restoring the styles.
    fireEvent.pointerDown(scroll, {
      button: 1,
      pointerType: "mouse",
      pointerId: 13,
      clientX: 400,
      clientY: 300,
    });
    expect(document.body.style.cursor).toBe("grabbing");
    fireEvent.pointerCancel(scroll, { pointerId: 13 });
    expect(document.body.style.cursor).toBe("");
    expect(document.body.style.userSelect).toBe("");

    // Losing the capture (the browser took the pointer away) ends it too.
    fireEvent.pointerDown(scroll, {
      button: 1,
      pointerType: "mouse",
      pointerId: 14,
      clientX: 400,
      clientY: 300,
    });
    scroll.dispatchEvent(
      new PointerEvent("lostpointercapture", { pointerId: 14 }),
    );
    fireEvent.pointerMove(scroll, {
      pointerId: 14,
      clientX: 200,
      clientY: 100,
    });
    expect(scroll.scrollLeft).toBe(450);
    expect(scroll.scrollTop).toBe(940);
    expect(document.body.style.cursor).toBe("");
    expect(document.body.style.userSelect).toBe("");
  });

  it("still cancels the middle click's own defaults inside the reader", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    await flushReaderEffects();
    const scroll = makeScrollable(scrollContainer());
    await waitForMiddleButtonPan(scroll);

    // mousedown starts autoscroll in Chromium; auxclick is the Linux paste
    // and the link/new-tab open. Both are cancelled only inside the reader.
    expect(fireEvent.mouseDown(scroll, { button: 1 })).toBe(false);
    expect(fireAuxClick(scroll)).toBe(false);
    expect(fireAuxClick(document.body)).toBe(true);
  });
});
