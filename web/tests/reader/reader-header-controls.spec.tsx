// MIT-licensed project file (not derived from DeepTutor sources).
// Reader header actions, fit priorities and narrow panel controls.
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, vi } from "vitest";

import { ReaderHeaderFit } from "@/features/ui-layout/tm/reader/ReaderHeaderFit";
import { SynthReaderDataSource } from "@/lib/reader";
import {
  FakeResizeObserver,
  header,
  headerBoxes,
  headerZone,
  renderReader,
} from "@/tests/helpers/reader-header";
import { readerTest as it } from "@/tests/helpers/reader";

describe("reader header layout", () => {
  it("changes font size from the overflow menu at 440px", async () => {
    const title =
      "Introduction to Sample Algebra, 4th edition (Gilbert Sample) notes.pdf";
    const source = new SynthReaderDataSource();
    const loadBook = source.getBook.bind(source);
    source.getBook = async () => ({ ...(await loadBook()), title });

    renderReader("synth-p-1", { compact: true, dataSource: source });
    await screen.findByRole("heading", { name: title });
    act(() => FakeResizeObserver.instances[0].resize(440));

    const reader = document.querySelector<HTMLElement>(".tm-reader");
    if (!reader) throw new Error("Reader root is not rendered");
    expect(document.querySelector("[data-reader-zoom-group]")).toBeNull();
    expect(reader.style.getPropertyValue("--reader-font-scale")).toBe("1");

    fireEvent.click(screen.getByRole("button", { name: "More actions" }));
    expect(await screen.findByRole("menu", { name: "Reader options" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("menuitem", { name: "Increase text size" }));

    expect(reader.style.getPropertyValue("--reader-font-scale")).toBe("1.15");

    // A long title keeps its own truncated box and never draws over a control.
    const boxes = headerBoxes(440);
    expect(boxes.title.width).toBeGreaterThan(0);
    expect(boxes.title.right).toBeLessThanOrEqual(boxes.center.left);
    expect(boxes.title.right).toBeLessThanOrEqual(boxes.right.left);
  });

  it("keeps every toolbar button inside a 440px side panel", async () => {
    const title =
      "Introduction to Sample Algebra, 4th edition (Gilbert Sample) notes.pdf";
    const source = new SynthReaderDataSource();
    const loadBook = source.getBook.bind(source);
    source.getBook = async () => ({ ...(await loadBook()), title });

    renderReader("synth-p-1", { compact: true, dataSource: source });
    await screen.findByRole("heading", { name: title });
    act(() => FakeResizeObserver.instances[0].resize(440));

    const boxes = headerBoxes(440);
    // The row is one flex line: the title takes the remainder and the fixed
    // groups keep their width, so every button ends inside the panel.
    expect(boxes.title.width).toBeGreaterThan(0);
    expect(boxes.center.left).toBeGreaterThanOrEqual(0);
    expect(boxes.center.right).toBeLessThanOrEqual(boxes.right.left);
    expect(boxes.right.right).toBeLessThanOrEqual(440);
    expect(
      screen.getByRole("button", { name: "More actions" }),
    ).toBeInTheDocument();
  });

  it("disables the decrease step at the smallest text size", async () => {
    const title =
      "Introduction to Sample Algebra, 4th edition (Gilbert Sample) notes.pdf";
    const source = new SynthReaderDataSource();
    const loadBook = source.getBook.bind(source);
    source.getBook = async () => ({ ...(await loadBook()), title });

    renderReader("synth-p-1", {
      compact: true,
      dataSource: source,
      fontSizeStore: { load: () => 85, save: vi.fn() },
    });
    await screen.findByRole("heading", { name: title });
    act(() => FakeResizeObserver.instances[0].resize(440));

    const reader = document.querySelector<HTMLElement>(".tm-reader");
    if (!reader) throw new Error("Reader root is not rendered");
    expect(reader.style.getPropertyValue("--reader-font-scale")).toBe("0.85");

    fireEvent.click(screen.getByRole("button", { name: "More actions" }));
    const menu = await screen.findByRole("menu", { name: "Reader options" });
    expect(
      within(menu).getByRole("menuitem", { name: "Decrease text size" }),
    ).toBeDisabled();
    expect(
      within(menu).getByRole("menuitem", { name: "Increase text size" }),
    ).toBeEnabled();
  });

  it("disables the increase step at the largest text size", async () => {
    const title =
      "Introduction to Sample Algebra, 4th edition (Gilbert Sample) notes.pdf";
    const source = new SynthReaderDataSource();
    const loadBook = source.getBook.bind(source);
    source.getBook = async () => ({ ...(await loadBook()), title });

    renderReader("synth-p-1", {
      compact: true,
      dataSource: source,
      fontSizeStore: { load: () => 175, save: vi.fn() },
    });
    await screen.findByRole("heading", { name: title });
    act(() => FakeResizeObserver.instances[0].resize(440));

    const reader = document.querySelector<HTMLElement>(".tm-reader");
    if (!reader) throw new Error("Reader root is not rendered");
    expect(reader.style.getPropertyValue("--reader-font-scale")).toBe("1.75");

    fireEvent.click(screen.getByRole("button", { name: "More actions" }));
    const menu = await screen.findByRole("menu", { name: "Reader options" });
    expect(
      within(menu).getByRole("menuitem", { name: "Increase text size" }),
    ).toBeDisabled();
    expect(
      within(menu).getByRole("menuitem", { name: "Decrease text size" }),
    ).toBeEnabled();
  });

  it("leaves text-size steps out of the menu in original mode", async () => {
    const title =
      "Introduction to Sample Algebra, 4th edition (Gilbert Sample) notes.pdf";
    const source = new SynthReaderDataSource();
    const loadBook = source.getBook.bind(source);
    source.getBook = async () => ({ ...(await loadBook()), title });

    renderReader("synth-p-1", {
      compact: true,
      dataSource: source,
      modeStore: { load: () => "original", save: vi.fn() },
    });
    await screen.findByRole("heading", { name: title });
    act(() => FakeResizeObserver.instances[0].resize(440));

    // The zoom group left the row with the width; there is no text-size step
    // to put in its place because original mode does not scale the font.
    expect(document.querySelector("[data-reader-zoom-group]")).toBeNull();
    expect(
      screen.queryByRole("button", { name: "More actions" }),
    ).toBeNull();
  });

  it("closes the overflow menu when the header widens", async () => {
    renderReader("synth-p-1", { compact: true });
    await screen.findByRole("heading", { name: "涨潮之前" });
    const observer = FakeResizeObserver.instances[0];
    act(() => observer.resize(440));

    fireEvent.click(screen.getByRole("button", { name: "More actions" }));
    expect(
      await screen.findByRole("menu", { name: "Reader options" }),
    ).toBeInTheDocument();

    act(() => observer.resize(700));
    await waitFor(() =>
      expect(screen.queryByRole("menu", { name: "Reader options" })).toBeNull(),
    );
    expect(document.querySelector("[data-reader-zoom-group]")).not.toBeNull();
  });

  it("keeps the keyboard order left, centre, right", async () => {
    renderReader("synth-p-1", {
      citedPageId: "synth-p-1",
      onOpenInLibrary: vi.fn(),
    });
    await screen.findByRole("heading", { name: "涨潮之前" });

    const focusable = Array.from(
      header().querySelectorAll<HTMLElement>(
        "button, [tabindex]:not([tabindex='-1'])",
      ),
    );
    const left = focusable.findIndex((element) =>
      element.matches('[data-reader-zone="left"] *'),
    );
    const centre = focusable.findIndex((element) =>
      element.matches('[data-reader-zone="center"] *'),
    );
    const right = focusable.findIndex((element) =>
      element.matches('[data-reader-zone="right"] *'),
    );
    // The close button, then contents, then the pager/zoom, then actions.
    expect(focusable[0]).toHaveAttribute("data-reader-close");
    expect(focusable[1]).toHaveAttribute("data-reader-action", "toc");
    expect(left).toBeLessThan(centre);
    expect(centre).toBeLessThan(right);
  });

  it("shows the priority actions directly when the container is wide", async () => {
    renderReader("synth-p-1", {
      citedPageId: "synth-p-1",
      onOpenInLibrary: vi.fn(),
      onViewInLibrary: vi.fn(),
    });
    await screen.findByRole("heading", { name: "涨潮之前" });
    const observer = FakeResizeObserver.instances[0];
    act(() => observer.resize(1100));

    expect(
      screen.getByRole("button", { name: "Table of contents" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Full screen" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "View in knowledge base" }),
    ).toBeInTheDocument();
  });

  it("keeps the priority order when only part of the row fits", () => {
    const options = {
      mode: "reflow" as const,
      hasCitation: true,
      hasOpen: true,
      hasLibrary: true,
    };
    expect(ReaderHeaderFit.visible(420, options)).toEqual([]);
    expect(ReaderHeaderFit.visible(450, options)).toEqual(["citation"]);
    expect(ReaderHeaderFit.visible(1100, options)).toEqual([
      "citation",
      "mode",
      "toc",
      "layout",
      "open",
      "library",
    ]);
    // Fit width belongs to the original page, right after the contents.
    expect(
      ReaderHeaderFit.visible(1100, { ...options, mode: "original" }),
    ).toEqual(["citation", "mode", "toc", "fit", "layout", "open", "library"]);
  });
});

