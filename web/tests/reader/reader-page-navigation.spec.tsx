// MIT-licensed project file (not derived from DeepTutor sources).
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect } from "vitest";
import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { LocalReaderLayoutStore } from "@/lib/reader";
import { readerTest as it } from "../helpers/reader";
import {
  BOOK_ID,
  CATALOG,
  LONG_CATALOG,
  openDrawer,
  pageInput,
  pageLabel,
  setupReaderDrawerCleanup,
  sourceWith,
} from "../helpers/reader-catalog-fixtures";

describe("the reader drawer with a catalog", () => {
  setupReaderDrawerCleanup();

  it("mounts the desktop full-page reader with the drawer closed and opens it from the header", async () => {
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(CATALOG)}
        initialPageId="1"
        userId="drawer-closed-at-mount"
      />,
    );
    await waitFor(() => expect(pageLabel()).toBe("1/20"));

    const toggle = screen.getByRole("button", { name: "Table of contents" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(document.querySelector("[data-reader-toc]")).toBeNull();
    expect(
      screen.queryByRole("navigation", { name: "Table of contents" }),
    ).toBeNull();

    fireEvent.click(toggle);
    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    expect(nav).toBeInTheDocument();
    expect(toggle).toHaveAttribute("aria-expanded", "true");
  });

  it("jumps to 200 on Enter and marks the chapter and section in the drawer", async () => {
    const user = userEvent.setup();
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(LONG_CATALOG)}
        initialPageId="1"
        userId="scroll-jump"
      />,
    );
    openDrawer();
    await waitFor(() => expect(pageLabel()).toBe("1/290"));

    const input = pageInput();
    await user.click(input);
    // Focusing selects the current number, so typing replaces it.
    expect(input.selectionStart).toBe(0);
    expect(input.selectionEnd).toBe(input.value.length);
    await user.keyboard("200{Enter}");

    await waitFor(() => expect(pageLabel()).toBe("200/290"));
    const nav = screen.getByRole("navigation", { name: "Table of contents" });
    const chapter = await within(nav).findByRole("button", {
      name: "第二章 进阶",
    });
    await waitFor(() =>
      expect(chapter).toHaveAttribute("aria-current", "location"),
    );
    expect(
      within(nav).getByRole("button", { name: "第二节 方法" }),
    ).toHaveAttribute("aria-current", "page");
    // The chapter that gained the reading position opened on its own; the one
    // that lost it folded back to its title.
    expect(
      within(nav).queryByRole("button", { name: "第一节 概念" }),
    ).toBeNull();
    expect(
      within(nav).getByRole("button", {
        name: "Show sections for 第一章 起点",
      }),
    ).toHaveAttribute("aria-expanded", "false");
    expect(
      within(nav).getByRole("button", {
        name: "Hide sections for 第二章 进阶",
      }),
    ).toHaveAttribute("aria-expanded", "true");
    // The header always names only the book; the chapter lives in the drawer.
    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
  });

  it("clamps a typed page above the book to the last page", async () => {
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(LONG_CATALOG)}
        initialPageId="1"
        userId="clamped-jump"
      />,
    );
    openDrawer();
    await waitFor(() => expect(pageLabel()).toBe("1/290"));

    fireEvent.change(pageInput(), { target: { value: "9999" } });
    fireEvent.keyDown(pageInput(), { key: "Enter" });
    await waitFor(() => expect(pageLabel()).toBe("290/290"));
  });

  it("reverts non-numeric text, Escape and blur to the current page", async () => {
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(LONG_CATALOG)}
        initialPageId="1"
        userId="reverted-jump"
      />,
    );
    openDrawer();
    await waitFor(() => expect(pageLabel()).toBe("1/290"));

    fireEvent.change(pageInput(), { target: { value: "abc" } });
    fireEvent.keyDown(pageInput(), { key: "Enter" });
    expect(pageInput().value).toBe("1");
    expect(pageLabel()).toBe("1/290");

    fireEvent.change(pageInput(), { target: { value: "15" } });
    fireEvent.keyDown(pageInput(), { key: "Escape" });
    expect(pageInput().value).toBe("1");

    fireEvent.change(pageInput(), { target: { value: "22" } });
    fireEvent.blur(pageInput());
    expect(pageInput().value).toBe("1");
    expect(pageLabel()).toBe("1/290");
  });

  it("has no page-jump row in the drawer", async () => {
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(CATALOG)}
        initialPageId="1"
        userId="drawer-no-jump"
      />,
    );
    openDrawer();
    await screen.findByRole("navigation", { name: "Table of contents" });
    const drawer = document.querySelector<HTMLElement>("[data-reader-toc]");
    expect(drawer).not.toBeNull();
    expect(drawer?.querySelector("[data-reader-toc-jump]")).toBeNull();
    expect(
      within(drawer as HTMLElement).queryByText("Jump to page"),
    ).toBeNull();
    expect(
      within(drawer as HTMLElement).queryByRole("button", { name: "Go" }),
    ).toBeNull();
  });

  it("jumps to a typed page in paged mode and submits with Enter", async () => {
    new LocalReaderLayoutStore().save("paged-jump", BOOK_ID, "paged");
    const user = userEvent.setup();
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(CATALOG)}
        initialPageId="1"
        userId="paged-jump"
      />,
    );
    await waitFor(() => expect(pageLabel()).toBe("1/20"));

    await user.type(pageInput(), "7{Enter}");
    await waitFor(() => expect(pageLabel()).toBe("7/20"));
  });
});
