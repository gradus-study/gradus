// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * CourseBindingNotice component: proposal notice, binding actions, redirect.
 *
 * Seam:
 *   export function CourseBindingNotice(props: { proposal: <the tm_course_proposal payload>; sessionId: string;
 *                                                disabled?: boolean })
 *   The component calls web/lib/course-api.ts (mocked here) and next/navigation useRouter (mocked here).
 *   `disabled` is true while the turn streams; the parent sets it.
 *   Label patterns the component must render (zh): see the expectations below.
 *   After a successful binding change a learning conversation takes its course's path, where path_id
 *   comes from GET /api/courses/sessions/{sid}. Learning conversations are a
 *   mode of the chat page and have no route of their own, so this happens in place — the chat state's
 *   setMasteryPathId(path_id) — and nothing navigates.
 */
import "../../fixtures/mock-academic-metadata";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ComponentType } from "react";

import { initI18n } from "@/i18n/init";
// Loaded in beforeEach (not statically) so a missing component fails each test, not the whole file.
const NOTICE_MODULE = "../../../components/chat/home/CourseBindingNotice";
type Props = Record<string, unknown>;
let CourseBindingNotice: ComponentType<Props>;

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
// The open learning conversation.
const chat = vi.hoisted(() => ({
  state: { sessionId: "sess_1", workspaceMode: "mastery_path" },
  setMasteryPathId: vi.fn(),
}));
vi.mock("@/features/chat/ChatStateAdapter", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useOptionalChatStateAdapter: () => chat,
}));

initI18n("zh");

let seq = 0;
function proposal(kind: string, extra: Record<string, unknown> = {}) {
  seq += 1;
  return {
    schema: "deeptutor.course_proposal.v1",
    proposal_id: `prop_${kind}_${seq}`,
    session_id: "sess_1",
    turn_id: "turn_1",
    binding_id: "bind_1",
    kind,
    status: "open",
    current: null,
    candidates: [],
    suggested_name: "",
    suggested_discipline: "",
    legacy_path_id: "",
    fallback: false,
    ...extra,
  };
}

const LINEAR = { course_id: "crs_a", canonical_name: "线性代数", discipline: "math", p: 0.62 };
const MATRIX = { course_id: "crs_b", canonical_name: "矩阵论", discipline: "math", p: null };
const NUMERIC = { course_id: "crs_c", canonical_name: "数值分析", discipline: "math", p: 0.41 };

beforeEach(async () => {
  CourseBindingNotice = (await import(/* @vite-ignore */ NOTICE_MODULE)).CourseBindingNotice as ComponentType<Props>;
  api.putCourseBinding.mockResolvedValue({
    binding: { state: "bound" },
    backfilled_rows: 0,
    mastery_rows_left_on_previous_path: 0,
  });
  api.getCourseSession.mockResolvedValue({
    binding: { state: "bound" },
    course: { course_id: "crs_a", path_id: "path_42" },
    proposals: [],
  });
  api.declineCourse.mockResolvedValue({ binding: { state: "declined" } });
  api.dismissCourseProposal.mockResolvedValue({ proposal: { status: "dismissed" } });
  api.createCourse.mockResolvedValue({ course: { course_id: "crs_9", path_id: "path_9" } });
  api.lookupCourse.mockResolvedValue({ exact: null, alias_hit: null, similar: [] });
  api.suggestCourseName.mockResolvedValue({ suggested_name: "", suggested_discipline: "" });
  api.markCourseOutlinePrompted.mockResolvedValue({ course: {} });
});

function redirects(): string[] {
  return [...router.push.mock.calls, ...router.replace.mock.calls].map((call) => String(call[0]));
}

