// MIT-licensed project file (not derived from DeepTutor sources).
// Reader header layout and title geometry.
import { readFileSync } from "node:fs";

import { act, screen, within } from "@testing-library/react";
import { describe, expect, vi } from "vitest";

import {
  FakeResizeObserver,
  header,
  headerBoxes,
  headerZone,
  renderReader,
} from "@/tests/helpers/reader-header";
import { readerTest as it } from "@/tests/helpers/reader";
import { SynthReaderDataSource } from "@/lib/reader";

describe("reader header layout", () => {
  it("renders one compact header row with a full page label", async () => {
    renderReader();
    await screen.findByRole("heading", { name: "涨潮之前" });

    expect(document.querySelectorAll("[data-reader-header]")).toHaveLength(1);
    expect(document.querySelector("[data-reader-toolbar]")).toBeNull();
    const zones = Array.from(
      header().querySelectorAll<HTMLElement>("[data-reader-zone]"),
    ).map((zone) => zone.getAttribute("data-reader-zone"));
    expect(zones).toEqual(["left", "center", "right"]);

    const pageLabel = document.querySelector("[data-reader-page-label]");
    expect(pageLabel).toHaveAttribute("title", "Page 1 of 5");
    expect(pageLabel).toHaveAttribute("aria-label", "Page 1 of 5");
    expect(
      within(headerZone("center")).getByRole("textbox", { name: "Page number" }),
    ).toHaveValue("1");
    expect(within(headerZone("center")).getByText("/ 5")).toBeInTheDocument();
    expect(
      within(headerZone("center")).getByRole("group", { name: "Text size" }),
    ).toBeInTheDocument();

    const css = readFileSync(`${process.cwd()}/features/ui-layout/tm/tm.css`, "utf8");
    expect(css).toMatch(
      /\.tm-reader-header\s*\{[\s\S]*?height:\s*var\(--reader-header-height, 44px\)/,
    );
    // Equal side columns keep the pager/zoom group centred whatever the title
    // and action widths are.
    expect(css).toMatch(
      /\.tm-reader-header\s*\{[\s\S]*?grid-template-columns:\s*minmax\(0, 1fr\) auto minmax\(0, 1fr\)/,
    );
  });

  it("shows only the book title, with the full value as its tooltip", async () => {
    const title =
      "潮汐、灯塔与一整段被海雾拖长了的北岬养护札记：一个关于坚持与记录的故事";
    const source = new SynthReaderDataSource();
    const loadBook = source.getBook.bind(source);
    source.getBook = async () => ({ ...(await loadBook()), title });

    renderReader("synth-p-1", { dataSource: source });
    const heading = await screen.findByRole("heading", { name: title });

    expect(heading).toHaveAttribute("title", title);
    expect(heading).toHaveAccessibleName(title);
    expect(heading).toHaveClass("truncate");
    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
    expect(heading.closest("[data-reader-title]")).toHaveClass("min-w-0");
  });

  for (const width of [840, 600, 390]) {
    it(`keeps a 70-character title off every control at ${width}px`, async () => {
      const title =
        "Introduction to Sample Algebra, 4th edition (Gilbert Sample) notes.pdf";
      const source = new SynthReaderDataSource();
      const loadBook = source.getBook.bind(source);
      source.getBook = async () => ({ ...(await loadBook()), title });

      renderReader("synth-p-1", { compact: true, dataSource: source });
      const heading = await screen.findByRole("heading", { name: title });
      act(() => FakeResizeObserver.instances[0].resize(width));

      expect(header()).toHaveAttribute(
        "data-reader-fit",
        width >= 520 ? "roomy" : "tight",
      );
      if (width < 560) {
        expect(document.querySelector("[data-reader-zoom-group]")).toBeNull();
      } else {
        expect(document.querySelector("[data-reader-zoom-group]")).not.toBeNull();
      }

      const boxes = headerBoxes(width);
      // The title is the flexible tail of the left zone. Its box must end
      // before every centre and right control begins, at every width.
      expect(boxes.title.width).toBeGreaterThan(0);
      expect(boxes.title.right).toBeLessThanOrEqual(boxes.center.left);
      expect(boxes.title.right).toBeLessThanOrEqual(boxes.right.left);
      // It keeps its single line and full accessible name while truncating.
      expect(heading).toHaveClass("truncate");
      expect(heading).toHaveAccessibleName(title);
      expect(heading).toHaveAttribute("title", title);
      expect(heading.closest("[data-reader-title]")).toHaveClass("min-w-0");
    });
  }

  it("keeps the three zones and the centred pager in the side panel", async () => {
    renderReader("synth-p-1", { compact: true });
    await screen.findByRole("heading", { name: "涨潮之前" });

    expect(header()).toHaveAttribute("data-compact", "true");
    expect(
      Array.from(
        header().querySelectorAll<HTMLElement>("[data-reader-zone]"),
      ).map((zone) => zone.getAttribute("data-reader-zone")),
    ).toEqual(["left", "center", "right"]);
    expect(
      within(headerZone("center")).getByRole("textbox", { name: "Page number" }),
    ).toHaveValue("1");
    expect(within(headerZone("center")).getByText("/ 5")).toBeInTheDocument();
    expect(
      within(headerZone("left")).getByRole("heading", {
        name: "北岬灯塔养护札记",
      }),
    ).toHaveAttribute("title", "北岬灯塔养护札记");
    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
  });

  it("puts the contents button in the left zone and keeps the row's actions there", async () => {
    renderReader("synth-p-1", {
      onOpenInLibrary: vi.fn(),
      onViewInLibrary: vi.fn(),
    });
    await screen.findByRole("heading", { name: "涨潮之前" });

    expect(
      within(headerZone("left")).getByRole("button", {
        name: "Table of contents",
      }),
    ).toBeInTheDocument();
    expect(
      within(headerZone("right")).queryByRole("button", {
        name: "Table of contents",
      }),
    ).toBeNull();
    expect(
      within(headerZone("right")).getByRole("button", {
        name: "Full screen",
      }),
    ).toBeInTheDocument();
    expect(
      within(headerZone("right")).getByRole("button", {
        name: "View in knowledge base",
      }),
    ).toBeInTheDocument();
    expect(
      header().querySelector('[data-reader-action="mode"]'),
    ).not.toBeNull();
    expect(
      header().querySelector('[data-reader-action="layout"]'),
    ).not.toBeNull();
    // The desktop header keeps every action on the row while the text-size
    // group still fits, so it has no overflow menu.
    expect(
      screen.queryByRole("button", { name: "More actions" }),
    ).toBeNull();
    act(() => FakeResizeObserver.instances[0].resize(420));
    // Once the text-size group leaves the row its steps move into the menu.
    expect(
      screen.getByRole("button", { name: "More actions" }),
    ).toBeInTheDocument();
  });
});

