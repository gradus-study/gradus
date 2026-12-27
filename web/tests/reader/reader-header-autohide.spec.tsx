// MIT-licensed project file (not derived from DeepTutor sources).
// Reader header visibility during scrolling, page turns and image taps.
import { readFileSync } from "node:fs";

import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect } from "vitest";

import {
  header,
  renderReader,
  scrollContainer,
  scrollTo,
  stubTapWidth,
} from "@/tests/helpers/reader-header";
import { readerTest as it } from "@/tests/helpers/reader";

describe("reader header auto-hide", () => {
  it("hides on a sustained downward scroll and returns on an upward one", async () => {
    renderReader("synth-p-1", { compact: true });
    await screen.findByRole("heading", { name: "涨潮之前" });
    const scroller = scrollContainer();

    scrollTo(scroller, 40);
    expect(header()).toHaveAttribute("data-hidden", "true");

    scrollTo(scroller, 10);
    expect(header()).toHaveAttribute("data-hidden", "false");

    scrollTo(scroller, 80);
    expect(header()).toHaveAttribute("data-hidden", "true");
    scrollTo(scroller, 0);
    expect(header()).toHaveAttribute("data-hidden", "false");
  });

  it("hides on a page turn", async () => {
    renderReader("synth-p-1", { layout: "paged", compact: true });
    await screen.findByRole("heading", { name: "涨潮之前" });

    // The page body can paint before the table of contents resolves; until
    // then `pages` is empty and the turn control is a no-op. Wait for the
    // pager to know the next page, not just for the first heading.
    const next = screen.getByRole("button", { name: "Next page" });
    await waitFor(() => expect(next).toHaveAttribute("aria-disabled", "false"));
    fireEvent.click(next);
    await screen.findByRole("heading", { name: "风从海上来" });
    expect(header()).toHaveAttribute("data-hidden", "true");
  });

  it("toggles from the middle of the text and comes back when focused", async () => {
    renderReader("synth-p-1", { compact: true });
    await screen.findByRole("heading", { name: "涨潮之前" });
    const zones = document.querySelector<HTMLElement>("[data-reader-tap-zones]");
    if (!zones) throw new Error("Tap zones are not rendered");
    stubTapWidth(zones);

    fireEvent.click(zones, { clientX: 200 });
    expect(header()).toHaveAttribute("data-hidden", "true");
    fireEvent.click(zones, { clientX: 200 });
    expect(header()).toHaveAttribute("data-hidden", "false");

    scrollTo(scrollContainer(), 60);
    expect(header()).toHaveAttribute("data-hidden", "true");
    fireEvent.focus(screen.getByRole("button", { name: "Go back" }));
    expect(header()).toHaveAttribute("data-hidden", "false");
  });

  it("keeps the full-screen desktop header in flow and never hides it", async () => {
    renderReader();
    await screen.findByRole("heading", { name: "涨潮之前" });
    expect(
      document.querySelector(".tm-reader"),
    ).toHaveAttribute("data-header-mode", "flow");

    const scroller = scrollContainer();
    scrollTo(scroller, 40);
    expect(header()).toHaveAttribute("data-hidden", "false");
    scrollTo(scroller, 120);
    expect(header()).toHaveAttribute("data-hidden", "false");

    const zones = document.querySelector<HTMLElement>("[data-reader-tap-zones]");
    if (!zones) throw new Error("Tap zones are not rendered");
    stubTapWidth(zones);
    fireEvent.click(zones, { clientX: 200 });
    expect(header()).toHaveAttribute("data-hidden", "false");
    fireEvent.click(zones, { clientX: 200 });
    expect(header()).toHaveAttribute("data-hidden", "false");
  });

  it("leaves an image tap to the lightbox instead of toggling the header", async () => {
    renderReader("synth-p-2");
    await screen.findByRole("heading", { name: "风从海上来" });
    const image = await waitFor(() => {
      const element = document.querySelector<HTMLElement>("[data-reader-image]");
      if (!element) throw new Error("Page image is not rendered");
      return element;
    });

    fireEvent.click(image);
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(header()).toHaveAttribute("data-hidden", "false");
  });

  it("switches instantly when reduced motion is requested", () => {
    const css = readFileSync(`${process.cwd()}/features/ui-layout/tm/tm.css`, "utf8");
    expect(css).toMatch(
      /@media \(prefers-reduced-motion: reduce\)[\s\S]*?\.tm-reader-header\s*\{[\s\S]*?transition:\s*none/,
    );
  });
});
