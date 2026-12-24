// MIT-licensed project file (not derived from DeepTutor sources).
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { KnowledgeCatalogClient } from "@/features/ui-layout/tm/knowledge/catalog-api";
import { TmKnowledgePage } from "@/features/ui-layout/tm/knowledge/TmKnowledgePage";
import { initI18n } from "@/i18n/init";

import { rawCatalog, rawLibrary } from "./knowledge-fixtures";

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
    onUploaded,
  }: {
    onUploaded: (count: number, libraryId: string) => void;
  }) => (
    <div role="dialog" aria-label="Upload">
      <button
        type="button"
        onClick={() => void onUploaded(0, "user:kb:mine")}
      >
        Upload nothing
      </button>
      <button type="button" onClick={() => void onUploaded(2, "user:kb:mine")}>
        Upload two
      </button>
    </div>
  ),
}));

initI18n("en");

describe("the uploaded notice", () => {
  beforeEach(() => {
    nav.kbName = null;
    nav.search = "";
    nav.pathname = "/knowledge-bases";
    nav.replace.mockReset();
    auth.isAdmin = false;
    auth.loading = false;
    queue.list.mockReset();
    queue.list.mockResolvedValue({ files: [] });
    vi.spyOn(KnowledgeCatalogClient, "list").mockResolvedValue(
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
  });

  it("clears the notice when a later upload skipped every file", async () => {
    const user = userEvent.setup();
    render(<TmKnowledgePage />);

    await user.click(await screen.findByRole("button", { name: "Upload" }));
    await user.click(screen.getByRole("button", { name: "Upload two" }));
    expect(
      await screen.findByText("Uploaded 2 files. Recognition is running."),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Upload" }));
    await user.click(screen.getByRole("button", { name: "Upload nothing" }));

    expect(
      screen.queryByText(/Uploaded \d+ files\. Recognition is running\./),
    ).not.toBeInTheDocument();
  });

  it("reports how many files were accepted", async () => {
    const user = userEvent.setup();
    render(<TmKnowledgePage />);

    await user.click(await screen.findByRole("button", { name: "Upload" }));
    await user.click(screen.getByRole("button", { name: "Upload two" }));

    expect(
      await screen.findByText("Uploaded 2 files. Recognition is running."),
    ).toBeInTheDocument();
  });
});
