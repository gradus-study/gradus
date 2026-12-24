// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The Gradus shell's new-course dialog: both entries open it in
 * place, the one step asks discipline → goal → optional name, creation opens
 * the outline planning conversation, a duplicate name offers the existing
 * course, a failure stays in the dialog, and Esc gives focus back.
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/mock-academic-metadata";

import { CourseApiError, COURSE_SESSION_CHANGED_EVENT, type Course } from "@/lib/course-api";
import type { CourseMap } from "@/lib/course-map-api";
import type { MasteryTopic } from "@/lib/learning-api";
import type { SessionSummary } from "@/lib/session-api";
import { initI18n } from "@/i18n/init";

const api = vi.hoisted(() => ({
  courses: [] as Course[],
  map: { courses: [], sessions: {} } as CourseMap,
  sessions: [] as SessionSummary[],
  push: vi.fn(),
  replace: vi.fn(),
  pending: vi.fn(),
  createTopic: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  usePathname: () => "/learning",
  useRouter: () => ({ push: api.push, replace: api.replace }),
  useParams: () => ({}),
}));
vi.mock("next/dynamic", () => ({ default: () => () => null }));
vi.mock("@/hooks/useUiLayout", () => ({ useUiLayout: () => "tm" }));
vi.mock("@/hooks/useDevice", () => ({ useDevice: () => ({ isMobile: false }) }));
vi.mock("@/context/AppShellContext", () => ({
  useAppShell: () => ({ sidebarCollapsed: false, setSidebarCollapsed: vi.fn() }),
}));
vi.mock("@/hooks/useAuthStatus", () => ({
  useAuthStatus: () => ({
    enabled: true,
    isAdmin: false,
  }),
}));
vi.mock("@/lib/auth", () => ({
  fetchAuthStatus: () =>
    Promise.resolve({ enabled: true, authenticated: true, username: "lin", user_id: "u1", avatar: "", role: "user" }),
  logout: vi.fn(() => Promise.resolve()),
  AUTH_PROFILE_CHANGED_EVENT: "gradus:auth-profile-changed",
}));
vi.mock("@/components/UserAvatar", () => ({ UserAvatar: () => <span /> }));
vi.mock("@/lib/course-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/course-api")>()),
  listCourses: async () => ({ courses: api.courses }),
  createCourseTopic: (...args: unknown[]) => api.createTopic(...args),
}));
vi.mock("@/lib/course-map-api", () => ({
  EMPTY_COURSE_MAP: { courses: [], sessions: {} },
  fetchCourseMap: async () => api.map,
}));
vi.mock("@/lib/session-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/session-api")>()),
  listAllSessions: async () => api.sessions,
}));
vi.mock("@/lib/learning-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/learning-api")>()),
  fetchMasteryTopics: async () => [],
  fetchMasteryTopic: async () => null,
}));
vi.mock("@/lib/notebook-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/notebook-api")>()),
  listNotebookEntries: async () => ({ items: [], total: 0 }),
}));
vi.mock("@/lib/pending-prompt", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/pending-prompt")>()),
  setPendingPrompt: api.pending,
}));

const { TmLearningHome } = await import("@/features/ui-layout/tm/learning/TmLearningHome");
const { TmSidebarShell } = await import("@/features/ui-layout/tm/TmSidebarShell");

initI18n("en");

const OUTLINE_OPENING = "Plan this course with me, and help me pick suitable materials.";

function course(id: string, name: string): Course {
  return {
    course_id: id,
    discipline: "math",
    discipline_sub: "",
    canonical_name: name,
    aliases: [],
    path_id: `p_${id}`,
    path_status: "final",
    kind: "multi_book",
    books: [],
    status: "active",
    origin: "user_create",
    revision: 1,
    created_at: 0,
    updated_at: 0,
    outline_prompted_at: null,
  };
}

