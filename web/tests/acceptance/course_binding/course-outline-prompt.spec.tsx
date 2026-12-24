// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The one-time outline prompt.
 *
 * Seam (the file name is a binding name):
 *   web/components/chat/home/CourseOutlinePrompt.tsx
 *   export function CourseOutlinePrompt(props: { course: { course_id: string; path_status: string;
 *       outline_prompted_at: number | null }; moduleCount: number; hasTeachingTurns: boolean;
 *       onEnterOutline: () => void })
 *   It shows only when all four conditions hold. Once shown it calls
 *   markCourseOutlinePrompted(course_id) exactly once. The action label is 进入大纲模式 and calls onEnterOutline.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ComponentType } from "react";

import { initI18n } from "@/i18n/init";
// Loaded in beforeEach (not statically) so a missing component fails each test, not the whole file.
const PROMPT_MODULE = "../../../components/chat/home/CourseOutlinePrompt";
type Props = Record<string, unknown>;
let CourseOutlinePrompt: ComponentType<Props>;

const api = vi.hoisted(() => ({
  markCourseOutlinePrompted: vi.fn(),
}));

vi.mock("@/lib/course-api", () => api);

initI18n("zh");

const fresh = {
  course_id: "crs_1",
  path_status: "draft",
  outline_prompted_at: null,
};

beforeEach(async () => {
  CourseOutlinePrompt = (await import(/* @vite-ignore */ PROMPT_MODULE)).CourseOutlinePrompt as ComponentType<Props>;
  api.markCourseOutlinePrompted.mockResolvedValue({ course: { ...fresh, outline_prompted_at: 1_760_000_000 } });
});

describe("the outline prompt", () => {
  it("shows when all four conditions hold, marks the course once, and offers the outline mode", async () => {
    const onEnterOutline = vi.fn();
    const view = render(
      <CourseOutlinePrompt course={fresh} moduleCount={0} hasTeachingTurns onEnterOutline={onEnterOutline} />,
    );
    await waitFor(() => expect(api.markCourseOutlinePrompted).toHaveBeenCalledWith("crs_1"));
    expect(api.markCourseOutlinePrompted).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: /进入大纲模式/ }));
    expect(onEnterOutline).toHaveBeenCalledTimes(1);

    view.rerender(
      <CourseOutlinePrompt course={fresh} moduleCount={0} hasTeachingTurns onEnterOutline={onEnterOutline} />,
    );
    expect(api.markCourseOutlinePrompted).toHaveBeenCalledTimes(1);
  });

  it("is hidden and unmarked once the course was already prompted", () => {
    render(
      <CourseOutlinePrompt
        course={{ ...fresh, outline_prompted_at: 1_760_000_000 }}
        moduleCount={0}
        hasTeachingTurns
        onEnterOutline={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: /进入大纲模式/ })).not.toBeInTheDocument();
    expect(api.markCourseOutlinePrompted).not.toHaveBeenCalled();
  });

  it("is hidden when the path already has modules", () => {
    render(<CourseOutlinePrompt course={fresh} moduleCount={2} hasTeachingTurns onEnterOutline={vi.fn()} />);
    expect(screen.queryByRole("button", { name: /进入大纲模式/ })).not.toBeInTheDocument();
    expect(api.markCourseOutlinePrompted).not.toHaveBeenCalled();
  });

  it("is hidden when the path is not a draft", () => {
    render(
      <CourseOutlinePrompt course={{ ...fresh, path_status: "co-designed" }} moduleCount={0} hasTeachingTurns onEnterOutline={vi.fn()} />,
    );
    expect(screen.queryByRole("button", { name: /进入大纲模式/ })).not.toBeInTheDocument();
    expect(api.markCourseOutlinePrompted).not.toHaveBeenCalled();
  });

  it("is hidden until there is teaching content", () => {
    render(<CourseOutlinePrompt course={fresh} moduleCount={0} hasTeachingTurns={false} onEnterOutline={vi.fn()} />);
    expect(screen.queryByRole("button", { name: /进入大纲模式/ })).not.toBeInTheDocument();
    expect(api.markCourseOutlinePrompted).not.toHaveBeenCalled();
  });
});
