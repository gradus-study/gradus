// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The edit-then-continue loop saves section changes and preserves unsaved learner edits.
 *
 * A save sends the learner's own summary with the conversation.
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CourseDraftCard } from "@/components/space/learning/CourseDraftCard";
import { CourseApiError } from "@/lib/course-api";
import { initI18n } from "@/i18n/init";
import {
  mocks, draft, version, section, card, cardBody, dialog, openPanel, resetCourseDraftMenuApi,
} from "./helpers/course-draft-menu";

vi.mock("@/lib/course-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/course-api")>();
  const helper = await import("./helpers/course-draft-menu-mocks");
  return helper.withCourseDraftMenuApi(actual);
});

initI18n("zh");

beforeEach(() => resetCourseDraftMenuApi());

describe("reordering sections", () => {
  it("has no per-row arrow buttons; the drag handle reorders with the keyboard", async () => {
    const panel = await openPanel();
    expect(within(panel).queryByRole("button", { name: /上移/ })).toBeNull();
    expect(within(panel).queryByRole("button", { name: /下移/ })).toBeNull();

    const names = () =>
      within(panel)
        .getAllByRole("textbox", { name: /^第/ })
        .map((input) => (input as HTMLInputElement).value);
    expect(names()).toEqual(["绪论", "傅里叶变换"]);

    const handle = within(panel).getByRole("button", { name: "调整「绪论」的顺序" });
    expect(handle).toHaveAttribute("aria-keyshortcuts", "ArrowUp ArrowDown");
    handle.focus();
    fireEvent.keyDown(handle, { key: "ArrowDown" });
    expect(names()).toEqual(["傅里叶变换", "绪论"]);
    // Focus stays with the moved row's handle, so repeated presses keep moving it.
    await waitFor(() =>
      expect(document.activeElement).toBe(
        within(panel).getByRole("button", { name: "调整「绪论」的顺序" }),
      ),
    );
    fireEvent.keyDown(document.activeElement!, { key: "ArrowUp" });
    expect(names()).toEqual(["绪论", "傅里叶变换"]);
  });
});

describe("saving an edited draft", () => {
  it("sends the learner's summary with the conversation and marks the card edited", async () => {
    const events: CustomEvent[] = [];
    const listener = (event: Event) => events.push(event as CustomEvent);
    window.addEventListener("dt:course-draft-changed", listener);
    const outline = [
      section("s1", "绪论"),
      section("s2", "傅里叶变换"),
      section("s3", "采样定理"),
      section("s4", "z 变换"),
      section("s5", "综合复习"),
    ];
    const panel = await openPanel({ outline });

    fireEvent.change(within(panel).getByDisplayValue("采样定理"), {
      target: { value: "采样定理与重建" },
    });
    fireEvent.click(within(panel).getByRole("button", { name: "删除「综合复习」" }));
    fireEvent.click(within(panel).getByRole("button", { name: "保存修改" }));

    await waitFor(() => expect(mocks.saveOutline).toHaveBeenCalled());
    const [, modules, revision, options] = mocks.saveOutline.mock.calls[0];
    expect(modules).toHaveLength(4);
    expect(modules[2].name).toBe("采样定理与重建");
    expect(revision).toBe(4);
    expect(options).toEqual({
      editSummary: "你修改了草案：第 3 节标题，删除第 5 节",
      sessionId: "sess_1",
    });
    expect(events.map((event) => event.detail)).toContainEqual(
      expect.objectContaining({ pathId: "path_1", kind: "saved" }),
    );
    window.removeEventListener("dt:course-draft-changed", listener);
  });

  it("shows the learner's version on the card as v1 · edited", async () => {
    const outline = [section("s1", "绪论")];
    mocks.fetchDraft.mockResolvedValue(
      draft({ outline, versions: [version(1, "user", outline)], user_modified: true }),
    );
    render(<CourseDraftCard pathId="path_1" revision={1} sessionId="sess_1" />);
    expect(await screen.findByText("课程草案 · v1 · 已修改")).toBeInTheDocument();
  });

  it("records a materials-only save as a version with the matching summary", async () => {
    const panel = await openPanel();
    fireEvent.click(within(panel).getByRole("button", { name: "删除「Signals and Systems」" }));
    fireEvent.click(within(panel).getByRole("button", { name: "保存修改" }));

    await waitFor(() => expect(mocks.saveOutline).toHaveBeenCalled());
    expect(mocks.toggleCandidate).toHaveBeenCalledWith("path_1", "cand_1", false);
    expect(mocks.saveOutline).toHaveBeenCalledWith(
      "path_1",
      expect.any(Array),
      4,
      { editSummary: "你修改了草案：资料与知识库", sessionId: "sess_1" },
    );
  });

  it("keeps unsaved edits when a new version arrives and offers an explicit reload", async () => {
    mocks.fetchDraft.mockResolvedValue(draft());
    const view = render(<CourseDraftCard pathId="path_1" revision={1} sessionId="sess_1" />);
    await waitFor(() => expect(card()).toBeInTheDocument());
    fireEvent.click(cardBody());
    const panel = dialog();
    fireEvent.change(within(panel).getByDisplayValue("绪论"), {
      target: { value: "我的绪论" },
    });

    const revised = [section("s1", "AI 新绪论"), section("s2", "傅里叶变换")];
    mocks.fetchDraft.mockResolvedValue(
      draft({
        outline: revised,
        versions: [version(1, "ai", [section("s1", "绪论"), section("s2", "傅里叶变换")]), version(2, "ai", revised)],
      }),
    );
    view.rerender(<CourseDraftCard pathId="path_1" revision={2} sessionId="sess_1" />);

    await waitFor(() => expect(within(panel).getByText("有新版本")).toBeInTheDocument());
    // The learner's edit is still there — no silent reset.
    expect(within(panel).getByDisplayValue("我的绪论")).toBeInTheDocument();
    fireEvent.click(within(panel).getByRole("button", { name: "载入最新" }));
    expect(within(panel).getByDisplayValue("AI 新绪论")).toBeInTheDocument();
    expect(within(panel).queryByText("有新版本")).toBeNull();
  });

  it("reloads the latest draft after a 409", async () => {
    const panel = await openPanel();
    fireEvent.change(within(panel).getByDisplayValue("绪论"), {
      target: { value: "我的绪论" },
    });
    const before = mocks.fetchDraft.mock.calls.length;
    mocks.saveOutline.mockRejectedValue(new CourseApiError("revision_conflict", 409, "conflict"));
    fireEvent.click(within(panel).getByRole("button", { name: "保存修改" }));

    await waitFor(() => expect(mocks.fetchDraft.mock.calls.length).toBeGreaterThan(before));
    expect(within(panel).getByRole("alert")).toBeInTheDocument();
  });

  it("disables saving while the tutor is streaming", async () => {
    mocks.fetchDraft.mockResolvedValue(draft());
    render(<CourseDraftCard pathId="path_1" revision={1} sessionId="sess_1" streaming />);
    await waitFor(() => expect(card()).toBeInTheDocument());
    fireEvent.click(cardBody());
    const panel = dialog();
    fireEvent.change(within(panel).getByDisplayValue("绪论"), {
      target: { value: "我的绪论" },
    });
    expect(within(panel).getByRole("button", { name: "保存修改" })).toBeDisabled();
    await act(async () => {});
  });
});
