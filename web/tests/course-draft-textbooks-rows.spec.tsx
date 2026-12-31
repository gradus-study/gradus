// MIT-licensed project file (not derived from DeepTutor sources).
/** Course draft material rows show selection, authors, and removal behavior. */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CourseDraftPanel } from "@/components/space/learning/CourseDraftPanel";
import type { CourseDraft, CourseDraftCandidate } from "@/lib/course-api";
import { initI18n } from "@/i18n/init";
import {
  api, candidate, draftFixture, renderPanel, textbookRow, resetCourseDraftTextbookApi,
} from "./helpers/course-draft-textbooks";

vi.mock("@/lib/course-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/course-api")>();
  const helper = await import("./helpers/course-draft-textbooks-mocks");
  return helper.withCourseDraftTextbooksApi(actual);
});

initI18n("en");

describe("course draft reference textbooks", () => {
  beforeEach(() => resetCourseDraftTextbookApi());

  it("does not claim libraries are empty before the book catalog has loaded", () => {
    const initial: CourseDraft = {
      ...draftFixture(),
      groups: [],
      attached: [],
    };
    render(
      <CourseDraftPanel
        draft={initial}
        sessionId="sess_books"
        busy={false}
        onClose={vi.fn()}
        onReload={async () => initial}
        onAbandoned={vi.fn()}
        returnFocusRef={{ current: null }}
      />,
    );
    expect(screen.getByText("No textbooks selected yet.")).toBeTruthy();
    expect(screen.queryByText("No reference textbooks in your libraries yet.")).toBeNull();
  });

  it("renders textbook rows without checkboxes or KB labels, ignores row clicks, and removes via x", async () => {
    const initial: CourseDraft = {
      ...draftFixture(),
      course: {
        ...draftFixture().course!,
        books: [{
          kb_name: "synth-kb",
          document_id: "missing.pdf",
          unavailable_reason: "revoked",
          unresolved: false,
        }],
      },
      attached: [
        {
          id: "src_missing",
          kind: "file",
          source_id: "missing.pdf",
          kb_id: "admin:kb:synth-kb",
          kb_name: "synth-kb",
          label: "SYNTH Unavailable Attached",
          candidate_id: null,
          available: false,
        },
      ],
    };
    render(
      <CourseDraftPanel
        draft={initial}
        sessionId="sess_books"
        busy={false}
        onClose={vi.fn()}
        onReload={async () => initial}
        onAbandoned={vi.fn()}
        returnFocusRef={{ current: null }}
      />,
    );

    const selectedRow = textbookRow("SYNTH Selected Reference");
    expect(within(selectedRow).queryByRole("checkbox")).toBeNull();
    expect(within(selectedRow).queryByText("synth-kb")).toBeNull();
    expect(within(selectedRow).getByText("Recommended")).toBeTruthy();

    // Unavailable attached source keeps line-through and has no KB label.
    const unavailableLabel = screen.getByText("SYNTH Unavailable Attached");
    expect(unavailableLabel.className).toContain("line-through");
    expect(within(textbookRow("SYNTH Unavailable Attached")).getByText("Shared access revoked")).toBeTruthy();
    expect(within(textbookRow("SYNTH Unavailable Attached")).queryByText("synth-kb")).toBeNull();

    // Clicking the row or title does not remove or toggle it.
    fireEvent.click(selectedRow);
    fireEvent.click(within(selectedRow).getByText("SYNTH Selected Reference"));
    expect(screen.getByText("SYNTH Selected Reference")).toBeTruthy();

    // Remove button has 44px touch target (h-11 w-11) and removes on click.
    const removeBtn = within(selectedRow).getByRole("button", {
      name: "Remove “SYNTH Selected Reference”",
    });
    expect(removeBtn.className).toContain("h-11");
    expect(removeBtn.className).toContain("w-11");
    fireEvent.click(removeBtn);
    expect(screen.queryByText("SYNTH Selected Reference")).toBeNull();

    // Newly added book also has no checkbox or KB label, ignores row click, and removes via x.
    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));
    const results = within(screen.getByTestId("book-picker-results"));
    fireEvent.click(await results.findByText("SYNTH Extra Library Book"));
    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));
    const addedRow = textbookRow("SYNTH Extra Library Book");
    expect(within(addedRow).queryByRole("checkbox")).toBeNull();
    expect(within(addedRow).queryByText("synth-other-kb")).toBeNull();
    fireEvent.click(addedRow);
    expect(screen.getByText("SYNTH Extra Library Book")).toBeTruthy();
    fireEvent.click(
      within(addedRow).getByRole("button", { name: "Remove “SYNTH Extra Library Book”" }),
    );
    expect(screen.queryByText("SYNTH Extra Library Book")).toBeNull();
  });

  it("matches unavailable course books by ID after their library changes", async () => {
    const initial: CourseDraft = {
      ...draftFixture(),
      course: {
        ...draftFixture().course!,
        books: [
          {
            kb_name: "moved-revoked-library",
            document_id: "doc-revoked",
            unavailable_reason: "revoked",
            unresolved: false,
            available: false,
          },
          {
            kb_name: "moved-deleted-library",
            document_id: "doc-deleted",
            unavailable_reason: "deleted",
            unresolved: false,
            available: false,
          },
          {
            kb_name: "moved-unresolved-library",
            document_id: "doc-unresolved",
            unavailable_reason: "unresolved",
            unresolved: true,
            available: false,
          },
        ],
      },
      attached: [
        {
          id: "src_revoked",
          kind: "file",
          source_id: "doc-revoked",
          kb_id: "admin:kb:revoked-library",
          kb_name: "revoked-library",
          label: "SYNTH Revoked Library Book",
          candidate_id: null,
          available: false,
        },
        {
          id: "src_available",
          kind: "file",
          source_id: "doc-deleted",
          kb_id: "admin:kb:available-library",
          kb_name: "available-library",
          label: "SYNTH Available Library Book",
          candidate_id: null,
          available: false,
        },
        {
          id: "src_unresolved",
          kind: "file",
          source_id: "doc-unresolved",
          kb_id: "admin:kb:unresolved-library",
          kb_name: "unresolved-library",
          label: "SYNTH Unresolved Library Book",
          candidate_id: null,
          available: false,
        },
      ],
    };

    render(
      <CourseDraftPanel
        draft={initial}
        sessionId="sess_books"
        busy={false}
        onClose={vi.fn()}
        onReload={async () => initial}
        onAbandoned={vi.fn()}
        returnFocusRef={{ current: null }}
      />,
    );

    expect(within(textbookRow("SYNTH Revoked Library Book")).getByText("Shared access revoked")).toBeTruthy();
    expect(within(textbookRow("SYNTH Available Library Book")).getByText("Deleted")).toBeTruthy();
    expect(within(textbookRow("SYNTH Unresolved Library Book")).getByText("Unavailable")).toBeTruthy();
    await act(async () => {});
  });

  it("renders knowledge-base rows without checkboxes, ignores row clicks, and removes via x", async () => {
    renderPanel();

    const kbRow = textbookRow("SYNTH Checked KB");
    expect(within(kbRow).queryByRole("checkbox")).toBeNull();

    fireEvent.click(kbRow);
    fireEvent.click(within(kbRow).getByText("SYNTH Checked KB"));
    expect(screen.getByText("SYNTH Checked KB")).toBeTruthy();

    const removeKbBtn = within(kbRow).getByRole("button", {
      name: "Remove “SYNTH Checked KB”",
    });
    expect(removeKbBtn.className).toContain("h-11");
    expect(removeKbBtn.className).toContain("w-11");
    fireEvent.click(removeKbBtn);
    expect(screen.queryByText("SYNTH Checked KB")).toBeNull();
    expect(screen.getByText("1 sections · 2 textbooks · 0 knowledge bases")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.saveOutline).toHaveBeenCalled());
    expect(api.setCandidate).toHaveBeenCalledWith("draft_books", "cand_kb_checked", false);
  });

  it("hides remove buttons when the draft is not live", async () => {
    const initial = draftFixture();
    render(
      <CourseDraftPanel
        draft={initial}
        sessionId="sess_books"
        busy={true}
        onClose={vi.fn()}
        onReload={async () => initial}
        onAbandoned={vi.fn()}
        returnFocusRef={{ current: null }}
      />,
    );

    expect(
      within(textbookRow("SYNTH Selected Reference")).queryByRole("button", {
        name: "Remove “SYNTH Selected Reference”",
      }),
    ).toBeNull();
    expect(
      within(textbookRow("SYNTH Checked KB")).queryByRole("button", {
        name: "Remove “SYNTH Checked KB”",
      }),
    ).toBeNull();
    await act(async () => {});
  });

  it("shows formatted authors on candidate, attached, and added textbook rows with libraryBooks fallback", async () => {
    const candWithAuthors: CourseDraftCandidate = {
      ...candidate("cand_authored", "SYNTH Shared Title", true, true),
      authors: ["Alice Smith", "Bob Jones", "Carol White"],
    };
    const candFallback: CourseDraftCandidate = {
      ...candidate("cand_fallback", "SYNTH Shared Title", true, false),
      source_id: "fallback.pdf",
    };
    const candNoAuthor: CourseDraftCandidate = {
      ...candidate("cand_no_author", "SYNTH No Author Textbook", true, false),
      source_id: "no_author.pdf",
    };

    const initial: CourseDraft = {
      ...draftFixture(),
      groups: [
        {
          group: "textbook",
          candidates: [candWithAuthors, candFallback, candNoAuthor],
        },
      ],
      attached: [
        {
          id: "att_et_al",
          kind: "file",
          source_id: "attached_et_al.pdf",
          kb_id: "synth-kb",
          kb_name: "synth-kb",
          label: "SYNTH Attached Et Al",
          candidate_id: null,
          available: true,
        },
      ],
    };

    api.listReadableLibraryBooks.mockResolvedValue([
      {
        kb_id: "admin:kb:synth-kb",
        kb_name: "synth-kb",
        document_id: "fallback.pdf",
        title: "SYNTH Shared Title",
        edition: "",
        authors: ["Dave Brown"],
      },
      {
        kb_id: "admin:kb:synth-kb",
        kb_name: "synth-kb",
        document_id: "attached_et_al.pdf",
        title: "SYNTH Attached Et Al",
        edition: "",
        authors: ["Eve Black"],
        authors_et_al: true,
      },
      {
        kb_id: "admin:kb:synth-other-kb",
        kb_name: "synth-other-kb",
        document_id: "added_book.pdf",
        title: "SYNTH Added Book",
        edition: "",
        authors: ["Frank Miller", "Grace Lee"],
      },
      {
        kb_id: "admin:kb:synth-kb",
        kb_name: "synth-kb",
        document_id: "no_author.pdf",
        title: "SYNTH No Author Textbook",
        edition: "",
      },
    ]);

    render(
      <CourseDraftPanel
        draft={initial}
        sessionId="sess_books"
        busy={false}
        onClose={vi.fn()}
        onReload={async () => initial}
        onAbandoned={vi.fn()}
        returnFocusRef={{ current: null }}
      />,
    );

    // Wait for libraryBooks fallback to resolve.
    await waitFor(() => {
      expect(screen.getByText("Dave Brown")).toBeTruthy();
    });

    // Two same-title books show their respective authors (>2 truncated on the first, fallback on the second).
    expect(screen.getByText("Alice Smith, Bob Jones et al.")).toBeTruthy();
    expect(screen.getByText("Recommended")).toBeTruthy();
    expect(screen.getByText("Dave Brown")).toBeTruthy();

    // Attached book resolves authors_et_al from libraryBooks even with unprefixed kb_id.
    expect(within(textbookRow("SYNTH Attached Et Al")).getByText("Eve Black et al.")).toBeTruthy();

    // Book without authors does not show kb_name.
    const noAuthorRow = textbookRow("SYNTH No Author Textbook");
    expect(within(noAuthorRow).queryByText("synth-kb")).toBeNull();

    // Newly added book from BookPicker shows its authors in the reference list.
    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));
    const pickerResults = within(screen.getByTestId("book-picker-results"));
    fireEvent.click(await pickerResults.findByText("SYNTH Added Book"));
    expect(within(textbookRow("SYNTH Added Book")).getByText("Frank Miller, Grace Lee")).toBeTruthy();
  });

  it("maps authors and authors_et_al in listReadableLibraryBooks", async () => {
    const actual = await vi.importActual<typeof import("@/lib/course-api")>("@/lib/course-api");
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          items: [
            {
              book_id: "b1",
              document_id: "doc-stable-authored-book",
              kb_id: "admin:kb:synth-kb",
              kb_name: "synth-kb",
              path: "old/doc.pdf",
              title: "SYNTH Authored Book",
              edition: "2",
              authors: ["Alice Smith", "Bob Jones"],
              authors_et_al: true,
            },
          ],
          total: 1,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    try {
      const books = await actual.listReadableLibraryBooks();
      expect(books).toEqual([
        expect.objectContaining({
          document_id: "doc-stable-authored-book",
          path: "old/doc.pdf",
          authors: ["Alice Smith", "Bob Jones"],
          authors_et_al: true,
        }),
      ]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it.each(["original/book.pdf", "moved/renamed.pdf"])(
    "saves a picked catalogue book by document id at path %s",
    async (path) => {
      const initial = draftFixture();
      api.listReadableLibraryBooks.mockResolvedValue([
        {
          kb_id: "user:kb:synth-kb",
          document_id: "doc-stable-1",
          path,
          kb_name: "synth-kb",
          title: "SYNTH Moved Book",
          edition: "",
        },
      ]);
      api.addSource.mockResolvedValueOnce({ ...initial, path_revision: 9 });
      render(
        <CourseDraftPanel
          draft={initial}
          sessionId="sess_books"
          busy={false}
          onClose={vi.fn()}
          onReload={async () => initial}
          onAbandoned={vi.fn()}
          returnFocusRef={{ current: null }}
        />,
      );
      fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));
      fireEvent.click(
        await within(screen.getByTestId("book-picker-results")).findByText("SYNTH Moved Book"),
      );
      fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(api.saveOutline).toHaveBeenCalled());
      expect(api.addSource).toHaveBeenCalledWith("draft_books", {
        kb_id: "user:kb:synth-kb",
        document_id: "doc-stable-1",
        title: "SYNTH Moved Book",
      });
      expect(api.saveOutline).toHaveBeenCalledWith(
        "draft_books", expect.any(Array), 9, expect.any(Object),
      );
    },
  );
});