describe("the five proposal kinds render", () => {
  it("attach_notice: one line 已归入《X》 · 点此更改", () => {
    render(
      <CourseBindingNotice
        sessionId="sess_1"
        proposal={proposal("attach_notice", {
          current: { course_id: "crs_a", canonical_name: "线性代数", discipline: "math" },
        })}
      />,
    );
    expect(document.body.textContent).toContain("已归入《线性代数》 · 点此更改");
  });

  it("candidates: up to three named candidates, a null p adds no number, fallback is marked", () => {
    const candidates = [LINEAR, MATRIX, NUMERIC];
    const { container, unmount } = render(
      <CourseBindingNotice sessionId="sess_1" proposal={proposal("candidates", { candidates, fallback: false })} />,
    );
    for (const row of candidates) {
      expect(document.body.textContent).toContain(row.canonical_name);
    }
    expect(document.body.textContent).toContain("都不是 / 新建课程");
    expect(document.body.textContent).toContain("不归入课程");
    expect(container.textContent).not.toContain("null");
    const normal = container.textContent;
    unmount();

    const fallback = render(
      <CourseBindingNotice sessionId="sess_1" proposal={proposal("candidates", { candidates, fallback: true })} />,
    );
    expect(fallback.container.textContent).not.toBe(normal);
  });

  it("create: the AI suggested name and the JEV discipline are pre-filled and editable", () => {
    const { container } = render(
      <CourseBindingNotice
        sessionId="sess_1"
        proposal={proposal("create", { suggested_name: "线性代数", suggested_discipline: "physics" })}
      />,
    );
    expect(document.body.textContent).toContain("建议新建课程");
    const name = container.querySelector("input") as HTMLInputElement;
    const discipline = container.querySelector("select") as HTMLSelectElement;
    expect(name.value).toBe("线性代数");
    expect(discipline.value).toBe("physics");
    fireEvent.change(name, { target: { value: "线性代数II" } });
    expect(name.value).toBe("线性代数II");
  });

  it("create with no suggestion leaves the name empty", () => {
    const { container } = render(
      <CourseBindingNotice sessionId="sess_1" proposal={proposal("create", { suggested_name: "" })} />,
    );
    expect((container.querySelector("input") as HTMLInputElement).value).toBe("");
  });

  it("shift: asks 这个问题似乎属于《Y》，切换？ with 切换 and 忽略", () => {
    render(
      <CourseBindingNotice
        sessionId="sess_1"
        proposal={proposal("shift", {
          current: { course_id: "crs_old", canonical_name: "概率论", discipline: "math" },
          candidates: [LINEAR],
        })}
      />,
    );
    expect(document.body.textContent).toContain("这个问题似乎属于《线性代数》，切换？");
    expect(screen.getByRole("button", { name: "切换" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "忽略" })).toBeInTheDocument();
  });

  it("upgrade: the discipline is required before confirming, and the name is editable", () => {
    const { container } = render(
      <CourseBindingNotice
        sessionId="sess_1"
        proposal={proposal("upgrade", { legacy_path_id: "path_legacy", suggested_name: "线性代数", suggested_discipline: "" })}
      />,
    );
    expect(document.body.textContent).toContain("把这条学习路径升级为课程《线性代数》？");
    const confirm = screen.getByRole("button", { name: /确认|升级|确定/ });
    expect(confirm).toBeDisabled();
    const discipline = container.querySelector("select") as HTMLSelectElement;
    fireEvent.change(discipline, { target: { value: "math" } });
    expect(confirm).toBeEnabled();
    const name = container.querySelector("input") as HTMLInputElement;
    expect(name.value).toBe("线性代数");
  });
});

