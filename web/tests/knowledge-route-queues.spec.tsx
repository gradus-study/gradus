// MIT-licensed project file (not derived from DeepTutor sources).
/** Knowledge page loads OCR queues for libraries shown to the learner. */
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/mock-academic-metadata";
import { KnowledgeCatalogClient } from "@/features/ui-layout/tm/knowledge/catalog-api";
import { TmKnowledgePage } from "@/features/ui-layout/tm/knowledge/TmKnowledgePage";
import { rawBook, rawCatalog, rawLibrary, rawQueueFile } from "./knowledge-fixtures";
import { nav, queue, resetRouteState } from "./helpers/knowledge-route";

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

  it("reads the OCR queue only for the library on screen", async () => {
    const { rerender } = render(<TmKnowledgePage />);
    await screen.findByRole("tab", { name: /Textbooks/ });
    expect(queue.list).not.toHaveBeenCalled();

    nav.search = "kb=user%3Akb%3Amine";
    rerender(<TmKnowledgePage />);
    await waitFor(() =>
      expect(queue.list).toHaveBeenCalledWith("user:kb:mine"),
    );
    expect(queue.list).toHaveBeenCalledTimes(1);
  });

  it("does not read the queue of a library that is not on screen", async () => {
    nav.search = "kb=user%3Akb%3Amine";
    queue.list.mockImplementation((kbRef: string) =>
      Promise.resolve({
        files:
          kbRef === "user:kb:mine"
            ? [
                rawQueueFile({
                  kb_name: "Mine",
                  name: "mine.pdf",
                  state: "failed_or_manual",
                }),
              ]
            : [],
      }),
    );
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
      rawCatalog({
        total: 1,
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
            kb_id: "admin:kb:batch",
            name: "Batch",
            book_count: 1,
          }),
        ],
      }),
    );
    render(<TmKnowledgePage />);

    expect(
      await screen.findByRole("button", { name: "Re-upload" }),
    ).toBeInTheDocument();
    expect(queue.list).toHaveBeenCalledWith("user:kb:mine");
    expect(queue.list).not.toHaveBeenCalledWith("admin:kb:batch");
  });

  it("reads one OCR queue per library the page has shown", async () => {
    const queueLibrary = (kbId: string, name: string) =>
      rawLibrary({
        kb_id: kbId,
        name,
        book_count: 1,
      });
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
      rawCatalog({
        total: 3,
        items: [
          rawBook({ book_id: "b-one", kb_id: "admin:kb:one", kb_name: "One" }),
          rawBook({ book_id: "b-two", kb_id: "admin:kb:two", kb_name: "Two" }),
          rawBook({
            book_id: "b-three",
            kb_id: "admin:kb:three",
            kb_name: "Three",
          }),
        ],
        libraries: [
          queueLibrary("admin:kb:one", "One"),
          queueLibrary("admin:kb:two", "Two"),
          queueLibrary("admin:kb:three", "Three"),
        ],
      }),
    );
    nav.search = "kb=admin%3Akb%3Aone";
    const { rerender } = render(<TmKnowledgePage />);

    await waitFor(() => expect(queue.list).toHaveBeenCalledTimes(1));
    expect(queue.list).toHaveBeenCalledWith("admin:kb:one");

    nav.search = "kb=admin%3Akb%3Atwo";
    rerender(<TmKnowledgePage />);

    await waitFor(() => expect(queue.list).toHaveBeenCalledTimes(2));
    expect(queue.list).toHaveBeenLastCalledWith("admin:kb:two");
    expect(queue.list).not.toHaveBeenCalledWith("admin:kb:three");
  });

  it("keeps the opened library's pending row when the page shows all libraries", async () => {
    nav.search = "kb=user%3Akb%3Amine";
    queue.list.mockResolvedValue({
      files: [
        rawQueueFile({
          kb_name: "Mine",
          name: "fresh.pdf",
          state: "queued",
        }),
      ],
    });
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
      rawCatalog({
        total: 1,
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
        ],
        libraries: [
          rawLibrary({
            kb_id: "user:kb:mine",
            name: "Mine",
            source: "user",
            read_only: false,
            book_count: 1,
          }),
        ],
      }),
    );
    const { rerender } = render(<TmKnowledgePage />);

    expect(await screen.findByText("fresh.pdf")).toBeInTheDocument();

    nav.search = "";
    rerender(<TmKnowledgePage />);

    expect(await screen.findByText("fresh.pdf")).toBeInTheDocument();
  });

  it("keeps a deep-linked book's library queue when the page shows all libraries", async () => {
    const user = userEvent.setup();
    nav.search = "book=books%2Fcontrol.pdf";
    queue.list.mockResolvedValue({
      files: [
        rawQueueFile({
          kb_name: "Textbooks",
          name: "fresh.pdf",
          state: "queued",
        }),
      ],
    });
    render(<TmKnowledgePage />);

    expect(await screen.findByText("fresh.pdf")).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: /All libraries/ }));

    expect(screen.getByText("fresh.pdf")).toBeInTheDocument();
  });
});
