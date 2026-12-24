// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The course draft's reference textbooks are a selection, not the whole library.
 *
 * Only checked books are listed; 「加教材」 opens the shared book picker over the draft's textbook
 * candidates, picked books join the list, and the same candidate PUT / footer count keep working.
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { CourseDraftCard } from "@/components/space/learning/CourseDraftCard";
import { CourseDraftPanel } from "@/components/space/learning/CourseDraftPanel";
import type { CourseDraft, CourseDraftCandidate } from "@/lib/course-api";
import { partitionDraftCandidates } from "@/lib/course-draft-selection";
import type { MapModule } from "@/lib/learning-api";
import { initI18n } from "@/i18n/init";

const api = vi.hoisted(() => ({
  fetchDraft: vi.fn(),
  setCandidate: vi.fn(),
  addSource: vi.fn(),
  saveOutline: vi.fn(),
  removeSource: vi.fn(),
  fetchVersion: vi.fn(),
  announce: vi.fn(),
  listReadableLibraryBooks: vi.fn(),
}));

vi.mock("@/lib/course-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/course-api")>()),
  fetchCourseDraft: api.fetchDraft,
  setCourseDraftCandidate: api.setCandidate,
  addCourseDraftSource: api.addSource,
  saveCourseDraftOutline: api.saveOutline,
  removeCourseDraftSource: api.removeSource,
  fetchCourseDraftVersion: api.fetchVersion,
  announceCourseDraftChanged: api.announce,
  listReadableLibraryBooks: api.listReadableLibraryBooks,
}));

initI18n("en");

function section(id: string, name: string): MapModule {
  return {
    id,
    name,
    objective: "",
    order: 0,
    mastered: 0,
    total: 1,
    knowledge_points: [
      {
        id: `${id}-kp`,
        name: `${name} point`,
        type: "concept",
        prerequisite_ids: [],
        topic_source_ids: [],
        status: "new",
        mastery: 0,
        mastery_source: "",
        override_note: "",
      },
    ],
  };
}

function candidate(
  id: string,
  title: string,
  checked: boolean,
  recommended = false,
): CourseDraftCandidate {
  return {
    id,
    group: "textbook",
    kb_id: "admin:kb:synth-kb",
    kb_name: "synth-kb",
    title,
    source_kind: "file",
    source_id: `${id}.pdf`,
    recommended,
    checked,
  };
}

const SELECTED = candidate("cand_selected", "SYNTH Selected Reference", true, true);
const SECOND = candidate("cand_second", "SYNTH Selected Second", true);
const HIDDEN = candidate("cand_hidden", "SYNTH Unselected Reference", false, true);

const KB_CHECKED: CourseDraftCandidate = {
  id: "cand_kb_checked",
  group: "exercise",
  kb_name: "synth-exercises",
  title: "SYNTH Checked KB",
  source_kind: "knowledge_base",
  source_id: "synth-exercises",
  recommended: true,
  checked: true,
};
const KB_UNCHECKED: CourseDraftCandidate = {
  id: "cand_kb_unchecked",
  group: "standard",
  kb_name: "synth-standards",
  title: "SYNTH Unchecked KB",
  source_kind: "knowledge_base",
  source_id: "synth-standards",
  recommended: false,
  checked: false,
};
const NOTE_UNCHECKED: CourseDraftCandidate = {
  id: "cand_note_unchecked",
  group: "lecture",
  kb_id: "admin:kb:synth-kb",
  kb_name: "synth-kb",
  title: "SYNTH Lecture (笔记)",
  source_kind: "file",
  source_id: "lecture-1.pdf",
  document_kind: "note",
  recommended: false,
  checked: false,
};

function draftFixture(): CourseDraft {
  return {
    path_id: "draft_books",
    path_revision: 4,
    course: {
      course_id: "crs_books",
      canonical_name: "Signals",
      discipline: "engineering",
      path_status: "designing",
      books: [],
      revision: 1,
    },
    outline: [section("s1", "Limits")],
    groups: [
      { group: "textbook", candidates: [SELECTED, SECOND, HIDDEN] },
      { group: "exercise", candidates: [KB_CHECKED] },
      { group: "standard", candidates: [KB_UNCHECKED] },
      { group: "lecture", candidates: [NOTE_UNCHECKED] },
    ],
    attached: [],
    ranker: "rules",
    version: 0,
    user_modified: false,
  };
}

function renderPanel() {
  const draft = draftFixture();
  render(
    <CourseDraftPanel
      draft={draft}
      sessionId="sess_books"
      busy={false}
      onClose={vi.fn()}
      onReload={async () => draft}
      onAbandoned={vi.fn()}
      returnFocusRef={{ current: null }}
    />,
  );
  return draft;
}