describe("actions, redirect, declined proposals and streaming", () => {
  it("candidate resolve sends mode resolve, then the conversation takes the course path in place (5)", async () => {
    render(
      <CourseBindingNotice sessionId="sess_1" proposal={proposal("candidates", { candidates: [LINEAR, MATRIX] })} />,
    );
    fireEvent.click(screen.getByText("线性代数"));
    await waitFor(() =>
      expect(api.putCourseBinding).toHaveBeenCalledWith(
        "sess_1",
        expect.objectContaining({ course_id: "crs_a", mode: "resolve" }),
      ),
    );
    await waitFor(() => expect(api.getCourseSession).toHaveBeenCalledWith("sess_1"));
    await waitFor(() => expect(chat.setMasteryPathId).toHaveBeenCalledWith("path_42"));
    expect(redirects()).toEqual([]);
  });

  it("shift switch sends mode switch with candidates[0] and the proposal id (6)", async () => {
    const shift = proposal("shift", {
      current: { course_id: "crs_old", canonical_name: "概率论", discipline: "math" },
      candidates: [LINEAR],
    });
    render(<CourseBindingNotice sessionId="sess_1" proposal={shift} />);
    fireEvent.click(screen.getByRole("button", { name: "切换" }));
    await waitFor(() =>
      expect(api.putCourseBinding).toHaveBeenCalledWith("sess_1", {
        course_id: "crs_a",
        mode: "switch",
        proposal_id: shift.proposal_id,
      }),
    );
  });

  it("shift ignore dismisses the proposal (4.1)", async () => {
    const shift = proposal("shift", {
      current: { course_id: "crs_old", canonical_name: "概率论", discipline: "math" },
      candidates: [LINEAR],
    });
    render(<CourseBindingNotice sessionId="sess_1" proposal={shift} />);
    fireEvent.click(screen.getByRole("button", { name: "忽略" }));
    await waitFor(() => expect(api.dismissCourseProposal).toHaveBeenCalledWith("sess_1", shift.proposal_id));
  });

  it("不归入课程 declines and hides the card; a remount in the same conversation does not re-prompt", async () => {
    const candidates = proposal("candidates", { candidates: [LINEAR, MATRIX] });
    const first = render(<CourseBindingNotice sessionId="sess_1" proposal={candidates} />);
    fireEvent.click(screen.getByText("不归入课程"));
    await waitFor(() =>
      expect(api.declineCourse).toHaveBeenCalledWith("sess_1", { proposal_id: candidates.proposal_id }),
    );
    await waitFor(() => expect(screen.queryByText("矩阵论")).not.toBeInTheDocument());
    first.unmount();

    render(<CourseBindingNotice sessionId="sess_1" proposal={candidates} />);
    expect(screen.queryByText("矩阵论")).not.toBeInTheDocument();
    expect(screen.queryByText("不归入课程")).not.toBeInTheDocument();
  });

  it("disabled while streaming: every control is disabled and nothing is sent (4.4)", async () => {
    render(
      <CourseBindingNotice
        sessionId="sess_1"
        disabled
        proposal={proposal("candidates", { candidates: [LINEAR, MATRIX] })}
      />,
    );
    const buttons = screen.getAllByRole("button");
    expect(buttons.length).toBeGreaterThan(0);
    for (const button of buttons) {
      expect(button).toBeDisabled();
    }
    await act(async () => {
      fireEvent.click(screen.getByText("线性代数"));
    });
    expect(api.putCourseBinding).not.toHaveBeenCalled();
  });

  it("a late name suggestion fills an empty field but never overwrites what the learner typed (8, 11-form)", async () => {
    const base = proposal("create", { suggested_name: "" });
    const view = render(<CourseBindingNotice sessionId="sess_1" proposal={base} />);
    const name = view.container.querySelector("input") as HTMLInputElement;
    view.rerender(<CourseBindingNotice sessionId="sess_1" proposal={{ ...base, suggested_name: "AI名称" }} />);
    await waitFor(() => expect(name.value).toBe("AI名称"));

    fireEvent.change(name, { target: { value: "我的课程" } });
    view.rerender(<CourseBindingNotice sessionId="sess_1" proposal={{ ...base, suggested_name: "别的名称" }} />);
    expect(name.value).toBe("我的课程");
  });

  it("the create card reuses the create flow: lookup happens before creation (8)", async () => {
    const base = proposal("create", { suggested_name: "线性代数", suggested_discipline: "math" });
    const { container } = render(<CourseBindingNotice sessionId="sess_1" proposal={base} />);
    const submit = screen.getByRole("button", { name: /新建|创建/ });
    fireEvent.click(submit);
    await waitFor(() => expect(api.lookupCourse).toHaveBeenCalledWith({ name: "线性代数", discipline: "math" }));
    await waitFor(() => expect(api.createCourse).toHaveBeenCalled());
    expect(api.lookupCourse.mock.invocationCallOrder[0]).toBeLessThan(api.createCourse.mock.invocationCallOrder[0]);
    expect(api.createCourse).toHaveBeenCalledWith(
      expect.objectContaining({
        discipline: "math",
        canonical_name: "线性代数",
        session_id: "sess_1",
        proposal_id: base.proposal_id,
      }),
    );
    expect(container).toBeTruthy();
  });
});
