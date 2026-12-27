// MIT-licensed project file (not derived from DeepTutor sources).
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect } from "vitest";
import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { readerTest as it } from "../helpers/reader";
import {
  BOOK_ID,
  CATALOG,
  openDrawer,
  pageInput,
  pageLabel,
  setupReaderDrawerCleanup,
  sourceWith,
} from "../helpers/reader-catalog-fixtures";

describe("the reader drawer with a catalog", () => {
  setupReaderDrawerCleanup();

  it("draws chapters, sections and the truncated row, and opens a section", async () => {
    const dataSource = sourceWith({ ...CATALOG, truncated: true });
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={dataSource}
        initialPageId="3"
        userId="learner-1"
      />,
    );
    openDrawer();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    // The catalog upgrades the same drawer after the page list's first paint.
    expect(
      await within(nav).findByRole("button", { name: "第一章 起点" }),
    ).toBeInTheDocument();
    expect(
      within(nav).getByRole("button", { name: "第一章 起点" }),
    ).toHaveAttribute("aria-current", "location");
    expect(
      within(nav).getByRole("button", { name: "第一节 概念" }),
    ).toBeInTheDocument();
    // Only the chapter at the reading position opens; the next chapter keeps
    // its sections folded until its own disclosure control is used.
    expect(
      within(nav).queryByRole("button", { name: "第三节 应用" }),
    ).toBeNull();
    expect(
      within(nav).getByRole("button", {
        name: "Show sections for 第二章 进阶",
      }),
    ).toHaveAttribute("aria-expanded", "false");
    expect(
      within(nav).getByText("Table of contents truncated"),
    ).toBeInTheDocument();

    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
    expect(pageLabel()).toBe("3/20");

    // Flush the loader's effects before paging: the URL-sync effect must not
    // still be pending when the drawer click changes the page.
    await act(async () => {
      await Promise.resolve();
    });
    fireEvent.click(within(nav).getByRole("button", { name: "第二节 方法" }));
    await waitFor(() => expect(pageLabel()).toBe("5/20"));
  });

  it("folds away every non-current chapter and opens one from its chevron", async () => {
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(CATALOG)}
        initialPageId="3"
        userId="chapter-fold"
      />,
    );
    openDrawer();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    await within(nav).findByRole("button", { name: "第二章 进阶" });
    expect(
      within(nav).getByRole("button", { name: "第一节 概念" }),
    ).toBeInTheDocument();
    expect(
      within(nav).getByRole("button", { name: "第二节 方法" }),
    ).toBeInTheDocument();
    expect(
      within(nav).queryByRole("button", { name: "第三节 应用" }),
    ).toBeNull();

    const disclosure = within(nav).getByRole("button", {
      name: "Show sections for 第二章 进阶",
    });
    expect(disclosure).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(disclosure);

    // The chevron only unfolds; the page stays where the learner was.
    expect(pageLabel()).toBe("3/20");
    expect(
      within(nav).getByRole("button", { name: "第三节 应用" }),
    ).toBeInTheDocument();
    expect(
      within(nav).getByRole("button", {
        name: "Hide sections for 第二章 进阶",
      }),
    ).toHaveAttribute("aria-expanded", "true");

    await act(async () => {
      await Promise.resolve();
    });
    fireEvent.click(within(nav).getByRole("button", { name: "第二章 进阶" }));
    await waitFor(() => expect(pageLabel()).toBe("10/20"));
    expect(
      within(nav).getByRole("button", { name: "第二章 进阶" }),
    ).toHaveAttribute("aria-current", "location");
    expect(
      within(nav).getByRole("button", { name: "第三节 应用" }),
    ).toHaveAttribute("aria-current", "page");
  });

  it("puts the chevron before the title and aligns chapters without sections", async () => {
    const payload = {
      source: "tree_catalog",
      page_count: 20,
      truncated: false,
      sections: [
        { title: "第一章 起点", level: 1, start_page: 1, end_page: 4 },
        { title: "第一节 概念", level: 2, start_page: 1, end_page: 2 },
        { title: "第二章 进阶", level: 1, start_page: 5, end_page: 12 },
        { title: "第二节 方法", level: 2, start_page: 5, end_page: 12 },
        { title: "第三章 附录", level: 1, start_page: 13, end_page: 20 },
      ],
    };
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(payload)}
        initialPageId="1"
        userId="chapter-chevron-order"
      />,
    );
    openDrawer();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    await within(nav).findByRole("button", { name: "第一章 起点" });

    // Like a standard tree view, the disclosure control comes first.
    const firstToggle = within(nav).getByRole("button", {
      name: "Hide sections for 第一章 起点",
    });
    const firstTitle = within(nav).getByRole("button", {
      name: "第一章 起点",
    });
    expect(firstTitle.previousElementSibling).toBe(firstToggle);

    const secondToggle = within(nav).getByRole("button", {
      name: "Show sections for 第二章 进阶",
    });
    const secondTitle = within(nav).getByRole("button", {
      name: "第二章 进阶",
    });
    expect(secondTitle.previousElementSibling).toBe(secondToggle);
    expect(secondToggle.querySelector("svg")).not.toHaveClass("rotate-90");
    expect(secondToggle.querySelector("svg")).toHaveClass(
      "motion-reduce:transition-none",
    );

    // A flat chapter reserves the same leading slot, so its title lines up
    // with chapters that do have a disclosure control.
    const flatTitle = within(nav).getByRole("button", {
      name: "第三章 附录",
    });
    const flatSpacer = flatTitle.previousElementSibling;
    expect(flatSpacer).not.toBeNull();
    expect(flatSpacer).toHaveClass("h-6", "w-6", "shrink-0");
    expect(secondToggle).toHaveClass("h-6", "w-6", "shrink-0");
    expect(flatSpacer?.tagName).toBe("SPAN");

    fireEvent.click(secondToggle);
    expect(
      within(nav).getByRole("button", { name: "第二节 方法" }),
    ).toBeInTheDocument();
    expect(secondToggle).toHaveAttribute("aria-expanded", "true");
    expect(secondToggle.querySelector("svg")).toHaveClass("rotate-90");
    expect(secondToggle.querySelector("svg")).toHaveClass(
      "motion-reduce:transition-none",
    );
  });

  it("toggles a chapter with the keyboard and keeps learner-expanded chapters open", async () => {
    const user = userEvent.setup();
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(CATALOG)}
        initialPageId="3"
        userId="chapter-keyboard"
      />,
    );
    openDrawer();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    await within(nav).findByRole("button", { name: "第二章 进阶" });
    const disclosure = within(nav).getByRole("button", {
      name: "Show sections for 第二章 进阶",
    });
    disclosure.focus();
    await user.keyboard("{Enter}");
    expect(
      within(nav).getByRole("button", { name: "第三节 应用" }),
    ).toBeInTheDocument();
    await user.keyboard(" ");
    expect(
      within(nav).queryByRole("button", { name: "第三节 应用" }),
    ).toBeNull();

    // Expand the second chapter by hand, then move the reading position into
    // it: the first chapter folds away, but the learner's choice survives.
    await user.click(
      within(nav).getByRole("button", {
        name: "Show sections for 第二章 进阶",
      }),
    );
    fireEvent.change(pageInput(), { target: { value: "12" } });
    fireEvent.keyDown(pageInput(), { key: "Enter" });
    await waitFor(() => expect(pageLabel()).toBe("12/20"));
    expect(
      within(nav).queryByRole("button", { name: "第一节 概念" }),
    ).toBeNull();
    expect(
      within(nav).getByRole("button", { name: "第三节 应用" }),
    ).toBeInTheDocument();

    // A chapter the learner opened is exempt from the automatic fold when the
    // reading position moves on.
    await user.click(
      within(nav).getByRole("button", {
        name: "Show sections for 第一章 起点",
      }),
    );
    fireEvent.change(pageInput(), { target: { value: "20" } });
    fireEvent.keyDown(pageInput(), { key: "Enter" });
    await waitFor(() => expect(pageLabel()).toBe("20/20"));
    expect(
      within(nav).getByRole("button", { name: "第一节 概念" }),
    ).toBeInTheDocument();
  });

  it("keeps a flat chapter catalog without disclosure controls", async () => {
    const payload = {
      source: "tree_catalog",
      page_count: 20,
      truncated: false,
      sections: [
        { title: "第一章 起点", level: 1, start_page: 1, end_page: 8 },
        { title: "第二章 进阶", level: 1, start_page: 10, end_page: 20 },
      ],
    };
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(payload)}
        initialPageId="3"
        userId="flat-chapters"
      />,
    );
    openDrawer();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    expect(
      await within(nav).findByRole("button", { name: "第一章 起点" }),
    ).toBeInTheDocument();
    expect(
      within(nav).getByRole("button", { name: "第二章 进阶" }),
    ).toBeInTheDocument();
    expect(
      document.querySelectorAll("[data-reader-toc-chapter-toggle]"),
    ).toHaveLength(0);
  });
});
