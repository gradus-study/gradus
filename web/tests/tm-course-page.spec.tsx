// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The course page's outline, conversations, books, practice, and course actions.
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";
import { readPracticeCount, savePracticeCount } from "@/lib/practice-count";
import { api, cleanupMyLearningTest, fetchCalls, notifications, setupMyLearningTest } from "@/tests/helpers/tm-my-learning-support";

vi.mock("next/navigation", () => ({
  usePathname: () => "/learning",
  useRouter: () => ({ push: api.push, replace: api.replace }),
  useParams: () => ({ courseId: api.courseParam }),
}));

const { TmCourseDetail } = await import("@/features/ui-layout/tm/learning/TmCourseDetail");
const { default: CoursePage } = await import("@/app/(workspace)/learning/courses/[courseId]/page");

beforeEach(() => setupMyLearningTest());
afterEach(() => cleanupMyLearningTest());

describe("course page", () => {
  it("loads a course with removed generated material while keeping textbook links", async () => {
    api.courses[0].books = [{
      kb_name: "Calculus shelf",
      document_key: "bk_deleted",
      unavailable_reason: "deleted",
      unresolved: false,
    }];
    api.topics[0].sources.push({
      ...api.topics[0].sources[0],
      id: "legacy-generated",
      kind: "book",
      source_id: "bk_deleted",
      label: "Old generated material",
      available: false,
    });
    render(<TmCourseDetail courseId="calc" />);
    fireEvent.click(await screen.findByRole("tab", { name: /Books/ }));
    expect(screen.getByText("Removed material")).toBeTruthy();
    expect(screen.getByText("Deleted")).toBeTruthy();
    expect(screen.getByText("Old generated material")).toBeTruthy();
    expect(screen.queryByRole("link", { name: /Old generated material/ })).toBeNull();
    expect(screen.getByRole("link", { name: /Thomas' Calculus/ }).getAttribute("href"))
      .toBe("/knowledge-bases/Calculus%20shelf");
  });

  it("matches course book availability by library when document keys collide", async () => {
    api.courses[0].books = [
      {
        kb_name: "revoked-library",
        document_key: "same.pdf",
        unavailable_reason: "revoked",
        unresolved: false,
        available: false,
      },
      {
        kb_name: "available-library",
        document_key: "same.pdf",
        unavailable_reason: null,
        unresolved: false,
        available: true,
      },
    ];
    api.topics = [
      {
        ...api.topics[0],
        sources: [
          {
            ...api.topics[0].sources[0],
            id: "src_revoked",
            source_id: "same.pdf",
            label: "SYNTH Revoked Library Book",
            available: true,
            metadata: { kb_name: "revoked-library" },
          },
          {
            ...api.topics[0].sources[0],
            id: "src_available",
            source_id: "same.pdf",
            label: "SYNTH Available Library Book",
            available: true,
            metadata: { kb_name: "available-library" },
          },
        ],
      },
    ];

    render(<TmCourseDetail courseId="calc" />);
    fireEvent.click(await screen.findByRole("tab", { name: /Books/ }));

    const revokedRow = screen.getByText("SYNTH Revoked Library Book").closest("li")!;
    const availableRow = screen.getByText("SYNTH Available Library Book").closest("li")!;
    expect(within(revokedRow).getByText("Shared access revoked")).toBeTruthy();
    expect(within(availableRow).queryByText("Shared access revoked")).toBeNull();
  });

  it("shows progress, the outline with the current section, and the course's conversations, books and reviews", async () => {
    render(<TmCourseDetail courseId="calc" />);
    expect(await screen.findByRole("heading", { level: 1, name: /Calculus/ })).toBeTruthy();
    expect(screen.getByRole("progressbar", { name: "Course progress" }).getAttribute("aria-valuenow")).toBe("41");
    const current = screen.getByText("Current").closest("li")!;
    expect(within(current).getByText("Derivatives")).toBeTruthy();
    expect(screen.getAllByRole("img", { name: "Mastery 3/3" })).toHaveLength(1);

    const chats = screen.getByRole("tabpanel");
    expect(within(chats).getByRole("link", { name: /Limits/ }).getAttribute("href")).toBe("/chat/s1");
    expect(within(chats).queryByText("Archived on its own")).toBeNull();

    fireEvent.click(screen.getByRole("tab", { name: /Books/ }));
    expect(screen.getByRole("link", { name: /Thomas' Calculus/ }).getAttribute("href")).toBe("/knowledge-bases/Calculus%20shelf");

    fireEvent.click(screen.getByRole("tab", { name: /Practice/ }));
    expect(screen.getByText("Due for review: 2")).toBeTruthy();
    expect(screen.getByText("Limit laws")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Start learning" }));
    expect(api.push).toHaveBeenCalledWith("/chat?mode=learning&path=p_calc");
  });

  it("archives the course from its menu, says where it went and returns to My learning", async () => {
    render(<TmCourseDetail courseId="calc" />);
    fireEvent.click(await screen.findByRole("button", { name: "Course options: Calculus" }));
    // No "adjust learning plan" until the backend can reopen a plan.
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual(["Rename", "Archive course"]);
    await act(async () => fireEvent.click(screen.getByRole("menuitem", { name: "Archive course" })));
    expect(
      fetchCalls.some((call) => call.method === "POST" && call.pathname === "/api/courses/calc/archive"),
    ).toBe(true);
    expect(notifications).toContainEqual(
      expect.objectContaining({ message: expect.stringContaining("Calculus"), tone: "success" }),
    );
    expect(api.replace).toHaveBeenCalledWith("/learning");
  });

  it("moves between course tabs with the arrows, Home and End", async () => {
    render(<TmCourseDetail courseId="calc" />);
    const chats = await screen.findByRole("tab", { name: /Conversations/ });
    const books = screen.getByRole("tab", { name: /Books/ });
    const practice = screen.getByRole("tab", { name: /Practice/ });
    chats.focus();

    fireEvent.keyDown(chats, { key: "ArrowRight" });
    expect(books).toHaveFocus();
    fireEvent.keyDown(books, { key: "End" });
    expect(practice).toHaveFocus();
    fireEvent.keyDown(practice, { key: "Home" });
    expect(chats).toHaveFocus();
    fireEvent.keyDown(chats, { key: "ArrowLeft" });
    expect(practice).toHaveFocus();
  });

  it("practises a chapter from the practice tab: count first, then cards in the main area", async () => {
    savePracticeCount("chapter", 3);
    api.notebookEntries = {
      items: [
        { id: 41, created_at: 20 },
        { id: 42, created_at: 10 },
      ],
      total: 2,
    };
    api.practiceQuestion = {
      entry: {
        id: 41,
        session_id: "lesson",
        session_title: "Lesson",
        turn_id: "",
        question_id: "q41",
        question: "Differentiate x squared.",
        question_type: "single_choice",
        options: { A: "2x", B: "x" },
        correct_answer: "A",
        explanation: "The power rule.",
        difficulty: "",
        user_answer: "",
        source: "mastery_path",
        material_id: "",
        material_title: "",
        section_id: "",
        section_title: "",
        score_trend: "new",
        is_correct: false,
        resolved: false,
        bookmarked: false,
        followup_session_id: "",
        created_at: 20,
        updated_at: 20,
      },
      state: { version: 0, review_count: 0, is_mistake: false, due_at: null },
    };

    render(<TmCourseDetail courseId="calc" />);
    fireEvent.click(await screen.findByRole("tab", { name: /Practice/ }));

    // The outline has no per-section practice shortcut; the chapter row is the way in.
    expect(screen.queryByRole("button", { name: /practice this section/i })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Derivatives" }));

    const dialog = await screen.findByRole("dialog", { name: "Derivatives" });
    expect(within(dialog).getByLabelText("Number of questions")).toHaveValue(3);
    fireEvent.change(within(dialog).getByLabelText("Number of questions"), { target: { value: "7" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Start practice" }));

    // The count reaches the bank read, and the recalled preference is written only now.
    await waitFor(() =>
      expect(
        fetchCalls.some(
          (call) =>
            call.method === "GET" &&
            call.pathname === "/api/question-notebook/entries" &&
            call.searchParams.get("mastery_path_id") === "p_calc" &&
            call.searchParams.get("knowledge_point_id") === "k2" &&
            call.searchParams.get("limit") === "7",
        ),
      ).toBe(true),
    );
    expect(readPracticeCount("chapter")).toBe(7);
    expect(await screen.findByText("Differentiate x squared.")).toBeTruthy();
    expect(screen.getByText("2 remaining")).toBeTruthy();
    // Review stays in the main area: the sheet has closed and nothing is modal.
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("renames the course against the revision it shows", async () => {
    render(<TmCourseDetail courseId="calc" />);
    fireEvent.click(await screen.findByRole("button", { name: "Course options: Calculus" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Rename" }));
    const input = await screen.findByRole("textbox", { name: "Course name" });
    fireEvent.change(input, { target: { value: "Calculus I" } });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Save" })));
    const renameCall = fetchCalls.find(
      (call) => call.method === "PATCH" && call.pathname === "/api/courses/calc",
    );
    expect(renameCall?.json()).toEqual({ revision: 3, canonical_name: "Calculus I" });
  });

  it("says a malformed address names no course", async () => {
    api.courseParam = "%E0%A4%A";
    render(<CoursePage />);
    expect(await screen.findByText("This course could not be found.")).toBeTruthy();
  });

  it("does not show an archived course: back to My learning", async () => {
    render(<TmCourseDetail courseId="linalg" />);
    await waitFor(() => expect(api.replace).toHaveBeenCalledWith("/learning"));
    expect(notifications).toContainEqual(
      expect.objectContaining({ message: expect.stringContaining("Linear algebra") }),
    );
  });
});
