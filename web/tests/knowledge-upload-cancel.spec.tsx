// MIT-licensed project file (not derived from DeepTutor sources).
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { KnowledgeCatalogClient } from "@/features/ui-layout/tm/knowledge/catalog-api";
import { TmKnowledgePage } from "@/features/ui-layout/tm/knowledge/TmKnowledgePage";
import { initI18n } from "@/i18n/init";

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
const auth = vi.hoisted(() => ({ isAdmin: false, loading: false }));
const queue = vi.hoisted(() => ({ list: vi.fn() }));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: nav.replace, push: nav.push }),
  usePathname: () => nav.pathname,
  useSearchParams: () => new URLSearchParams(nav.search),
  useParams: () => (nav.kbName ? { kbName: nav.kbName } : {}),
}));
vi.mock("@/hooks/useAuthStatus", () => ({
  useAuthStatus: () => ({
    enabled: true,
    authenticated: true,
    isAdmin: auth.isAdmin,
    userId: "u1",
    statusAvailable: true,
    loading: auth.loading,
  }),
}));
vi.mock("@/hooks/useDevice", () => ({
  useDevice: () => ({
    device: "desktop",
    isMobile: false,
    isTablet: false,
    isDesktop: true,
    isCompact: false,
  }),
}));
vi.mock("@/features/knowledge/api/ocrQueue", () => ({
  OcrQueueClient: queue,
}));
vi.mock("@/features/ui-layout/tm/knowledge/TmUploadDialog", () => ({
  TmUploadDialog: ({
    defaultLibraryId,
    onClose,
  }: {
    defaultLibraryId: string | null;
    onClose: () => void;
  }) => (
    <div role="dialog" aria-label="Upload">
      <span data-testid="upload-target">{defaultLibraryId ?? "none"}</span>
      <button type="button" onClick={onClose}>
        Cancel upload
      </button>
    </div>
  ),
}));

initI18n("en");

describe("the upload dialog's target library", () => {
  beforeEach(() => {
    nav.kbName = null;
    nav.search = "";
    nav.pathname = "/knowledge-bases";
    nav.replace.mockReset();
    auth.isAdmin = false;
    auth.loading = false;
    queue.list.mockReset();
    queue.list.mockImplementation((kbRef: string) =>
      Promise.resolve({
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
      }),
    );
    vi.spyOn(KnowledgeCatalogClient, "list");
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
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
  });

  it("drops the re-uploaded row when the dialog is cancelled", async () => {
    const user = userEvent.setup();
    nav.search = "kb=user%3Akb%3Anotes";
    const { rerender } = render(<TmKnowledgePage />);

    await user.click(await screen.findByRole("button", { name: "Re-upload" }));

    expect(await screen.findByTestId("upload-target")).toHaveTextContent(
      "user:kb:notes",
    );

    await user.click(screen.getByRole("button", { name: "Cancel upload" }));
    expect(screen.queryByTestId("upload-target")).not.toBeInTheDocument();

    // Another tab's toolbar upload starts from that tab, not the cancelled row.
    nav.search = "kb=user%3Akb%3Amine";
    rerender(<TmKnowledgePage />);
    await user.click(await screen.findByRole("button", { name: "Upload" }));

    expect(await screen.findByTestId("upload-target")).toHaveTextContent(
      "user:kb:mine",
    );
  });
});
