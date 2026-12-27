import { render, screen } from "@testing-library/react";
import { vi } from "vitest";
import { CourseDraftPanel } from "@/components/space/learning/CourseDraftPanel";
import type { CourseDraft, CourseDraftCandidate } from "@/lib/course-api";
import type { MapModule } from "@/lib/learning-api";
import { api } from "./course-draft-textbooks-mocks";

export { api };

export function section(id: string, name: string): MapModule {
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

export function candidate(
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

export const SELECTED = candidate("cand_selected", "SYNTH Selected Reference", true, true);
export const SECOND = candidate("cand_second", "SYNTH Selected Second", true);
export const HIDDEN = candidate("cand_hidden", "SYNTH Unselected Reference", false, true);

export const KB_CHECKED: CourseDraftCandidate = {
  id: "cand_kb_checked",
  group: "exercise",
  kb_name: "synth-exercises",
  title: "SYNTH Checked KB",
  source_kind: "knowledge_base",
  source_id: "synth-exercises",
  recommended: true,
  checked: true,
};
export const KB_UNCHECKED: CourseDraftCandidate = {
  id: "cand_kb_unchecked",
  group: "standard",
  kb_name: "synth-standards",
  title: "SYNTH Unchecked KB",
  source_kind: "knowledge_base",
  source_id: "synth-standards",
  recommended: false,
  checked: false,
};
export const NOTE_UNCHECKED: CourseDraftCandidate = {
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

export function draftFixture(): CourseDraft {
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

export function renderPanel() {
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

export function textbookRow(title: string): HTMLElement {
  return screen.getByText(title).closest("li")!;
}

export function resetCourseDraftTextbookApi() {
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
}
