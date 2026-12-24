// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * CoursePickerDialog: picker, create flow, and the course path a learning conversation takes after create
 * (in place on the chat page, no redirect).
 *
 * Seam:
 *   export function CoursePickerDialog(props: { open: boolean; sessionId: string;
 *       bindingState: "none" | "pending" | "declined" | "bound"; onClose: () => void; onChanged?: () => void })
 *   Opening it runs listCourses({ status: "active" }) and lists the results as buttons labelled with the course name.
 *   Clicking a result submits at once: resolve for pending, declined or none; correct for bound.
 *   The create form is the element with data-testid="course-create-form". Its first <input> is the name and its
 *   first <select> is the discipline (discipline vocabulary); the medical sub-discipline select is the second
 *   <select> and appears only for medical. Submitting the form is fireEvent.submit(form).
 *   Errors reject with .code (and .existing for course_exists), as course-api.test.ts states.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "../../fixtures/mock-academic-metadata";
import type { ComponentType } from "react";

import { initI18n } from "@/i18n/init";
// Loaded in beforeEach (not statically) so a missing component fails each test, not the whole file.
const PICKER_MODULE = "../../../components/chat/home/CoursePickerDialog";
type Props = Record<string, unknown>;
let CoursePickerDialog: ComponentType<Props>;

const api = vi.hoisted(() => ({
  listCourses: vi.fn(),
  lookupCourse: vi.fn(),
  createCourse: vi.fn(),
  suggestCourseName: vi.fn(),
  getCourseSession: vi.fn(),
  putCourseBinding: vi.fn(),
  declineCourse: vi.fn(),
  dismissCourseProposal: vi.fn(),
  markCourseOutlinePrompted: vi.fn(),
}));
const router = vi.hoisted(() => ({
  push: vi.fn(),
  replace: vi.fn(),
  refresh: vi.fn(),
  prefetch: vi.fn(),
  back: vi.fn(),
}));

vi.mock("next/navigation", () => ({ useRouter: () => router }));
vi.mock("@/lib/course-api", () => api);
// The open learning conversation: a binding change gives it the course's path in place.
const chat = vi.hoisted(() => ({
  state: { sessionId: "sess_1", workspaceMode: "mastery_path" },
  setMasteryPathId: vi.fn(),
}));
vi.mock("@/features/chat/ChatStateAdapter", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useOptionalChatStateAdapter: () => chat,
}));

initI18n("zh");

const LINEAR = { course_id: "crs_1", canonical_name: "线性代数", discipline: "math", discipline_sub: "", aliases: [], path_id: "path_1", path_status: "draft", kind: "single_book", books: [], status: "active", origin: "user", revision: 1, created_at: 0, updated_at: 0, outline_prompted_at: null };

function errorWith(code: string, extra: Record<string, unknown> = {}) {
  return Object.assign(new Error(code), { code, ...extra });
}

function redirects(): string[] {
  return [...router.push.mock.calls, ...router.replace.mock.calls].map((call) => String(call[0]));
}

beforeEach(async () => {
  CoursePickerDialog = (await import(/* @vite-ignore */ PICKER_MODULE)).CoursePickerDialog as ComponentType<Props>;
  api.listCourses.mockResolvedValue({ courses: [LINEAR] });
  api.lookupCourse.mockResolvedValue({ exact: null, alias_hit: null, similar: [] });
  api.createCourse.mockResolvedValue({ course: { course_id: "crs_9", path_id: "path_9" }, binding: { state: "bound" } });
  api.suggestCourseName.mockResolvedValue({ suggested_name: "", suggested_discipline: "" });
  api.getCourseSession.mockResolvedValue({ binding: null, course: null, proposals: [] });
  api.putCourseBinding.mockResolvedValue({ binding: { state: "bound" }, backfilled_rows: 0, mastery_rows_left_on_previous_path: 0 });
});

function open(bindingState: "none" | "pending" | "declined" | "bound") {
  return render(<CoursePickerDialog open sessionId="sess_1" bindingState={bindingState} onClose={vi.fn()} />);
}

function createForm(): HTMLFormElement {
  return screen.getByTestId("course-create-form") as HTMLFormElement;
}

describe("the picker chooses resolve or correct from the binding state", () => {
  it("searches active courses when it opens", async () => {
    open("pending");
    await waitFor(() => expect(api.listCourses).toHaveBeenCalled());
    expect(api.listCourses.mock.calls[0][0]).toEqual(expect.objectContaining({ status: "active" }));
    expect(await screen.findByRole("button", { name: /线性代数/ })).toBeInTheDocument();
  });

  it("pending: choosing a course resolves", async () => {
    open("pending");
    fireEvent.click(await screen.findByRole("button", { name: /线性代数/ }));
    await waitFor(() =>
      expect(api.putCourseBinding).toHaveBeenCalledWith("sess_1", expect.objectContaining({ course_id: "crs_1", mode: "resolve" })),
    );
  });

  it("declined: choosing a course resolves", async () => {
    open("declined");
    fireEvent.click(await screen.findByRole("button", { name: /线性代数/ }));
    await waitFor(() =>
      expect(api.putCourseBinding).toHaveBeenCalledWith("sess_1", expect.objectContaining({ course_id: "crs_1", mode: "resolve" })),
    );
  });

  it("bound: choosing a course corrects the binding and redirects to its path (5)", async () => {
    open("bound");
    fireEvent.click(await screen.findByRole("button", { name: /线性代数/ }));
    await waitFor(() =>
      expect(api.putCourseBinding).toHaveBeenCalledWith("sess_1", expect.objectContaining({ course_id: "crs_1", mode: "correct" })),
    );
    await waitFor(() => expect(api.getCourseSession).toHaveBeenCalledWith("sess_1"));
  });
});

