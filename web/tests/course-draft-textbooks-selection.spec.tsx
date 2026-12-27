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
import type { CourseDraft } from "@/lib/course-api";
import { initI18n } from "@/i18n/init";
import {
  api, draftFixture, renderPanel, textbookRow, resetCourseDraftTextbookApi,
} from "./helpers/course-draft-textbooks";

vi.mock("@/lib/course-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/course-api")>();
  const helper = await import("./helpers/course-draft-textbooks-mocks");
  return helper.withCourseDraftTextbooksApi(actual);
});

initI18n("en");

describe("course draft reference textbooks", () => {
  beforeEach(() => resetCourseDraftTextbookApi());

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
});