const sidebarHandlers = {
  onSelectSession: vi.fn(),
  onRenameSession: vi.fn(),
  onDeleteSession: vi.fn(),
  onOrganizeSession: vi.fn(),
  onNewChat: vi.fn(),
};

beforeEach(() => {
  api.courses = [];
  api.map = { courses: [], sessions: {} };
  api.sessions = [];
  api.createTopic.mockResolvedValue({ path_id: "p_new" } as MasteryTopic);
});

/** Opens the dialog from "My learning" and fills the two required fields. */
async function openFromLearningHome() {
  render(<TmLearningHome />);
  const trigger = await screen.findByRole("button", { name: "New course" });
  fireEvent.click(trigger);
  const dialog = await screen.findByRole("dialog", { name: "New course" });
  return { trigger, dialog };
}

function fillRequired(dialog: HTMLElement) {
  fireEvent.click(within(dialog).getByRole("radio", { name: "Physics" }));
  fireEvent.change(within(dialog).getByLabelText("Learning goal"), {
    target: { value: "Finish Signals and Systems" },
  });
}

describe("the two entries", () => {
  it("My learning's New course is a button that opens the dialog in place", async () => {
    const { dialog } = await openFromLearningHome();
    expect(dialog).toHaveAttribute("aria-modal", "true");
    // No jump back to the old page.
    expect(screen.queryByRole("link", { name: "New course" })).toBeNull();
    expect(api.push).not.toHaveBeenCalled();
  });

  it("the sidebar offers + beside Courses even with no course yet, and it opens the same dialog", async () => {
    render(<TmSidebarShell showSessions sessions={[]} {...sidebarHandlers} />);
    await act(async () => {});
    const heading = screen.getByRole("heading", { name: "Courses" });
    const section = heading.closest("section")!;
    // An empty course list says nothing extra: just the heading and the "+".
    expect(within(section).queryByRole("list")).toBeNull();
    expect(within(section).queryByText(/no course/i)).toBeNull();
    const add = within(section).getByRole("button", { name: "New course" });
    expect(add).toHaveAttribute("aria-haspopup", "dialog");
    fireEvent.click(add);
    expect(await screen.findByRole("dialog", { name: "New course" })).toHaveAttribute("aria-modal", "true");
  });

  it("ordinary accounts can open the course section and create a course", async () => {
    render(<TmSidebarShell showSessions sessions={[]} {...sidebarHandlers} />);
    await act(async () => {});
    expect(screen.getByRole("heading", { name: "Courses" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "New course" }));
    expect(await screen.findByRole("dialog", { name: "New course" })).toBeTruthy();
  });
});

