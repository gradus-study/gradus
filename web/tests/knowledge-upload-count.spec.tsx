// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { invalidateKnowledgeCaches } from "@/features/knowledge/api/catalog";
import { TmKnowledgePage } from "@/features/ui-layout/tm/knowledge/TmKnowledgePage";
import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

import { rawCatalog, rawLibrary } from "./knowledge-fixtures";

const nav = vi.hoisted(() => ({
  kbName: null as string | null,
  search: "",
  pathname: "/knowledge-bases",
  replace: vi.fn(),
  push: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: nav.replace, push: nav.push }),
  usePathname: () => nav.pathname,
  useSearchParams: () => new URLSearchParams(nav.search),
  useParams: () => (nav.kbName ? { kbName: nav.kbName } : {}),
}));

initI18n("en");

describe("the uploaded notice", () => {
  let uploadResponse: Record<string, unknown>;

  beforeEach(() => {
    invalidateAuthStatusCache();
    invalidateKnowledgeCaches();
    nav.kbName = null;
    nav.search = "";
    nav.pathname = "/knowledge-bases";
    nav.replace.mockReset();
    uploadResponse = { files: ["a.pdf", "b.pdf"], ocr_queue: [] };

    stubFetch((req) => {
      if (req.pathname === "/api/auth/status") {
        return jsonResponse({
          enabled: true,
          authenticated: true,
          role: "user",
          user_id: "u1",
        });
      }
      if (req.pathname === "/api/kb-catalog/books") {
        return jsonResponse(
          rawCatalog({
            total: 0,
            items: [],
            libraries: [
              rawLibrary({
                kb_id: "user:kb:mine",
                name: "Mine",
                source: "user",
                read_only: false,
                book_count: 0,
              }),
            ],
          }),
        );
      }
      if (req.pathname.endsWith("/ocr-queue")) {
        return jsonResponse({ files: [] });
      }
      if (req.pathname === "/api/knowledge-bases/supported-file-types") {
        return jsonResponse({
          extensions: [".pdf"],
          accept: ".pdf",
          max_file_size_bytes: 50 * 1024 * 1024,
        });
      }
      if (req.pathname.endsWith("/upload") && req.method === "POST") {
        return jsonResponse(uploadResponse);
      }
      return undefined;
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    invalidateAuthStatusCache();
    invalidateKnowledgeCaches();
  });

  async function submitDialogFiles(
    user: ReturnType<typeof userEvent.setup>,
    files: File[],
  ) {
    const dialog = await screen.findByRole("dialog", { name: "Upload" });
    const fileInput = dialog.querySelector<HTMLInputElement>(
      'input[type="file"]:not([webkitdirectory])',
    )!;
    fireEvent.change(fileInput, { target: { files } });
    await user.click(within(dialog).getByRole("button", { name: "Upload" }));
  }

  it("clears the notice when a later upload skipped every file", async () => {
    const user = userEvent.setup();
    render(<TmKnowledgePage />);

    await user.click(await screen.findByRole("button", { name: "Upload" }));
    await submitDialogFiles(user, [
      new File(["one"], "a.pdf", { type: "application/pdf" }),
      new File(["two"], "b.pdf", { type: "application/pdf" }),
    ]);
    expect(
      await screen.findByText("Uploaded 2 files. Recognition is running."),
    ).toBeInTheDocument();

    uploadResponse = {
      files: [],
      ocr_queue: [],
      skipped_files: [
        {
          filename: "a.pdf",
          book_id: null,
          document_key: null,
          title: "a.pdf",
          state: "ready",
        },
      ],
    };
    await user.click(screen.getByRole("button", { name: "Upload" }));
    await submitDialogFiles(user, [
      new File(["one"], "a.pdf", { type: "application/pdf" }),
    ]);

    expect(
      screen.queryByText(/Uploaded \d+ files\. Recognition is running\./),
    ).not.toBeInTheDocument();
  });

  it("reports how many files were accepted", async () => {
    const user = userEvent.setup();
    render(<TmKnowledgePage />);

    await user.click(await screen.findByRole("button", { name: "Upload" }));
    await submitDialogFiles(user, [
      new File(["one"], "a.pdf", { type: "application/pdf" }),
      new File(["two"], "b.pdf", { type: "application/pdf" }),
    ]);

    expect(
      await screen.findByText("Uploaded 2 files. Recognition is running."),
    ).toBeInTheDocument();
  });
});