function textbookRow(title: string): HTMLElement {
  return screen.getByText(title).closest("li")!;
}

describe("course draft reference textbooks", () => {
  beforeEach(() => {
    const draft = draftFixture();
    api.setCandidate.mockReset().mockResolvedValue(draft);
    api.addSource.mockReset().mockResolvedValue(draft);
    api.saveOutline.mockReset().mockResolvedValue(draft);
    api.fetchVersion.mockReset().mockResolvedValue({});
    api.listReadableLibraryBooks.mockReset().mockResolvedValue([
      { kb_id: "admin:kb:synth-kb", kb_name: "synth-kb", document_key: "cand_selected.pdf", title: "SYNTH Selected Reference", edition: "" },
      { kb_id: "admin:kb:synth-kb", kb_name: "synth-kb", document_key: "cand_second.pdf", title: "SYNTH Selected Second", edition: "" },
      { kb_id: "admin:kb:synth-kb", kb_name: "synth-kb", document_key: "cand_hidden.pdf", title: "SYNTH Unselected Reference", edition: "" },
      { kb_id: "admin:kb:synth-other-kb", kb_name: "synth-other-kb", document_key: "extra.pdf", title: "SYNTH Extra Library Book", edition: "2" },
      { kb_id: "admin:kb:synth-kb", kb_name: "synth-kb", document_key: "lecture-1.pdf", title: "SYNTH Lecture (笔记)", edition: "" },
    ]);
  });

  it("lists only the checked textbooks and keeps the recommended marker", async () => {
    renderPanel();

    expect(screen.getByText("SYNTH Selected Reference")).toBeTruthy();
    expect(screen.getByText("SYNTH Selected Second")).toBeTruthy();
    expect(screen.queryByText("SYNTH Unselected Reference")).toBeNull();
    expect(within(textbookRow("SYNTH Selected Reference")).getByText("Recommended")).toBeTruthy();
    // The footer counts only the selected textbooks and knowledge bases.
    expect(screen.getByText("1 sections · 2 textbooks · 1 knowledge bases")).toBeTruthy();
    await act(async () => {});
  });

  it("adds books through the shared picker over the full library and removes one via the remove button", async () => {
    renderPanel();

    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));
    // Two libraries -> chip row and per-book library labels appear just like SourceFormDialog.
    expect(await screen.findByTestId("book-picker-kb-chips")).toBeTruthy();
    const results = within(screen.getByTestId("book-picker-results"));
    // Already-selected books are left out of the picker.
    expect(results.queryByText("SYNTH Selected Reference")).toBeNull();
    expect(results.getByText("SYNTH Unselected Reference")).toBeTruthy();
    expect(results.getByText("SYNTH Extra Library Book")).toBeTruthy();

    fireEvent.click(results.getByText("SYNTH Unselected Reference"));
    expect(screen.getByText("SYNTH Unselected Reference")).toBeTruthy();
    expect(within(textbookRow("SYNTH Unselected Reference")).getByText("Recommended")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));
    fireEvent.click(
      within(textbookRow("SYNTH Selected Second")).getByRole("button", {
        name: "Remove “SYNTH Selected Second”",
      }),
    );
    expect(screen.queryByText("SYNTH Selected Second")).toBeNull();
  });

  it("saves both candidate picks and non-candidate library books", async () => {
    renderPanel();

    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));
    const results = within(screen.getByTestId("book-picker-results"));
    fireEvent.click(await results.findByText("SYNTH Unselected Reference"));
    fireEvent.click(results.getByText("SYNTH Extra Library Book"));
    expect(screen.getByText("1 sections · 4 textbooks · 1 knowledge bases")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));
    fireEvent.click(
      within(textbookRow("SYNTH Selected Second")).getByRole("button", {
        name: "Remove “SYNTH Selected Second”",
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(api.saveOutline).toHaveBeenCalled());
    expect(api.setCandidate).toHaveBeenCalledTimes(2);
    expect(api.setCandidate).toHaveBeenNthCalledWith(1, "draft_books", "cand_second", false);
    expect(api.setCandidate).toHaveBeenNthCalledWith(2, "draft_books", "cand_hidden", true);
    expect(api.addSource).toHaveBeenCalledWith("draft_books", {
      kb_id: "admin:kb:synth-other-kb",
      document_key: "extra.pdf",
      title: "SYNTH Extra Library Book",
    });
  });

  it("excludes notes from knowledge bases and adds them through the book picker instead", async () => {
    renderPanel();

    expect(screen.getByText("SYNTH Checked KB")).toBeTruthy();
    expect(screen.queryByText("SYNTH Unchecked KB")).toBeNull();
    expect(screen.queryByText("SYNTH Lecture (笔记)")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Add knowledge base" }));
    const kbPicker = screen.getByTestId("kb-picker");
    const kbResults = within(screen.getByTestId("kb-picker-results"));
    expect(kbResults.queryByText("SYNTH Checked KB")).toBeNull();
    expect(kbResults.getByText("SYNTH Unchecked KB")).toBeTruthy();
    expect(kbResults.queryByText("SYNTH Lecture (笔记)")).toBeNull();

    fireEvent.change(within(kbPicker).getByRole("combobox"), { target: { value: "笔记" } });
    expect(kbResults.queryByText("SYNTH Lecture (笔记)")).toBeNull();
    expect(kbResults.getByText("No matching knowledge bases")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));
    const bookResults = within(screen.getByTestId("book-picker-results"));
    fireEvent.click(await bookResults.findByText("SYNTH Lecture (笔记)"));
    expect(screen.getByText("SYNTH Lecture (笔记)")).toBeTruthy();
    expect(screen.getByText("1 sections · 3 textbooks · 1 knowledge bases")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.saveOutline).toHaveBeenCalled());
    expect(api.setCandidate).toHaveBeenCalledWith("draft_books", "cand_note_unchecked", true);
    expect(api.addSource).not.toHaveBeenCalled();
  });

  it("keeps a saved non-candidate book under Reference textbooks and in counts after reload", async () => {
    const initial = draftFixture();
    const reloaded: CourseDraft = {
      ...initial,
      path_revision: 5,
      attached: [
        {
          id: "src_extra",
          kind: "file",
          source_id: "extra.pdf",
          kb_id: "admin:kb:synth-other-kb",
          kb_name: "synth-other-kb",
          label: "SYNTH Extra Library Book",
          candidate_id: null,
          available: true,
        },
      ],
    };
    api.addSource.mockResolvedValueOnce(reloaded);
    api.saveOutline.mockResolvedValueOnce(reloaded);

    let current = initial;
    const onReload = vi.fn(async () => {
      current = reloaded;
      return reloaded;
    });

    const { rerender } = render(
      <CourseDraftPanel
        draft={current}
        sessionId="sess_books"
        busy={false}
        onClose={vi.fn()}
        onReload={onReload}
        onAbandoned={vi.fn()}
        returnFocusRef={{ current: null }}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));
    const results = within(screen.getByTestId("book-picker-results"));
    fireEvent.click(await results.findByText("SYNTH Extra Library Book"));
    expect(screen.getByText("1 sections · 3 textbooks · 1 knowledge bases")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onReload).toHaveBeenCalled());

    rerender(
      <CourseDraftPanel
        draft={reloaded}
        sessionId="sess_books"
        busy={false}
        onClose={vi.fn()}
        onReload={onReload}
        onAbandoned={vi.fn()}
        returnFocusRef={{ current: null }}
      />,
    );

    expect(screen.queryByText("Other materials")).toBeNull();
    expect(screen.getByText("SYNTH Extra Library Book")).toBeTruthy();
    expect(within(textbookRow("SYNTH Extra Library Book")).queryByText("synth-other-kb")).toBeNull();
    expect(within(textbookRow("SYNTH Extra Library Book")).queryByText("admin:kb:synth-other-kb")).toBeNull();
    expect(screen.getByText("1 sections · 3 textbooks · 1 knowledge bases")).toBeTruthy();

    // Still excluded from the book picker after reload.
    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));
    const reopenedResults = within(screen.getByTestId("book-picker-results"));
    await waitFor(() => expect(reopenedResults.queryByText("SYNTH Extra Library Book")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Add textbook" }));

    // Clicking the trailing remove button on the reloaded non-candidate book removes it via removeCourseDraftSource.
    api.removeSource.mockResolvedValueOnce(initial);
    fireEvent.click(
      within(textbookRow("SYNTH Extra Library Book")).getByRole("button", {
        name: "Remove “SYNTH Extra Library Book”",
      }),
    );
    expect(screen.queryByText("SYNTH Extra Library Book")).toBeNull();
    expect(screen.getByText("1 sections · 2 textbooks · 1 knowledge bases")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.removeSource).toHaveBeenCalledWith("draft_books", "src_extra"));

    // Card summary also includes attached non-candidate file sources.
    api.fetchDraft.mockResolvedValueOnce(reloaded);
    render(<CourseDraftCard pathId="draft_books" revision={5} />);
    await waitFor(() =>
      expect(screen.getByText("1 sections · 3 textbooks · 1 knowledge bases")).toBeTruthy(),
    );
  });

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

  it("distinguishes same-name admin and user libraries by kb_id when excluding and saving", async () => {
    const initial: CourseDraft = {
      ...draftFixture(),
      attached: [
        {
          id: "src_admin_same",
          kind: "file",
          source_id: "shared.pdf",
          kb_id: "admin:kb:synth-kb",
          kb_name: "synth-kb",
          label: "SYNTH Admin Shared",
          candidate_id: null,
          available: true,
        },
      ],
    };
    api.listReadableLibraryBooks.mockResolvedValue([
      { kb_id: "admin:kb:synth-kb", kb_name: "synth-kb", document_key: "shared.pdf", title: "SYNTH Admin Shared", edition: "" },
      { kb_id: "user:kb:synth-kb", kb_name: "synth-kb", document_key: "shared.pdf", title: "SYNTH User Shared", edition: "" },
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
    expect(await results.findByText("SYNTH User Shared")).toBeTruthy();
    expect(results.queryByText("SYNTH Admin Shared")).toBeNull();

    fireEvent.click(results.getByText("SYNTH User Shared"));
    api.addSource.mockResolvedValueOnce({ ...initial, path_revision: 9 });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.saveOutline).toHaveBeenCalled());
    expect(api.addSource).toHaveBeenCalledWith("draft_books", {
      kb_id: "user:kb:synth-kb",
      document_key: "shared.pdf",
      title: "SYNTH User Shared",
    });
    expect(api.saveOutline).toHaveBeenCalledWith(
      "draft_books",
      expect.any(Array),
      9,
      expect.any(Object),
    );
  });

  it("checks matching upload candidates instead of duplicate-attaching via addCourseDraftSource", async () => {
    const uploadCandidate: CourseDraftCandidate = {
      id: "cand_upload_1",
      group: "upload",
      kb_id: "user:kb:uploads",
      kb_name: "uploads",
      title: "SYNTH Uploaded Book",
      source_kind: "file",
      source_id: "uploaded.pdf",
      recommended: false,
      checked: false,
    };
    const initial: CourseDraft = {
      ...draftFixture(),
      groups: [...draftFixture().groups, { group: "upload", candidates: [uploadCandidate] }],
    };
    api.listReadableLibraryBooks.mockResolvedValue([
      { kb_id: "user:kb:uploads", kb_name: "uploads", document_key: "uploaded.pdf", title: "SYNTH Uploaded Book", edition: "" },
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

  it("keeps catalog rows without a document_key yet and maps their ocr state to status", async () => {
    const actual = await vi.importActual<typeof import("@/lib/course-api")>("@/lib/course-api");
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          items: [
            {
              book_id: "b1",
              kb_id: "admin:kb:synth-kb",
              kb_name: "synth-kb",
              document_key: null,
              file_name: "queued.pdf",
              title: "SYNTH Queued Book",
              edition: "",
              ocr: { state: "queued" },
            },
            {
              book_id: "b2",
              kb_id: "admin:kb:synth-kb",
              kb_name: "synth-kb",
              document_key: "",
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
          document_key: "",
          title: "SYNTH Queued Book",
          status: "Queued",
        }),
        expect.objectContaining({
          document_key: "",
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
        document_key: `doc_${start + idx}.pdf`,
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
      { kb_id: "admin:kb:synth-kb", kb_name: "synth-kb", document_key: "checked.pdf", title: "SYNTH Checked Candidate", edition: "" },
      { kb_id: "admin:kb:synth-kb", kb_name: "synth-kb", document_key: "attached.pdf", title: "SYNTH Attached Unprefixed", edition: "" },
      { kb_id: "admin:kb:synth-kb", kb_name: "synth-kb", document_key: "cand.pdf", title: "SYNTH Unchecked Candidate", edition: "" },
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
        document_key: "fallback.pdf",
        title: "SYNTH Shared Title",
        edition: "",
        authors: ["Dave Brown"],
      },
      {
        kb_id: "admin:kb:synth-kb",
        kb_name: "synth-kb",
        document_key: "attached_et_al.pdf",
        title: "SYNTH Attached Et Al",
        edition: "",
        authors: ["Eve Black"],
        authors_et_al: true,
      },
      {
        kb_id: "admin:kb:synth-other-kb",
        kb_name: "synth-other-kb",
        document_key: "added_book.pdf",
        title: "SYNTH Added Book",
        edition: "",
        authors: ["Frank Miller", "Grace Lee"],
      },
      {
        kb_id: "admin:kb:synth-kb",
        kb_name: "synth-kb",
        document_key: "no_author.pdf",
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
              kb_id: "admin:kb:synth-kb",
              kb_name: "synth-kb",
              document_key: "doc.pdf",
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
          document_key: "doc.pdf",
          authors: ["Alice Smith", "Bob Jones"],
          authors_et_al: true,
        }),
      ]);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