describe("the dialog", () => {
  it("asks discipline, then the goal, then the optional name — nothing else", async () => {
    const { dialog } = await openFromLearningHome();
    const discipline = within(dialog).getByRole("group", { name: "Discipline" });
    const goal = within(dialog).getByLabelText("Learning goal");
    const name = within(dialog).getByLabelText("Course name (optional)");
    expect(discipline.compareDocumentPosition(goal) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(goal.compareDocumentPosition(name) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(dialog).getAllByRole("radio").map((radio) => radio.getAttribute("value"))).toEqual([
      "math", "physics", "cs", "engineering", "medical",
    ]);
    expect(within(dialog).getByRole("radio", { name: "Mathematics" })).toBeTruthy();
    expect(within(dialog).getByRole("radio", { name: "Medicine" })).toBeTruthy();
    expect(goal).toHaveAttribute("placeholder", "e.g. Finish Signals and Systems and be ready for the final exam");
    expect(name).toHaveAttribute("placeholder", "Leave blank to name it after the learning goal");
    // No "track as a course" switch and no materials step.
    expect(within(dialog).queryByRole("switch")).toBeNull();
    expect(within(dialog).queryByText(/materials/i)).toBeNull();
  });

  it("keeps Start planning disabled until the discipline and the goal are there", async () => {
    const { dialog } = await openFromLearningHome();
    const submit = within(dialog).getByRole("button", { name: "Start planning the course" });
    expect(submit).toBeDisabled();
    fireEvent.click(within(dialog).getByRole("radio", { name: "Physics" }));
    expect(submit).toBeDisabled();
    const goal = within(dialog).getByLabelText("Learning goal");
    fireEvent.change(goal, { target: { value: "Finish Signals and Systems" } });
    expect(submit).toBeEnabled();
    fireEvent.change(goal, { target: { value: "   " } });
    expect(submit).toBeDisabled();
  });

  it("creates the course and opens its outline planning conversation; the lists hear about it", async () => {
    let resolveCreate!: (topic: MasteryTopic) => void;
    api.createTopic.mockImplementation(() => new Promise<MasteryTopic>((resolve) => { resolveCreate = resolve; }));
    const changed = vi.fn();
    window.addEventListener(COURSE_SESSION_CHANGED_EVENT, changed);
    const { dialog } = await openFromLearningHome();
    fillRequired(dialog);
    fireEvent.click(within(dialog).getByRole("button", { name: "Start planning the course" }));
    // Submitting shows its busy state and cannot be pressed twice.
    expect(within(dialog).getByRole("button", { name: "Creating…" })).toBeDisabled();
    await act(async () => { resolveCreate({ path_id: "p_new" } as MasteryTopic); });
    // The name was left blank: the goal names the course.
    expect(api.createTopic).toHaveBeenCalledWith(
      expect.objectContaining({
        goal: "Finish Signals and Systems",
        modules: [],
        course: expect.objectContaining({ discipline: "physics", canonical_name: "Finish Signals and Systems" }),
      }),
    );
    await waitFor(() => expect(api.push).toHaveBeenCalledWith("/chat?mode=learning&path=p_new&kind=outline"));
    expect(api.pending).toHaveBeenCalledWith(OUTLINE_OPENING, "mastery_opening");
    expect(changed).toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).toBeNull();
    window.removeEventListener(COURSE_SESSION_CHANGED_EVENT, changed);
  });

  it("a duplicate name offers the existing course under the name field; it opens that course", async () => {
    api.createTopic.mockRejectedValue(
      new CourseApiError("course_exists", 409, "exists", course("calc", "Calculus")),
    );
    const { dialog } = await openFromLearningHome();
    fillRequired(dialog);
    const name = within(dialog).getByLabelText("Course name (optional)");
    fireEvent.change(name, { target: { value: "Calculus" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Start planning the course" }));
    const open = await within(dialog).findByRole("button", {
      name: "A course with this name already exists · Open “Calculus”",
    });
    expect(name.compareDocumentPosition(open) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(open);
    await waitFor(() => expect(api.push).toHaveBeenCalledWith("/learning/courses/calc"));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("a failure says why in the dialog and can be retried without closing it", async () => {
    api.createTopic.mockRejectedValueOnce(new CourseApiError("network_error", 0, "offline"));
    const { dialog } = await openFromLearningHome();
    fillRequired(dialog);
    fireEvent.click(within(dialog).getByRole("button", { name: "Start planning the course" }));
    expect(
      await within(dialog).findByText("The server could not be reached. Check your connection and try again."),
    ).toBeTruthy();
    expect(screen.getByRole("dialog", { name: "New course" })).toBeTruthy();
    expect(api.push).not.toHaveBeenCalled();
    const retry = within(dialog).getByRole("button", { name: "Start planning the course" });
    await waitFor(() => expect(retry).toBeEnabled());
    fireEvent.click(retry);
    await waitFor(() => expect(api.push).toHaveBeenCalledWith("/chat?mode=learning&path=p_new&kind=outline"));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("Esc closes it and gives focus back to the button that opened it", async () => {
    const { trigger, dialog } = await openFromLearningHome();
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(trigger).toHaveFocus();
  });
});
