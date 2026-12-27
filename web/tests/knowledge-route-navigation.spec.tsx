// MIT-licensed project file (not derived from DeepTutor sources).
/** Knowledge page library navigation and upload availability. */
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/mock-academic-metadata";
import { KnowledgeCatalogClient } from "@/features/ui-layout/tm/knowledge/catalog-api";
import { TmKnowledgePage } from "@/features/ui-layout/tm/knowledge/TmKnowledgePage";
import { rawBook, rawCatalog } from "./knowledge-fixtures";
import {
  auth, mineLibrary, nav, otherMineBook, resetRouteState, scopedCatalog, textbooksLibrary,
} from "./helpers/knowledge-route";

vi.mock("next/navigation", async () => (await import("./helpers/knowledge-route")).navigationModule());
vi.mock("@/hooks/useAuthStatus", async () => (await import("./helpers/knowledge-route")).authModule());
vi.mock("@/hooks/useDevice", async () => (await import("./helpers/knowledge-route")).deviceModule());
vi.mock("@/features/knowledge/api/ocrQueue", async () => (await import("./helpers/knowledge-route")).queueModule());

describe("the knowledge page route", () => {
  beforeEach(() => resetRouteState());

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("resolves an old name link to the qualified id with replace", async () => {
    nav.kbName = "Textbooks";
    nav.pathname = "/knowledge-bases/Textbooks";
    render(<TmKnowledgePage />);

    await waitFor(() =>
      expect(nav.replace).toHaveBeenCalledWith(
        "/knowledge-bases?kb=admin%3Akb%3Atextbooks",
        { scroll: false },
      ),
    );
  });

  it("lands on all libraries with one plain line when the old link is gone", async () => {
    nav.kbName = "Missing";
    nav.pathname = "/knowledge-bases/Missing";
    render(<TmKnowledgePage />);

    expect(
      await screen.findByText("This knowledge base could not be found. It may have been deleted, or you may not have access."),
    ).toBeInTheDocument();
    expect(nav.replace).toHaveBeenCalledWith("/knowledge-bases", {
      scroll: false,
    });
  });

  it("sends an admin away from the removed engine section", async () => {
    auth.isAdmin = true;
    nav.search = "section=engines";
    render(<TmKnowledgePage />);

    await waitFor(() =>
      expect(nav.replace).toHaveBeenCalledWith("/settings", { scroll: false }),
    );
  });

  it("offers upload on all when a writable library exists, and not on a read-only one", async () => {
    nav.search = "";
    const { rerender } = render(<TmKnowledgePage />);
    expect(
      await screen.findByRole("button", { name: "Upload" }),
    ).toBeInTheDocument();

    nav.search = "kb=admin%3Akb%3Atextbooks";
    nav.pathname = "/knowledge-bases";
    rerender(<TmKnowledgePage />);
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Upload" }),
      ).not.toBeInTheDocument(),
    );
  });

  it("offers upload in a writable library", async () => {
    vi.mocked(KnowledgeCatalogClient.list).mockImplementation(async (query) =>
      scopedCatalog(
        rawCatalog({
          total: 2,
          items: [rawBook(), otherMineBook()],
          libraries: [
            textbooksLibrary({ book_count: 1 }),
            mineLibrary({ book_count: 1 }),
          ],
        }),
        query,
      ),
    );
    nav.search = "kb=user%3Akb%3Amine";
    render(<TmKnowledgePage />);
    expect(
      await screen.findByRole("button", { name: "Upload" }),
    ).toBeInTheDocument();
  });
});
