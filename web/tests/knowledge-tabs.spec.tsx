// MIT-licensed project file (not derived from DeepTutor sources).
import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { KnowledgeCatalog } from "@/features/ui-layout/tm/knowledge/catalog-model";
import {
  KnowledgeTabs,
  panelElementId,
  tabElementId,
} from "@/features/ui-layout/tm/knowledge/KnowledgeTabs";
import { initI18n } from "@/i18n/init";

import { rawCatalog, rawLibrary } from "./knowledge-fixtures";

initI18n("en");

const catalog = KnowledgeCatalog.fromResponse(
  rawCatalog({
    libraries: [
      rawLibrary({
        kb_id: "admin:kb:textbooks",
        name: "Textbooks",
        book_count: 14,
        ocr: { running: 2 },
      }),
      rawLibrary({
        kb_id: "user:kb:mine",
        name: "Mine",
        source: "user",
        read_only: false,
        book_count: 6,
      }),
    ],
  }),
  { isAdmin: false },
);

function Harness() {
  const tabs = catalog.tabs();
  const [active, setActive] = useState<string | null>(null);
  const activeTab = tabs.find((tab) => tab.id === active) ?? tabs[0];
  return (
    <>
      <KnowledgeTabs
        tabs={tabs}
        activeId={active}
        onSelect={setActive}
        idPrefix="kb"
      />
      <div
        role="tabpanel"
        id={panelElementId("kb", activeTab)}
        aria-labelledby={tabElementId("kb", activeTab)}
      />
    </>
  );
}

