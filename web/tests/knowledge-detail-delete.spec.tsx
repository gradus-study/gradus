// MIT-licensed project file (not derived from DeepTutor sources).
/** Book detail confirms deletion and restores focus when it is cancelled. */

import { createRef } from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";
import {
  KnowledgeCatalog, LibraryPermissions,
} from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeBookDetail } from "@/features/ui-layout/tm/knowledge/KnowledgeBookDetail";
import { OcrQueueFile, OcrQueueIndex } from "@/features/ui-layout/tm/knowledge/ocr-queue-model";
import { rawBook, rawCatalog, rawLibrary, rawQueueFile } from "./knowledge-fixtures";
import { device, ownCatalog } from "./helpers/knowledge-detail";

vi.mock("@/hooks/useDevice", async () => (await import("./helpers/knowledge-detail")).deviceModule());

describe("KnowledgeBookDetail", () => {
  beforeEach(() => {
    device.desktop = true;
  });

  it("confirms in place before deleting and calls the delete handler", async () => {
    const user = userEvent.setup();
    const catalog = ownCatalog();
    const onDeleted = vi.fn().mockResolvedValue(undefined);
    const onClose = vi.fn();
    render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={onClose}
        onDeleted={onDeleted}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Delete this book" }));
    expect(
      screen.getByText('Delete this book from "Mine"?'),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Delete" }));
    expect(onDeleted).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("deletes a failed upload through its queue row with the same confirm", async () => {
    const user = userEvent.setup();
    const catalog = ownCatalog();
    const index = OcrQueueIndex.fromEntries(
      OcrQueueFile.list("user:kb:mine", {
        files: [
          rawQueueFile({
            kb_name: "Mine",
            name: "control.pdf",
            state: "failed_or_manual",
          }),
        ],
      }),
    );
    const queueStatus = index.statusFor("user:kb:mine", catalog.items[0]);
    const onDeleted = vi.fn().mockResolvedValue(undefined);
    const onDeleteFailed = vi.fn().mockResolvedValue(undefined);
    const onClose = vi.fn();
    render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        queue={queueStatus}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={onClose}
        onDeleted={onDeleted}
        onDeleteFailed={onDeleteFailed}
        onReupload={vi.fn()}
      />,
    );

    expect(
      screen.getByRole("button", { name: "Re-upload" }),
    ).toBeInTheDocument();
    const trigger = screen.getByRole("button", {
      name: "Delete this failed upload",
    });
    expect(trigger).toHaveTextContent("Delete");
    await user.click(trigger);

    expect(
      screen.getByText(
        'Delete "Automatic Control: Principles" from the OCR queue?',
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();

    await user.keyboard("{Escape}");
    expect(
      screen.queryByText(
        'Delete "Automatic Control: Principles" from the OCR queue?',
      ),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Delete this failed upload" }),
    ).toHaveFocus();
    expect(onDeleteFailed).not.toHaveBeenCalled();

    await user.click(
      screen.getByRole("button", { name: "Delete this failed upload" }),
    );
    await user.click(screen.getByRole("button", { name: "Delete" }));

    expect(onDeleteFailed).toHaveBeenCalledTimes(1);
    expect(onDeleted).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("restores the action row and focuses Delete after Cancel", async () => {
    const user = userEvent.setup();
    const catalog = ownCatalog();
    const onDeleted = vi.fn();
    const href = "/learning/reader/kb1.book.page";
    render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        readerHref={href}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={onDeleted}
      />,
    );

    const trigger = screen.getByRole("button", { name: "Delete this book" });
    await user.click(trigger);
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(onDeleted).not.toHaveBeenCalled();
    expect(
      screen.queryByText('Delete this book from "Mine"?'),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Read" })).toHaveAttribute(
      "href",
      href,
    );
    expect(
      screen.getByRole("button", { name: "Delete this book" }),
    ).toHaveFocus();
  });

  it("cancels the confirmation on Escape and focuses Delete", async () => {
    const user = userEvent.setup();
    const catalog = ownCatalog();
    const onClose = vi.fn();
    render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={onClose}
        onDeleted={vi.fn()}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Delete this book" }));
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await user.keyboard("{Escape}");

    expect(
      screen.queryByText('Delete this book from "Mine"?'),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Delete this book" }),
    ).toHaveFocus();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("hides the delete control for non-admins", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [rawBook()],
        libraries: [rawLibrary()],
      }),
      { isAdmin: false },
    );
    render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );

    expect(
      screen.queryByRole("button", { name: "Delete this book" }),
    ).not.toBeInTheDocument();
  });
});
