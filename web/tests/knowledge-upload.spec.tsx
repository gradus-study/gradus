// MIT-licensed project file (not derived from DeepTutor sources).
import { createRef } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  getKnowledgeUploadPolicy,
  uploadKnowledgeBaseFiles,
} from "@/features/knowledge/api/client";
import { KnowledgeCatalog } from "@/features/ui-layout/tm/knowledge/catalog-model";
import { TmUploadDialog } from "@/features/ui-layout/tm/knowledge/TmUploadDialog";
import { initI18n } from "@/i18n/init";

import { recordToasts } from "./helpers/toasts";
import { rawCatalog, rawLibrary } from "./knowledge-fixtures";

vi.mock("@/features/knowledge/api/client", () => ({
  getKnowledgeUploadPolicy: vi.fn(),
  uploadKnowledgeBaseFiles: vi.fn(),
}));

initI18n("en");

const catalog = KnowledgeCatalog.fromResponse(
  rawCatalog({
    libraries: [
      rawLibrary({
        kb_id: "user:kb:mine",
        name: "Mine",
        source: "user",
        read_only: false,
      }),
      rawLibrary({
        kb_id: "user:kb:notes",
        name: "Notes",
        source: "user",
        read_only: false,
      }),
    ],
  }),
  { isAdmin: false },
);

const policy = {
  extensions: [".pdf"],
  accept: ".pdf",
  max_file_size_bytes: 10 * 1024 * 1024,
  allow_any_extension: false,
};

describe("TmUploadDialog", () => {
  let toasts: ReturnType<typeof recordToasts>;
  beforeEach(() => {
    toasts = recordToasts();
    vi.mocked(getKnowledgeUploadPolicy).mockResolvedValue(policy);
    vi.mocked(uploadKnowledgeBaseFiles).mockResolvedValue({});
  });

  it("lists only the writable targets and uploads to the chosen one", async () => {
    const user = userEvent.setup();
    const onUploaded = vi.fn();
    const { container } = render(
      <TmUploadDialog
        libraries={catalog.libraries}
        defaultLibraryId="user:kb:notes"
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onUploaded={onUploaded}
      />,
    );

    expect(screen.getAllByRole("option").map((option) => option.textContent)).toEqual([
      "Mine",
      "Notes",
    ]);
    expect((screen.getByRole("combobox") as HTMLSelectElement).value).toBe(
      "user:kb:notes",
    );

    const file = new File(["synthetic"], "control.pdf", {
      type: "application/pdf",
    });
    fireEvent.change(container.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [file] },
    });
    await user.click(screen.getByRole("button", { name: "Upload" }));

    expect(uploadKnowledgeBaseFiles).toHaveBeenCalledWith("user:kb:notes", [file]);
    expect(onUploaded).toHaveBeenCalledWith(1, "user:kb:notes");
    expect(toasts.messages()).toEqual([]);
  });

  it("toasts one skipped duplicate with the original title", async () => {
    const user = userEvent.setup();
    vi.mocked(uploadKnowledgeBaseFiles).mockResolvedValue({
      files: [],
      ocr_queue: [],
      skipped_files: [
        {
          filename: "copy.pdf",
          book_id: null,
          document_key: "control.pdf",
          title: "Control Systems",
          state: "library",
        },
      ],
    });
    const onUploaded = vi.fn();
    const { container } = render(
      <TmUploadDialog
        libraries={catalog.libraries}
        defaultLibraryId="user:kb:mine"
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onUploaded={onUploaded}
      />,
    );

    const file = new File(["synthetic"], "copy.pdf", {
      type: "application/pdf",
    });
    fireEvent.change(container.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [file] },
    });
    await user.click(screen.getByRole("button", { name: "Upload" }));

    expect(toasts.messages()).toEqual([
      "“Control Systems” is already in this library; not uploaded again",
    ]);
    expect(onUploaded).toHaveBeenCalledWith(0, "user:kb:mine");
  });

  it("toasts a short list when several files were skipped", async () => {
    const user = userEvent.setup();
    vi.mocked(uploadKnowledgeBaseFiles).mockResolvedValue({
      files: ["fresh.pdf"],
      ocr_queue: [],
      skipped_files: [
        {
          filename: "one.pdf",
          book_id: null,
          document_key: "one.pdf",
          title: "First Book",
          state: "library",
        },
        {
          filename: "two.pdf",
          book_id: "queued-id",
          document_key: null,
          title: "Second Book",
          state: "queued",
        },
      ],
    });
    const onUploaded = vi.fn();
    const { container } = render(
      <TmUploadDialog
        libraries={catalog.libraries}
        defaultLibraryId="user:kb:mine"
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onUploaded={onUploaded}
      />,
    );

    const files = [
      new File(["a"], "one.pdf", { type: "application/pdf" }),
      new File(["b"], "two.pdf", { type: "application/pdf" }),
      new File(["c"], "fresh.pdf", { type: "application/pdf" }),
    ];
    fireEvent.change(container.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files },
    });
    await user.click(screen.getByRole("button", { name: "Upload" }));

    expect(toasts.messages()).toEqual([
      "These files are already in this library; not uploaded again: First Book · Second Book",
    ]);
    expect(onUploaded).toHaveBeenCalledWith(1, "user:kb:mine");
  });

  it("counts a queued PDF once when the response lists it twice", async () => {
    const user = userEvent.setup();
    vi.mocked(uploadKnowledgeBaseFiles).mockResolvedValue({
      files: ["fresh.pdf"],
      ocr_queue: [{ name: "fresh.pdf", upload_status: "queued" }],
      skipped_files: [],
    });
    const onUploaded = vi.fn();
    const { container } = render(
      <TmUploadDialog
        libraries={catalog.libraries}
        defaultLibraryId="user:kb:mine"
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onUploaded={onUploaded}
      />,
    );

    const file = new File(["pdf"], "fresh.pdf", {
      type: "application/pdf",
    });
    fireEvent.change(container.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [file] },
    });
    await user.click(screen.getByRole("button", { name: "Upload" }));

    expect(onUploaded).toHaveBeenCalledWith(1, "user:kb:mine");
    expect(toasts.messages()).toEqual([]);
  });

  it("keeps the dialog open with a plain error when the upload fails", async () => {
    const user = userEvent.setup();
    vi.mocked(uploadKnowledgeBaseFiles).mockRejectedValue(new Error("413"));
    const onUploaded = vi.fn();
    const { container } = render(
      <TmUploadDialog
        libraries={catalog.libraries}
        defaultLibraryId="user:kb:mine"
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onUploaded={onUploaded}
      />,
    );

    const file = new File(["synthetic"], "control.pdf", {
      type: "application/pdf",
    });
    fireEvent.change(container.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [file] },
    });
    await user.click(screen.getByRole("button", { name: "Upload" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Upload failed");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(onUploaded).not.toHaveBeenCalled();
  });
});