describe("the create flow", () => {
  it("lookup runs before creation, and creation binds the session, which takes the new course path in place", async () => {
    api.getCourseSession.mockResolvedValue({ binding: { state: "bound" }, course: { course_id: "crs_9", path_id: "path_9" }, proposals: [] });
    open("none");
    await screen.findByRole("option", { name: "数学" });
    const form = createForm();
    const [name] = Array.from(form.querySelectorAll("input"));
    const [discipline] = Array.from(form.querySelectorAll("select"));
    fireEvent.change(name, { target: { value: "线性代数" } });
    fireEvent.change(discipline, { target: { value: "math" } });
    fireEvent.submit(form);

    await waitFor(() => expect(api.lookupCourse).toHaveBeenCalledWith({ name: "线性代数", discipline: "math" }));
    await waitFor(() => expect(api.createCourse).toHaveBeenCalled());
    expect(api.lookupCourse.mock.invocationCallOrder[0]).toBeLessThan(api.createCourse.mock.invocationCallOrder[0]);
    expect(api.createCourse).toHaveBeenCalledWith(
      expect.objectContaining({ discipline: "math", canonical_name: "线性代数", session_id: "sess_1" }),
    );
    // No route of its own to redirect to; the chat page keeps the conversation.
    await waitFor(() => expect(chat.setMasteryPathId).toHaveBeenCalledWith("path_9"));
    expect(redirects()).toEqual([]);
  });

  it("medical carries the discipline_sub choice; the sub-discipline list is the sheet vocabulary", async () => {
    open("none");
    await screen.findByRole("option", { name: "数学" });
    const form = createForm();
    const [name] = Array.from(form.querySelectorAll("input"));
    const [discipline] = Array.from(form.querySelectorAll("select"));
    const values = Array.from(discipline.options).map((o) => o.value).filter(Boolean);
    expect(values.sort()).toEqual(["chemistry", "cs", "engineering", "math", "medical", "other", "physics"]);

    fireEvent.change(discipline, { target: { value: "medical" } });
    const sub = Array.from(createForm().querySelectorAll("select"))[1] as HTMLSelectElement;
    expect(Array.from(sub.options).map((o) => o.value).filter(Boolean).sort()).toEqual(
      ["anatomy", "clinical", "evidence", "molecular", "physiology"],
    );
    fireEvent.change(name, { target: { value: "生理学" } });
    fireEvent.change(sub, { target: { value: "physiology" } });
    fireEvent.submit(createForm());
    await waitFor(() =>
      expect(api.createCourse).toHaveBeenCalledWith(
        expect.objectContaining({ discipline: "medical", discipline_sub: "physiology", canonical_name: "生理学" }),
      ),
    );
  });

  it("a 409 course_exists offers 归入既有课程, which resolves to the existing course", async () => {
    api.createCourse.mockRejectedValue(
      errorWith("course_exists", { existing: { ...LINEAR, course_id: "crs_1" } }),
    );
    open("none");
    await screen.findByRole("option", { name: "数学" });
    const form = createForm();
    fireEvent.change(form.querySelector("input") as HTMLInputElement, { target: { value: "线性代数" } });
    fireEvent.change(form.querySelector("select") as HTMLSelectElement, { target: { value: "math" } });
    fireEvent.submit(form);

    fireEvent.click(await screen.findByRole("button", { name: /归入既有课程/ }));
    await waitFor(() =>
      expect(api.putCourseBinding).toHaveBeenCalledWith("sess_1", expect.objectContaining({ course_id: "crs_1", mode: "resolve" })),
    );
  });

  it("a 503 suggestion_unavailable does not block creation", async () => {
    api.suggestCourseName.mockRejectedValue(errorWith("suggestion_unavailable", { status: 503 }));
    open("none");
    await screen.findByRole("option", { name: "数学" });
    const form = createForm();
    fireEvent.change(form.querySelector("input") as HTMLInputElement, { target: { value: "线性代数" } });
    fireEvent.change(form.querySelector("select") as HTMLSelectElement, { target: { value: "math" } });
    fireEvent.submit(form);
    await waitFor(() => expect(api.createCourse).toHaveBeenCalled());
  });
});
