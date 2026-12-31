// MIT-licensed project file (not derived from DeepTutor sources).
/** Course draft textbook catalog classification, identity, and pagination. */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CourseDraftPanel } from "@/components/space/learning/CourseDraftPanel";
import type { CourseDraft, CourseDraftCandidate } from "@/lib/course-api";
import { partitionDraftCandidates } from "@/lib/course-draft-selection";
import { initI18n } from "@/i18n/init";
import { api, draftFixture, resetCourseDraftTextbookApi } from "./helpers/course-draft-textbooks";

vi.mock("@/lib/course-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/course-api")>();
  const helper = await import("./helpers/course-draft-textbooks-mocks");
  return helper.withCourseDraftTextbooksApi(actual);
});

initI18n("en");

describe("course draft reference textbooks", () => {
  beforeEach(() => resetCourseDraftTextbookApi());

  it("keeps open-string source_kind candidates in libraries instead of dropping them", () => {
    const custom: CourseDraftCandidate = {
      id: "cand_custom",
      group: "custom",
      kb_name: "synth-custom",
      title: "SYNTH Custom Source",
      source_kind: "web_collection",
      source_id: "custom-1",
      recommended: false,
      checked: false,
    };
    const { textbooks, uploads, libraries } = partitionDraftCandidates([custom]);
    expect(textbooks).toHaveLength(0);
    expect(uploads).toHaveLength(0);
    expect(libraries).toEqual([custom]);
  });

  it("partitions document_kind === 'note' with textbooks even when group/source_kind are non-file", () => {
    const note: CourseDraftCandidate = {
      id: "cand_note_kind",
      group: "lecture",
      kb_name: "synth-kb",
      title: "SYNTH Note by Document Kind",
      source_kind: "knowledge_base",
      source_id: "note.pdf",
      document_kind: "note",
      recommended: false,
      checked: false,
    };
    const { textbooks, uploads, libraries } = partitionDraftCandidates([note]);
    expect(textbooks).toEqual([note]);
    expect(uploads).toHaveLength(0);
    expect(libraries).toHaveLength(0);
  });

  it.each(["attached", "checked candidate"])("excludes a %s document after it moves to a different library", async (source) => {
    const initial: CourseDraft = {
      ...draftFixture(),
      attached: [
        {
          id: "src_admin_same",
          kind: "file",
          source_id: "doc-shared",
          kb_id: "admin:kb:synth-kb",
          kb_name: "synth-kb",
          label: "SYNTH Admin Shared",
          candidate_id: null,
          available: true,
        },
      ],
    };
    if (source === "checked candidate") {
      initial.attached = [];
      initial.groups = [{
        group: "textbook",
        candidates: [{
          id: "cand_moved",
          group: "textbook",
          source_kind: "file",
          source_id: "doc-shared",
          kb_id: "admin:kb:synth-kb",
          kb_name: "synth-kb",
          title: "SYNTH Admin Shared",
          checked: true,
          recommended: false,
        }],
      }];
    }
    api.listReadableLibraryBooks.mockResolvedValue([
      { kb_id: "user:kb:moved", kb_name: "moved", document_id: "doc-shared", path: "renamed/user.pdf", title: "SYNTH Moved Shared", edition: "" },
      { kb_id: "user:kb:moved", kb_name: "moved", document_id: "doc-other", title: "SYNTH Other Book", edition: "" },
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

    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));
    const results = within(screen.getByTestId("book-picker-results"));
    expect(await results.findByText("SYNTH Other Book")).toBeTruthy();
    expect(results.queryByText("SYNTH Moved Shared")).toBeNull();
    expect(results.queryByText("SYNTH Admin Shared")).toBeNull();

    fireEvent.click(results.getByText("SYNTH Other Book"));
    api.addSource.mockResolvedValueOnce({ ...initial, path_revision: 9 });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.saveOutline).toHaveBeenCalled());
    expect(api.addSource).toHaveBeenCalledWith("draft_books", {
      kb_id: "user:kb:moved",
      document_id: "doc-other",
      title: "SYNTH Other Book",
    });
    expect(api.saveOutline).toHaveBeenCalledWith(
      "draft_books",
      expect.any(Array),
      9,
      expect.any(Object),
    );
  });

  it("checks the same upload candidate after a move instead of attaching a duplicate", async () => {
    const uploadCandidate: CourseDraftCandidate = {
      id: "cand_upload_1",
      group: "upload",
      kb_id: "user:kb:uploads",
      kb_name: "uploads",
      title: "SYNTH Uploaded Book",
      source_kind: "file",
      source_id: "doc-upload",
      recommended: false,
      checked: false,
    };
    const initial: CourseDraft = {
      ...draftFixture(),
      groups: [...draftFixture().groups, { group: "upload", candidates: [uploadCandidate] }],
    };
    api.listReadableLibraryBooks.mockResolvedValue([
      { kb_id: "user:kb:destination", kb_name: "destination", document_id: "doc-upload", path: "moved/renamed.pdf", title: "SYNTH Uploaded Book", edition: "" },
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

    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));
    const results = within(screen.getByTestId("book-picker-results"));
    fireEvent.click(await results.findByText("SYNTH Uploaded Book"));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.saveOutline).toHaveBeenCalled());
    expect(api.setCandidate).toHaveBeenCalledWith("draft_books", "cand_upload_1", true);
    expect(api.addSource).not.toHaveBeenCalled();
  });

  it("requests book, manual, note, paper, other, and unknown kinds in listReadableLibraryBooks", async () => {
    const actual = await vi.importActual<typeof import("@/lib/course-api")>("@/lib/course-api");
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ items: [], total: 0 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    try {
      await actual.listReadableLibraryBooks();
    } finally {
      vi.unstubAllGlobals();
    }
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const url = String(fetchMock.mock.calls[0][0]);
    const params = new URL(url, "http://localhost").searchParams;
    const kinds = params.getAll("kind");
    expect(kinds).toEqual(expect.arrayContaining(["book", "manual", "note", "paper", "other", "unknown"]));
  });

  it("keeps catalog rows without a document id disabled even when they have a path", async () => {
    const actual = await vi.importActual<typeof import("@/lib/course-api")>("@/lib/course-api");
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          items: [
            {
              book_id: "b1",
              kb_id: "admin:kb:synth-kb",
              kb_name: "synth-kb",
              path: "already/queued.pdf",
              file_name: "queued.pdf",
              title: "SYNTH Queued Book",
              edition: "",
              ocr: { state: "queued" },
            },
            {
              book_id: "b2",
              kb_id: "admin:kb:synth-kb",
              kb_name: "synth-kb",
              path: "",
              file_name: "pending.pdf",
              title: "SYNTH Pending Book",
              edition: "",
              ocr: { state: "partial" },
            },
          ],
          total: 2,
        }),
        {
          status: 200,
          headers: { "Content-Type": "application/json" },
        },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    try {
      const books = await actual.listReadableLibraryBooks();
      expect(books).toEqual([
        expect.objectContaining({
          document_id: "",
          title: "SYNTH Queued Book",
          status: "Queued",
        }),
        expect.objectContaining({
          document_id: "",
          title: "SYNTH Pending Book",
          status: "Processing",
        }),
      ]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("paginates listReadableLibraryBooks across multiple pages and stops at 5000 items", async () => {
    const actual = await vi.importActual<typeof import("@/lib/course-api")>("@/lib/course-api");
    const makeItems = (start: number, count: number) =>
      Array.from({ length: count }, (_, idx) => ({
        kb_id: "admin:kb:synth-kb",
        kb_name: "synth-kb",
        document_id: `doc-${start + idx}`,
        path: `doc_${start + idx}.pdf`,
        title: `Book ${start + idx}`,
        edition: "",
      }));

    // Case 1: two pages (200 + 50, total = 250)
    const pagedFetch = vi.fn().mockImplementation((url: string) => {
      const offset = Number(new URL(url, "http://localhost").searchParams.get("offset"));
      const items = offset === 0 ? makeItems(0, 200) : makeItems(200, 50);
      return Promise.resolve(
        new Response(JSON.stringify({ items, total: 250 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    });
    vi.stubGlobal("fetch", pagedFetch);
    try {
      const books = await actual.listReadableLibraryBooks();
      expect(books).toHaveLength(250);
      expect(pagedFetch).toHaveBeenCalledTimes(2);
      expect(new URL(String(pagedFetch.mock.calls[0][0]), "http://localhost").searchParams.get("offset")).toBe("0");
      expect(new URL(String(pagedFetch.mock.calls[1][0]), "http://localhost").searchParams.get("offset")).toBe("200");
    } finally {
      vi.unstubAllGlobals();
    }

    // Case 2: deduplicates overlapping items across pages
    const overlapFetch = vi.fn().mockImplementation((url: string) => {
      const offset = Number(new URL(url, "http://localhost").searchParams.get("offset"));
      const items = offset === 0 ? makeItems(0, 200) : makeItems(195, 10);
      return Promise.resolve(
        new Response(JSON.stringify({ items, total: 210 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    });
    vi.stubGlobal("fetch", overlapFetch);
    try {
      const books = await actual.listReadableLibraryBooks();
      expect(books).toHaveLength(205);
    } finally {
      vi.unstubAllGlobals();
    }

    // Case 3: caps at CATALOG_SCAN_LIMIT (5000) even if total is higher
    const cappedFetch = vi.fn().mockImplementation((url: string) => {
      const offset = Number(new URL(url, "http://localhost").searchParams.get("offset"));
      return Promise.resolve(
        new Response(JSON.stringify({ items: makeItems(offset, 200), total: 6000 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    });
    vi.stubGlobal("fetch", cappedFetch);
    try {
      const books = await actual.listReadableLibraryBooks();
      expect(books).toHaveLength(5000);
      expect(cappedFetch).toHaveBeenCalledTimes(25);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("matches unprefixed admin/single-user kb_id against prefixed catalog kb_id", async () => {
    const uncheckedCandidate: CourseDraftCandidate = {
      id: "cand_unprefixed",
      group: "textbook",
      kb_id: "synth-kb",
      kb_name: "synth-kb",
      title: "SYNTH Unchecked Candidate",
      source_kind: "file",
      source_id: "cand.pdf",
      recommended: false,
      checked: false,
    };
    const checkedCandidate: CourseDraftCandidate = {
      id: "cand_checked_unprefixed",
      group: "textbook",
      kb_id: "synth-kb",
      kb_name: "synth-kb",
      title: "SYNTH Checked Candidate",
      source_kind: "file",
      source_id: "checked.pdf",
      recommended: true,
      checked: true,
    };
    const initial: CourseDraft = {
      ...draftFixture(),
      groups: [{ group: "textbook", candidates: [checkedCandidate, uncheckedCandidate] }],
      attached: [
        {
          id: "src_attached_unprefixed",
          kind: "file",
          source_id: "attached.pdf",
          kb_id: "synth-kb",
          kb_name: "synth-kb",
          label: "SYNTH Attached Unprefixed",
          candidate_id: null,
          available: true,
        },
      ],
    };
    api.listReadableLibraryBooks.mockResolvedValue([
      { kb_id: "admin:kb:synth-kb", kb_name: "synth-kb", document_id: "checked.pdf", title: "SYNTH Checked Candidate", edition: "" },
      { kb_id: "admin:kb:synth-kb", kb_name: "synth-kb", document_id: "attached.pdf", title: "SYNTH Attached Unprefixed", edition: "" },
      { kb_id: "admin:kb:synth-kb", kb_name: "synth-kb", document_id: "cand.pdf", title: "SYNTH Unchecked Candidate", edition: "" },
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

    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));
    const results = within(screen.getByTestId("book-picker-results"));
    expect(await results.findByText("SYNTH Unchecked Candidate")).toBeTruthy();
    expect(results.queryByText("SYNTH Checked Candidate")).toBeNull();
    expect(results.queryByText("SYNTH Attached Unprefixed")).toBeNull();

    fireEvent.click(results.getByText("SYNTH Unchecked Candidate"));
    expect(screen.getByText("1 sections · 3 textbooks · 0 knowledge bases")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.saveOutline).toHaveBeenCalled());
    expect(api.setCandidate).toHaveBeenCalledWith("draft_books", "cand_unprefixed", true);
    expect(api.addSource).not.toHaveBeenCalled();
  });
});
