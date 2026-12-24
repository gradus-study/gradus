// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The shared dialog contract in the TM shell: initial focus, a Tab loop,
 * Escape, and focus back on the button that opened it. The shared Dialog and
 * the new-course dialog both go through `useModalDialog`.
 */
import { useRef, useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ACADEMIC_METADATA } from "./fixtures/academic-metadata";

import { initI18n } from "@/i18n/init";
import { Dialog } from "@/shared/ui";

const metadata = vi.hoisted(() => ({ fetch: vi.fn() }));
vi.mock("@/lib/api", () => ({
  apiFetch: () =>
    metadata.fetch().then((data: typeof ACADEMIC_METADATA) => ({
      ok: true,
      json: async () => data,
    })),
  apiUrl: (path: string) => path,
}));

let TmNewCourseDialog: typeof import("@/features/ui-layout/tm/learning/TmNewCourseDialog").TmNewCourseDialog;

beforeEach(async () => {
  // Reload the real store so cached metadata cannot bypass the delayed response.
  vi.resetModules();
  metadata.fetch.mockReset().mockResolvedValue(ACADEMIC_METADATA);
  ({ TmNewCourseDialog } =
    await import("@/features/ui-layout/tm/learning/TmNewCourseDialog"));
});

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/components/space/learning/useCourseCreation", () => ({
  COURSE_NAME_LIMIT: 80,
  useCourseCreation: () => ({
    name: "",
    setName: vi.fn(),
    discipline: "",
    setDiscipline: vi.fn(),
    disciplineSub: "",
    setDisciplineSub: vi.fn(),
    goal: "",
    setGoal: vi.fn(),
    busy: false,
    error: null,
    existingCourse: null,
    ready: false,
    submit: vi.fn(),
  }),
  useCoursePlanningHandoff: () => vi.fn(),
}));

initI18n("en");

function SharedDialogHarness() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        open shared
      </button>
      <Dialog open={open} title="Shared dialog" onClose={() => setOpen(false)}>
        <button type="button">inside</button>
      </Dialog>
    </>
  );
}

it("the shared dialog traps Tab, closes on Escape and returns focus", async () => {
  render(<SharedDialogHarness />);
  const trigger = screen.getByRole("button", { name: "open shared" });
  await act(async () => trigger.focus());
  fireEvent.click(trigger);

  const close = await screen.findByRole("button", { name: "Close" });
  const inside = screen.getByRole("button", { name: "inside" });
  await waitFor(() => expect(close).toHaveFocus());

  await act(async () => inside.focus());
  fireEvent.keyDown(inside, { key: "Tab" });
  expect(close).toHaveFocus();
  fireEvent.keyDown(close, { key: "Tab", shiftKey: true });
  expect(inside).toHaveFocus();

  await act(async () => {
    fireEvent.keyDown(inside, { key: "Escape" });
  });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(trigger).toHaveFocus();
});

function NewCourseHarness() {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  return (
    <>
      <button ref={triggerRef} type="button" onClick={() => setOpen(true)}>
        new course
      </button>
      {open && (
        <TmNewCourseDialog
          onClose={() => setOpen(false)}
          returnFocusRef={triggerRef}
        />
      )}
    </>
  );
}

it("the new-course dialog focuses the first discipline and gives focus back", async () => {
  render(<NewCourseHarness />);
  const trigger = screen.getByRole("button", { name: "new course" });
  await act(async () => trigger.focus());
  fireEvent.click(trigger);

  await screen.findByRole("dialog", { name: "New course" });
  const firstDiscipline = await screen.findByRole("radio", { name: "Mathematics" });
  await waitFor(() => expect(firstDiscipline).toHaveFocus());
  expect(firstDiscipline).toBeInTheDocument();

  const close = screen.getByRole("button", { name: "Close" });
  const cancel = screen.getByRole("button", { name: "Cancel" });
  await act(async () => cancel.focus());
  fireEvent.keyDown(cancel, { key: "Tab" });
  expect(close).toHaveFocus();

  await act(async () => {
    fireEvent.keyDown(document, { key: "Escape" });
  });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(trigger).toHaveFocus();
});

it("metadata arriving after keyboard navigation preserves the learner's focus", async () => {
  let resolve!: (value: typeof ACADEMIC_METADATA) => void;
  metadata.fetch.mockReturnValue(new Promise((done) => { resolve = done; }));
  render(<NewCourseHarness />);
  fireEvent.click(screen.getByRole("button", { name: "new course" }));
  expect(metadata.fetch).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("radio", { name: "Mathematics" })).not.toBeInTheDocument();
  const goal = screen.getByRole("textbox", { name: "Learning goal" });
  fireEvent.keyDown(screen.getByRole("button", { name: "Close" }), { key: "Tab" });
  await act(async () => goal.focus());
  await act(async () => resolve(ACADEMIC_METADATA));
  expect(screen.getByRole("radio", { name: "Mathematics" })).toBeInTheDocument();
  expect(goal).toHaveFocus();
});
