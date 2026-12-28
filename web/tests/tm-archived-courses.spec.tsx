// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Archived course management and the archived course marker on a conversation.
 */
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";
import { api, cleanupMyLearningTest, fetchCalls, setupMyLearningTest } from "@/tests/helpers/tm-my-learning-support";

vi.mock("next/navigation", () => ({
  usePathname: () => "/learning",
  useRouter: () => ({ push: api.push, replace: api.replace }),
  useParams: () => ({ courseId: api.courseParam }),
}));

const { ArchivedCourses, loadArchivedCourses } = await import("@/features/settings/sections/ArchivedCourses");
const { CourseChip } = await import("@/features/ui-layout/tm/course/CourseChip");

beforeEach(() => setupMyLearningTest());
afterEach(() => cleanupMyLearningTest());

describe("archived courses", () => {
  it("lists each archived course with its conversations; one opens, the course restores", async () => {
    const open = vi.fn();
    const changed = vi.fn();
    render(<ArchivedCourses data={await loadArchivedCourses()} sessions={api.sessions} onOpen={open} onChanged={changed} />);
    const group = (await screen.findByText("Linear algebra")).closest("div.rounded-xl") as HTMLElement;
    expect(within(group).getByText("Mathematics · Conversations: 2")).toBeTruthy();
    fireEvent.click(within(group).getByRole("button", { name: /Eigenvalues/ }));
    expect(open).toHaveBeenCalledWith("s4");
    await act(async () => fireEvent.click(within(group).getByRole("button", { name: "Restore course" })));
    expect(
      fetchCalls.some((call) => call.method === "POST" && call.pathname === "/api/courses/linalg/restore"),
    ).toBe(true);
    expect(changed).toHaveBeenCalled();
  });

  it("shows nothing when no course is archived", async () => {
    api.archived = [];
    const { container } = render(
      <ArchivedCourses data={await loadArchivedCourses()} sessions={api.sessions} onOpen={vi.fn()} onChanged={vi.fn()} />,
    );
    expect(container.textContent).toBe("");
  });
});

it("a conversation whose course was archived still names it, marked archived", async () => {
  const linalg = api.archived[0];
  api.view = {
    binding: {
      binding_id: "b1", session_id: "s4", course_id: "linalg", state: "bound", source: "user", confirmed: true,
      origin_turn_id: "", created_at: 0, resolved_at: 0, ended_at: null,
    },
    course: linalg,
    proposals: [],
  };
  render(<CourseChip sessionId="s4" />);
  const chip = await screen.findByRole("button", { name: "Course: Linear algebra (archived)" });
  expect(within(chip).getByText("Archived")).toBeTruthy();
});
