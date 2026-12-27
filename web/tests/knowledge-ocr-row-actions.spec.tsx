// MIT-licensed project file (not derived from DeepTutor sources).
/** OCR rows open details and expose upload or delete actions accessibly. */

import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";
import {
  KnowledgeBookRows, OcrQueueFile, OcrQueueIndex,
} from "@/features/ui-layout/tm/knowledge/ocr-queue-model";
import { initI18n } from "@/i18n/init";
import { rawQueueFile } from "./knowledge-fixtures";
import { KB_ID, catalogWith, queueWith, renderList } from "./helpers/knowledge-ocr-queue";

initI18n("en");

describe("KnowledgeBookList incremental OCR state", () => {
  it("opens the detail from anywhere on the row", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    const view = renderList(catalogWith(), queueWith([]), { onOpen });

    const row = view.container.querySelector(".kn-row") as HTMLElement;
    expect(row).not.toBeNull();
    const rowButton = within(row).getByRole("button", {
      name: /Automatic Control/,
    });
    await user.click(row);
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(onOpen.mock.calls[0][1]).toBe(rowButton);
  });

  it("does not open the detail when Re-upload is clicked", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    const onReupload = vi.fn();
    renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "failed_or_manual" })]),
      { onOpen, onReupload },
    );

    await user.click(screen.getByRole("button", { name: "Re-upload" }));
    expect(onReupload).toHaveBeenCalledTimes(1);
    expect(onOpen).not.toHaveBeenCalled();
  });

  it("confirms before deleting a failed upload from the row", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    const onDeleteFailed = vi.fn().mockResolvedValue(undefined);
    const view = renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "failed_or_manual" })]),
      { onOpen, onDeleteFailed },
    );

    const trigger = screen.getByRole("button", {
      name: "Delete this failed upload",
    });
    expect(trigger).toHaveTextContent("Delete");
    await user.click(trigger);

    expect(onDeleteFailed).not.toHaveBeenCalled();
    expect(
      screen.getByText(
        'Delete "Automatic Control" from the OCR queue?',
      ),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onDeleteFailed).not.toHaveBeenCalled();
    expect(
      screen.queryByText(
        'Delete "Automatic Control" from the OCR queue?',
      ),
    ).not.toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: "Delete this failed upload" }),
    );
    await user.click(screen.getByRole("button", { name: "Delete" }));
    expect(onDeleteFailed).toHaveBeenCalledTimes(1);
    expect(onDeleteFailed.mock.calls[0][0].book.fileName).toBe("control.pdf");
    expect(onOpen).not.toHaveBeenCalled();
    view.unmount();

    renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "failed_or_manual" })]),
      { onDeleteFailed, canDeleteFailed: () => false },
    );
    expect(
      screen.queryByRole("button", { name: "Delete this failed upload" }),
    ).not.toBeInTheDocument();
  });

  it("cancels the row confirmation on Escape and returns focus to Delete", async () => {
    const user = userEvent.setup();
    const onDeleteFailed = vi.fn().mockResolvedValue(undefined);
    renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "failed_or_manual" })]),
      { onDeleteFailed },
    );

    await user.click(
      screen.getByRole("button", { name: "Delete this failed upload" }),
    );
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();

    await user.keyboard("{Escape}");

    expect(
      screen.queryByText(
        'Delete "Automatic Control" from the OCR queue?',
      ),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Delete this failed upload" }),
    ).toHaveFocus();
    expect(onDeleteFailed).not.toHaveBeenCalled();
  });

  it("shows Delete failed only when the delete request itself fails", async () => {
    const user = userEvent.setup();
    const onDeleteFailed = vi.fn().mockRejectedValue(new Error("405"));
    renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "failed_or_manual" })]),
      { onDeleteFailed },
    );

    await user.click(
      screen.getByRole("button", { name: "Delete this failed upload" }),
    );
    await user.click(screen.getByRole("button", { name: "Delete" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Delete failed");
  });

  it("opens the detail with Enter or Space on the focused row", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    renderList(catalogWith(), queueWith([]), { onOpen });

    const row = screen.getByRole("button", { name: /Automatic Control/ });
    row.focus();
    await user.keyboard("{Enter}");
    expect(onOpen).toHaveBeenCalledTimes(1);

    onOpen.mockClear();
    await user.keyboard(" ");
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it("shows an admin error line only when the server sent one", () => {
    const withError = renderList(
      catalogWith(),
      queueWith([
        rawQueueFile({
          state: "failed_or_manual",
          error: "parser said no",
        }),
      ]),
    );
    const line = screen.getByText("parser said no");
    expect(line).toHaveClass("kn-row-error");
    expect(line).toHaveAttribute("title", "parser said no");
    withError.unmount();

    renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "failed_or_manual" })]),
    );
    expect(screen.queryByText("parser said no")).not.toBeInTheDocument();
  });

  it("puts a just-queued file the catalogue has not listed at the top", () => {
    const catalog = catalogWith();
    const view = renderList(
      catalog,
      queueWith([
        rawQueueFile({
          file_id: "fresh",
          name: "fresh.pdf",
          state: "queued",
          updated_at: 20,
        }),
      ]),
    );

    expect(view.merged.pending).toHaveLength(1);
    const first = view.container.querySelector(".kn-row-item");
    expect(first).toHaveTextContent("fresh.pdf");
    expect(first).toHaveTextContent("Queued for recognition");
    expect(screen.getByText("Automatic Control")).toBeInTheDocument();
  });

  it("still lists a pending upload when the catalogue has no books yet", () => {
    const catalog = catalogWith([], 0);
    renderList(
      catalog,
      queueWith([
        rawQueueFile({
          file_id: "fresh",
          name: "fresh.pdf",
          state: "ocr_running",
        }),
      ]),
    );

    expect(
      screen.queryByText("No books in this library yet"),
    ).not.toBeInTheDocument();
    expect(screen.getByText("fresh.pdf")).toBeInTheDocument();
    expect(screen.getByText("Recognising")).toBeInTheDocument();
  });

  it("keeps a just-uploaded row inside the tab's own library", () => {
    const index = OcrQueueIndex.fromEntries([
      ...OcrQueueFile.list(KB_ID, {
        files: [
          rawQueueFile({ file_id: "here", name: "here.pdf", state: "queued" }),
        ],
      }),
      ...OcrQueueFile.list("admin:kb:elsewhere", {
        files: [
          rawQueueFile({
            file_id: "there",
            name: "there.pdf",
            state: "queued",
          }),
        ],
      }),
    ]);
    const catalog = catalogWith();

    const scoped = KnowledgeBookRows.build(catalog, index, {
      allTab: false,
      kbId: KB_ID,
    });
    expect(scoped.pending.map((row) => row.title)).toEqual(["here.pdf"]);

    const all = KnowledgeBookRows.build(catalog, index, { allTab: true });
    expect(all.pending.map((row) => row.title).sort()).toEqual([
      "here.pdf",
      "there.pdf",
    ]);
  });

  it("lists an excluded book exactly as the catalogue does", () => {
    const view = renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "excluded" })]),
    );

    expect(view.merged.rows).toHaveLength(1);
    expect(screen.getByText("Automatic Control")).toBeInTheDocument();
    expect(view.container.querySelector(".kn-status")).toBeNull();
    expect(screen.queryByText("Excluded")).not.toBeInTheDocument();
  });
});
