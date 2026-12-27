// MIT-licensed project file (not derived from DeepTutor sources).
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { invalidateKnowledgeCaches } from "@/features/knowledge/api/catalog";
import { TmKnowledgePage } from "@/features/ui-layout/tm/knowledge/TmKnowledgePage";
import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

import {
  rawBook,
  rawCatalog,
  rawLibrary,
  rawQueueFile,
} from "./knowledge-fixtures";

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

describe("the upload dialog's target library", () => {
  beforeEach(() => {
    invalidateAuthStatusCache();
    invalidateKnowledgeCaches();
    nav.kbName = null;
    nav.search = "";
    nav.pathname = "/knowledge-bases";
    nav.replace.mockReset();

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
            total: 2,
            items: [
              rawBook({
                book_id: "b-mine",
                kb_id: "user:kb:mine",
                kb_name: "Mine",
                kb_source: "user",
                file_name: "mine.pdf",
                document_key: "raw/mine.pdf",
                title: "My Book",
              }),
              rawBook({
                book_id: "b-notes",
                kb_id: "user:kb:notes",
                kb_name: "Notes",
                kb_source: "user",
                file_name: "control.pdf",
                document_key: "raw/control.pdf",
              }),
            ],
            libraries: [
              rawLibrary({
                kb_id: "user:kb:mine",
                name: "Mine",
                source: "user",
                read_only: false,
                book_count: 1,
              }),
              rawLibrary({
                kb_id: "user:kb:notes",
                name: "Notes",
                source: "user",
                read_only: false,
                book_count: 1,
              }),
            ],
          }),
        );
      }
      const queueMatch = req.pathname.match(
        /^\/api\/knowledge-bases\/([^/]+)\/ocr-queue$/,
      );
      if (queueMatch) {
        const kbRef = decodeURIComponent(queueMatch[1]);
        return jsonResponse({
          files:
            kbRef === "user:kb:notes"
              ? [
                  rawQueueFile({
                    kb_name: "Notes",
                    name: "control.pdf",
                    state: "failed_or_manual",
                  }),
                ]
              : [],
        });
      }
      if (req.pathname === "/api/knowledge-bases/supported-file-types") {
        return jsonResponse({
          extensions: [".pdf"],
          accept: ".pdf",
          max_file_size_bytes: 50 * 1024 * 1024,
        });
      }
      return undefined;
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    invalidateAuthStatusCache();
    invalidateKnowledgeCaches();
  });

  it("drops the re-uploaded row when the dialog is cancelled", async () => {
    const user = userEvent.setup();
    nav.search = "kb=user%3Akb%3Anotes";
    const { rerender } = render(<TmKnowledgePage />);

    await user.click(await screen.findByRole("button", { name: "Re-upload" }));

    const firstDialog = await screen.findByRole("dialog", { name: "Upload" });
    expect(within(firstDialog).getByLabelText("Upload to")).toHaveValue(
      "user:kb:notes",
    );

    await user.click(
      within(firstDialog).getByRole("button", { name: "Cancel" }),
    );
    expect(
      screen.queryByRole("dialog", { name: "Upload" }),
    ).not.toBeInTheDocument();

    // Another tab's toolbar upload starts from that tab, not the cancelled row.
    nav.search = "kb=user%3Akb%3Amine";
    rerender(<TmKnowledgePage />);
    await user.click(await screen.findByRole("button", { name: "Upload" }));

    const secondDialog = await screen.findByRole("dialog", { name: "Upload" });
    expect(within(secondDialog).getByLabelText("Upload to")).toHaveValue(
      "user:kb:mine",
    );
  });
});
