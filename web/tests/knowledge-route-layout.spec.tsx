// MIT-licensed project file (not derived from DeepTutor sources).
/** Knowledge page columns, selected books, and upload placement. */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/mock-academic-metadata";
import { invalidateKnowledgeCaches } from "@/features/knowledge/api/client";
import { KnowledgeCatalogClient } from "@/features/ui-layout/tm/knowledge/catalog-api";
import { TmKnowledgePage } from "@/features/ui-layout/tm/knowledge/TmKnowledgePage";
import { rawBook, rawCatalog, rawLibrary, rawQueueFile } from "./knowledge-fixtures";
import { nav, queue, response, resetRouteState } from "./helpers/knowledge-route";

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

  it("reads the uploaded library's queue without opening its tab", async () => {
    const user = userEvent.setup();
    nav.search = "";
    invalidateKnowledgeCaches();
    queue.list.mockImplementation((kbRef: string) =>
      Promise.resolve({
        files:
          kbRef === "user:kb:notes"
            ? [
                rawQueueFile({
                  kb_name: "Notes",
                  name: "fresh.pdf",
                  state: "queued",
                }),
              ]
            : [],
      }),
    );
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
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((input: RequestInfo | URL) => {
        const url =
          typeof input === "string"
            ? input
            : input instanceof URL
              ? input.toString()
              : input.url;
        const body = url.includes("supported-file-types")
          ? {
              extensions: [".pdf"],
              accept: ".pdf",
              max_file_size_bytes: 10 * 1024 * 1024,
              allow_any_extension: false,
            }
          : {};
        return Promise.resolve(
          new Response(JSON.stringify(body), { status: 200 }),
        );
      }),
    );
    const { container } = render(<TmKnowledgePage />);

    await screen.findByRole("tab", { name: /Notes/ });
    expect(queue.list).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Upload" }));
    const dialog = await screen.findByRole("dialog");
    await user.selectOptions(
      within(dialog).getByLabelText("Upload to"),
      "user:kb:notes",
    );
    fireEvent.change(
      container.querySelector('input[type="file"]') as HTMLInputElement,
      {
        target: {
          files: [
            new File(["synthetic"], "fresh.pdf", {
              type: "application/pdf",
            }),
          ],
        },
      },
    );
    const submit = within(dialog).getByRole("button", { name: "Upload" });
    await waitFor(() => expect(submit).toBeEnabled());
    await user.click(submit);

    await waitFor(() =>
      expect(queue.list).toHaveBeenCalledWith("user:kb:notes"),
    );
    expect(queue.list.mock.calls).toEqual([["user:kb:notes"]]);
    expect(await screen.findByText("fresh.pdf")).toBeInTheDocument();
  });

  it("does not show a duplicate note in the detail view", async () => {
    const user = userEvent.setup();
    nav.search = "kb=admin%3Akb%3Atextbooks";
    queue.list.mockResolvedValue({
      files: [
        rawQueueFile({ state: "ingested", duplicate_of: "control.pdf" }),
      ],
    });
    render(<TmKnowledgePage />);

    await user.click(
      await screen.findByRole("button", { name: /Automatic Control/ }),
    );

    const panel = await screen.findByRole("complementary");
    expect(
      within(panel).queryByText("Duplicate of an existing file"),
    ).not.toBeInTheDocument();
  });

  it("keeps the list column in place while the detail column swaps", async () => {
    const user = userEvent.setup();
    const { container } = render(<TmKnowledgePage />);
    const row = await screen.findByRole("button", {
      name: /Automatic Control/,
    });
    const page = container.querySelector(".kn-page") as HTMLElement;
    const layout = container.querySelector(".kn-layout") as HTMLElement;
    const main = container.querySelector(".kn-main") as HTMLElement;
    const classes = () => [page.className, layout.className, main.className];
    const before = classes();

    // No book open: the right column holds one quiet line, not a card.
    expect(
      screen.getByText("Select a book to see details"),
    ).toBeInTheDocument();
    expect(screen.queryByRole("complementary")).toBeNull();

    await user.click(row);
    const panel = await screen.findByRole("complementary");
    expect(screen.queryByText("Select a book to see details")).toBeNull();
    // The same nodes keep the same classes, so nothing on the left resizes.
    expect(container.querySelector(".kn-main")).toBe(main);
    expect(classes()).toEqual(before);
    expect(panel.parentElement).toBe(layout);

    await user.click(within(panel).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("complementary")).toBeNull());
    // Closing returns to the placeholder, not to a one-column page.
    expect(
      screen.getByText("Select a book to see details"),
    ).toBeInTheDocument();
    expect(classes()).toEqual(before);
  });

  it("ends the tab row with the library's options, not a reserved gap", async () => {
    nav.search = "kb=user%3Akb%3Amine";
    const { container } = render(<TmKnowledgePage />);
    const options = await screen.findByRole("button", {
      name: "Actions for Mine",
    });
    const row = container.querySelector(".kn-tabs-row") as HTMLElement;
    // The menu is the row's last item, after the tabs, inside the same row
    // as them; the search row below is a separate sibling.
    expect(row.lastElementChild?.contains(options)).toBe(true);
    expect(row.querySelector('[role="tablist"]')).not.toBeNull();
    expect(row.nextElementSibling?.contains(screen.getByRole("searchbox")))
      .toBe(true);
  });

  it("shows no placeholder when there is no book to select", async () => {
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
      rawCatalog({ total: 0, items: [], libraries: response.libraries }),
    );
    render(<TmKnowledgePage />);
    await screen.findAllByRole("tab");
    await waitFor(() =>
      expect(screen.queryByText("Loading…")).not.toBeInTheDocument(),
    );
    expect(screen.queryByText("Select a book to see details")).toBeNull();
  });

  it("preselects the failed row's library in the upload dialog", async () => {
    const user = userEvent.setup();
    // Only the library on screen has its queue read on mount, so the failed
    // row is the Notes tab's.
    nav.search = "kb=user%3Akb%3Anotes";
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({}), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);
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
    render(<TmKnowledgePage />);

    await user.click(await screen.findByRole("button", { name: "Re-upload" }));

    expect(await screen.findByLabelText("Upload to")).toHaveValue(
      "user:kb:notes",
    );
  });

  it("prefills My materials when a student has no library of their own yet", async () => {
    const user = userEvent.setup();
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
      rawCatalog({
        total: 1,
        items: [rawBook()],
        libraries: [
          rawLibrary({
            kb_id: "admin:kb:textbooks",
            name: "Textbooks",
            book_count: 1,
          }),
        ],
      }),
    );
    render(<TmKnowledgePage />);

    await user.click(
      await screen.findByRole("button", { name: "New knowledge base" }),
    );
    expect(screen.getByLabelText("Name")).toHaveValue("My materials");
  });

  it("opens the book named by ?book= and shows its details", async () => {
    nav.search = "kb=admin%3Akb%3Atextbooks&book=books%2Fcontrol.pdf";
    render(<TmKnowledgePage />);

    expect(
      await screen.findByRole("heading", { name: "Automatic Control" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Read" })).toBeInTheDocument();
  });

  it("resolves a library name in ?kb= and keeps the opened book", async () => {
    nav.search = "kb=Textbooks&book=books%2Fcontrol.pdf";
    render(<TmKnowledgePage />);

    await waitFor(() =>
      expect(nav.replace).toHaveBeenCalledWith(
        "/knowledge-bases?kb=admin%3Akb%3Atextbooks&book=books%2Fcontrol.pdf",
        { scroll: false },
      ),
    );
  });
});