describe("KnowledgeTabs", () => {
  it("links tabs to one panel and gives one tab the Tab stop", () => {
    render(<Harness />);
    const tablist = screen.getByRole("tablist", { name: "Knowledge bases" });
    const tabs = screen.getAllByRole("tab");
    const panel = screen.getByRole("tabpanel");

    expect(tablist).toBeInTheDocument();
    expect(tabs.map((tab) => tab.getAttribute("aria-selected"))).toEqual([
      "true",
      "false",
      "false",
    ]);
    expect(tabs.map((tab) => tab.tabIndex)).toEqual([0, -1, -1]);
    expect(panel.getAttribute("aria-labelledby")).toBe(tabs[0].id);
    expect(panel.id).toBe(tabs[0].getAttribute("aria-controls"));
  });

  it("moves with arrows in a loop and keeps focus on the new tab", () => {
    render(<Harness />);
    const tablist = screen.getByRole("tablist");
    const tabs = screen.getAllByRole("tab");

    fireEvent.keyDown(tablist, { key: "ArrowRight" });
    expect(tabs[1]).toHaveFocus();
    expect(tabs[1].getAttribute("aria-selected")).toBe("true");
    expect(tabs[1].tabIndex).toBe(0);
    expect(screen.getByRole("tabpanel").getAttribute("aria-labelledby")).toBe(
      tabs[1].id,
    );

    fireEvent.keyDown(tablist, { key: "ArrowLeft" });
    fireEvent.keyDown(tablist, { key: "ArrowLeft" });
    expect(tabs[2]).toHaveFocus();

    fireEvent.keyDown(tablist, { key: "Home" });
    expect(tabs[0]).toHaveFocus();
    fireEvent.keyDown(tablist, { key: "End" });
    expect(tabs[2]).toHaveFocus();
  });

  it("names the book count and recognition state, not just a dot", () => {
    render(<Harness />);
    expect(
      screen.getByRole("tab", {
        name: /Textbooks, 14 books, Recognising 2/,
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("tab", { name: /All libraries, 20 books/ }),
    ).toBeInTheDocument();
  });

  it("calls queued work recognising in the tab label", () => {
    const pending = KnowledgeCatalog.fromResponse(
      rawCatalog({
        libraries: [
          rawLibrary({
            kb_id: "admin:kb:queued",
            name: "Queued",
            book_count: 2,
            ocr: { queued: 2 },
          }),
        ],
      }),
      { isAdmin: false },
    );
    render(
      <KnowledgeTabs
        tabs={pending.tabs()}
        activeId={null}
        onSelect={() => {}}
        idPrefix="kb"
      />,
    );

    expect(
      screen.getByRole("tab", { name: /Queued, 2 books, Recognising 2/ }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/Queued for recognition/),
    ).not.toBeInTheDocument();
  });

  it("does not show a book count for an unavailable library", () => {
    const unavailable = KnowledgeCatalog.fromResponse(
      rawCatalog({
        libraries: [
          rawLibrary({
            kb_id: "admin:kb:unavailable",
            name: "Temporarily closed",
            available: false,
            book_count: 0,
          }),
        ],
      }),
      { isAdmin: false },
    );

    render(
      <KnowledgeTabs
        tabs={unavailable.tabs()}
        activeId={null}
        onSelect={() => {}}
        idPrefix="kb"
      />,
    );

    const tab = screen.getByRole("tab", { name: /Temporarily closed/ });
    expect(tab).toHaveTextContent("Unavailable");
    expect(tab).not.toHaveTextContent("0 books");
    expect(tab).toHaveAttribute("aria-label", "Temporarily closed, Unavailable");
  });
});

describe("KnowledgeTabs overflow", () => {
  const many = KnowledgeCatalog.fromResponse(
    rawCatalog({
      libraries: Array.from({ length: 8 }, (_, index) =>
        rawLibrary({
          kb_id: `admin:kb:lib${index}`,
          name: `Library ${index}`,
          book_count: index + 1,
        }),
      ),
    }),
    { isAdmin: false },
  );

  /**
   * jsdom has no layout. Give the row a 300px viewport over 900px of tabs,
   * with a writable scroll offset, so the component sees an overflowing row.
   */
  function fakeGeometry(list: HTMLElement) {
    let scrollLeft = 0;
    Object.defineProperty(list, "clientWidth", { value: 300 });
    Object.defineProperty(list, "scrollWidth", { value: 900 });
    Object.defineProperty(list, "scrollLeft", {
      configurable: true,
      get: () => scrollLeft,
      set: (value: number) => {
        scrollLeft = Math.max(0, Math.min(600, value));
      },
    });
    Object.defineProperty(list, "scrollBy", {
      value: ({ left }: { left: number }) => {
        list.scrollLeft += left;
        fireEvent.scroll(list);
      },
    });
  }

  function OverflowHarness() {
    const [active, setActive] = useState<string | null>(null);
    return (
      <KnowledgeTabs
        tabs={many.tabs()}
        activeId={active}
        onSelect={setActive}
        idPrefix="kb"
      />
    );
  }

  it("shows an arrow on the cut edge and scrolls every tab into reach", () => {
    render(<OverflowHarness />);
    const tablist = screen.getByRole("tablist");
    fakeGeometry(tablist);
    fireEvent.scroll(tablist);

    // Every library is a real tab in the row, none dropped.
    expect(screen.getAllByRole("tab")).toHaveLength(9);
    expect(screen.queryByTestId("kn-tabs-arrow-start")).toBeNull();
    const end = screen.getByTestId("kn-tabs-arrow-end");
    // The arrows are pointer affordances, not extra tab stops or tabs.
    expect(end).toHaveAttribute("tabindex", "-1");
    expect(end).toHaveAttribute("aria-hidden", "true");

    // The arrow sits in its own gutter after the scrolling viewport, never
    // inside it, so it cannot be drawn over a tab.
    expect(tablist.contains(end)).toBe(false);
    expect(end.parentElement).toBe(tablist.parentElement);
    expect(
      tablist.compareDocumentPosition(end) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();

    fireEvent.click(end);
    expect(tablist.scrollLeft).toBe(240);
    const start = screen.getByTestId("kn-tabs-arrow-start");
    expect(tablist.contains(start)).toBe(false);
    expect(start.parentElement).toBe(tablist.parentElement);
    expect(
      tablist.compareDocumentPosition(start) &
        Node.DOCUMENT_POSITION_PRECEDING,
    ).toBeTruthy();

    fireEvent.click(screen.getByTestId("kn-tabs-arrow-end"));
    fireEvent.click(screen.getByTestId("kn-tabs-arrow-end"));
    expect(tablist.scrollLeft).toBe(600);
    expect(screen.queryByTestId("kn-tabs-arrow-end")).toBeNull();

    fireEvent.click(screen.getByRole("tab", { name: /^Library 7,/ }));
    expect(
      screen.getByRole("tab", { name: /^Library 7,/ }),
    ).toHaveAttribute("aria-selected", "true");
  });

  it("scrolls a selected tab past the edge back into the row", async () => {
    render(<OverflowHarness />);
    const tablist = screen.getByRole("tablist");
    fakeGeometry(tablist);
    const last = screen.getByRole("tab", { name: /^Library 7,/ });
    tablist.getBoundingClientRect = () =>
      ({ left: 0, right: 300 }) as DOMRect;
    last.getBoundingClientRect = () =>
      ({ left: 820, right: 900 }) as DOMRect;

    fireEvent.keyDown(tablist, { key: "End" });

    await waitFor(() => expect(tablist.scrollLeft).toBeGreaterThan(0));
    expect(last).toHaveAttribute("aria-selected", "true");
  });

  it("shows no arrow when every tab fits", () => {
    render(<OverflowHarness />);
    const tablist = screen.getByRole("tablist");
    Object.defineProperty(tablist, "clientWidth", { value: 900 });
    Object.defineProperty(tablist, "scrollWidth", { value: 900 });
    fireEvent.scroll(tablist);
    expect(screen.queryByTestId("kn-tabs-arrow-start")).toBeNull();
    expect(screen.queryByTestId("kn-tabs-arrow-end")).toBeNull();
  });
});
