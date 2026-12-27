// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect } from "vitest";
import { LocalReaderFontSizeStore } from "@/lib/reader";
import { readerTest as it } from "../helpers/reader";
import {
  renderReader,
  scrollContainer,
  setupReaderSurfaceHooks,
} from "../helpers/minimal-reader";

describe("reader surface", () => {
  setupReaderSurfaceHooks();

  it("falls back to the page image with a notice for missing and low pages", async () => {
    renderReader("synth-p-2");

    expect(
      await screen.findByText(
        "This page has no reflowed text yet. Showing the original page.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("img", { name: "Page 2 of 5" }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(
      await screen.findByText(
        "This page’s reflow is low quality. Showing the original page.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("img", { name: "Page 3 of 5" }),
    ).toBeInTheDocument();
  });

  it("keeps an original page compact without visible page labels or fallback chrome", async () => {
    const message =
      "This page has no reflowed text yet. Showing the original page.";
    renderReader("synth-p-2");

    const image = await screen.findByRole("img", { name: "Page 2 of 5" });
    const page = image.closest<HTMLElement>("[data-reader-original]");
    expect(page).not.toBeNull();
    // The page title stays available to assistive technology; it is not the
    // large visible heading the original page used to repeat.
    expect(page?.querySelector("h2")).toHaveClass("sr-only");
    expect(page?.querySelector("[data-reader-page-number]")).toBeNull();
    // The only page number on screen is the header's editable "2 / 5"; its
    // accessible and hover label keeps the full "Page 2 of 5".
    const pageControl = screen.getByTitle("Page 2 of 5");
    expect(
      within(pageControl).getByRole("textbox", { name: "Page number" }),
    ).toHaveValue("2");
    expect(pageControl).toHaveTextContent("/ 5");
    expect(screen.getAllByTitle(/^Page 2( of 5)?$/)).toHaveLength(1);

    // The fallback explanation is for screen readers only: no box, no
    // exclamation mark, no tooltip, and no visible copy.
    const notice = screen.getByText(message);
    expect(notice.tagName).toBe("P");
    expect(notice).toHaveClass("sr-only");
    expect(
      screen
        .queryAllByRole("tooltip")
        .filter((tooltip) => tooltip.textContent?.includes(message)),
    ).toHaveLength(0);
    expect(document.querySelector(".tm-reader-original-warning")).toBeNull();

    // Let the remaining lazy pages settle before the test unmounts the tree.
    await screen.findByRole("heading", { name: "最后一班夜岗" });
  });

  it("zooms the original page within its limits and starts fit again on reopen", async () => {
    const first = renderReader("synth-p-1", { mode: "original" });
    await screen.findByRole("img", { name: "Page 1 of 5" });

    expect(screen.getByRole("button", { name: "Fit width" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(
      document.querySelector("[data-reader-zoom-value]"),
    ).toHaveTextContent("100%");
    expect(scrollContainer().className).toContain("overflow-x-auto");

    const zoomIn = screen.getByRole("button", { name: "Zoom in" });
    for (let step = 0; step < 12; step += 1) fireEvent.click(zoomIn);
    expect(zoomIn).toBeDisabled();
    expect(
      document.querySelector("[data-reader-zoom-value]"),
    ).toHaveTextContent("300%");
    // The zoom lives on the column, not on the page image: the overflowing
    // box has to be the column so a centred wrapper cannot strand the page
    // against one edge.
    expect(document.querySelector("[data-reader-column]")).toHaveAttribute(
      "data-reader-zoom",
      "300",
    );
    expect(
      document.querySelector("[data-reader-column]")!.getAttribute("style") ??
        "",
    ).toContain("--reader-page-zoom: 3");
    expect(
      document.querySelector("[data-reader-image='synth-p-1:page-image']"),
    ).not.toHaveStyle({
      width: "300%",
    });

    const zoomOut = screen.getByRole("button", { name: "Zoom out" });
    for (let step = 0; step < 12; step += 1) fireEvent.click(zoomOut);
    expect(zoomOut).toBeDisabled();
    expect(
      document.querySelector("[data-reader-zoom-value]"),
    ).toHaveTextContent("50%");

    fireEvent.click(screen.getByRole("button", { name: "Fit width" }));
    expect(
      document.querySelector("[data-reader-zoom-value]"),
    ).toHaveTextContent("100%");

    first.unmount();
    renderReader("synth-p-1", { mode: "original" });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    expect(
      document.querySelector("[data-reader-zoom-value]"),
    ).toHaveTextContent("100%");
    expect(Object.keys(localStorage).some((key) => key.includes("zoom"))).toBe(
      false,
    );
  });

  it("shows the zoom only on the original page and the text size only on reflow", async () => {
    const reflowed = renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    expect(document.querySelector("[data-reader-page-number]")).toBeNull();
    expect(screen.getAllByTitle("Page 1 of 5")).toHaveLength(1);
    expect(screen.queryByText("Page 1")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Fit width" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Increase text size" }),
    ).toBeInTheDocument();
    reflowed.unmount();

    renderReader("synth-p-1", { mode: "original" });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    expect(
      screen.queryByRole("button", { name: "Increase text size" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Fit width" }),
    ).toBeInTheDocument();
  });

  it("steps reflow text size through its scale and remembers it per user", async () => {
    const first = renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    expect(document.querySelector("[data-reader-font-size]")).toHaveTextContent(
      "100%",
    );

    const increase = screen.getByRole("button", { name: "Increase text size" });
    fireEvent.click(increase);
    expect(document.querySelector("[data-reader-font-size]")).toHaveTextContent(
      "115%",
    );
    fireEvent.click(increase);
    expect(document.querySelector("[data-reader-font-size]")).toHaveTextContent(
      "130%",
    );
    expect(
      (
        document.querySelector(".tm-reader") as HTMLElement
      ).style.getPropertyValue("--reader-font-scale"),
    ).toBe("1.3");
    expect(new LocalReaderFontSizeStore().load("learner-1")).toBe(130);

    first.unmount();
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    expect(document.querySelector("[data-reader-font-size]")).toHaveTextContent(
      "130%",
    );

    const larger = screen.getByRole("button", { name: "Increase text size" });
    for (let step = 0; step < 10; step += 1) fireEvent.click(larger);
    expect(larger).toBeDisabled();
    expect(document.querySelector("[data-reader-font-size]")).toHaveTextContent(
      "175%",
    );

    const smaller = screen.getByRole("button", { name: "Decrease text size" });
    for (let step = 0; step < 10; step += 1) fireEvent.click(smaller);
    expect(smaller).toBeDisabled();
    expect(document.querySelector("[data-reader-font-size]")).toHaveTextContent(
      "85%",
    );

    expect(new LocalReaderFontSizeStore().load("another-user")).toBe(100);
    expect(
      Object.keys(localStorage).some((key) =>
        key.includes("content_font_scale"),
      ),
    ).toBe(false);
  });
});
