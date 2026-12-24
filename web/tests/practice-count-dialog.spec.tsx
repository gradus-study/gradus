// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Arrow keys in the count picker: from a non-preset count
 * the arrows land on the next preset in that direction, clamped at the ends.
 */
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { PracticeCountDialog } from "@/components/learning/practice/PracticeCountDialog";
import { initI18n } from "@/i18n/init";

initI18n("en");

it("moves to the next preset above or below a non-preset count", async () => {
  render(
    <PracticeCountDialog
      open
      title="Practice"
      initialCount={7}
      onClose={vi.fn()}
      onStart={vi.fn()}
    />,
  );
  const group = await screen.findByRole("radiogroup", { name: "Presets" });
  const input = screen.getByLabelText("Number of questions");
  expect(input).toHaveValue(7);

  // 7 is not a preset: Right goes to the next preset above, Left below.
  fireEvent.keyDown(group, { key: "ArrowRight" });
  expect(screen.getByRole("radio", { name: "10" })).toHaveAttribute("aria-checked", "true");
  expect(input).toHaveValue(10);
  fireEvent.keyDown(group, { key: "ArrowLeft" });
  expect(screen.getByRole("radio", { name: "5" })).toHaveAttribute("aria-checked", "true");

  // From a preset the arrows step one preset at a time, clamped at the ends.
  fireEvent.keyDown(group, { key: "ArrowLeft" });
  expect(screen.getByRole("radio", { name: "5" })).toHaveAttribute("aria-checked", "true");
  fireEvent.keyDown(group, { key: "ArrowRight" });
  fireEvent.keyDown(group, { key: "ArrowRight" });
  fireEvent.keyDown(group, { key: "ArrowRight" });
  fireEvent.keyDown(group, { key: "ArrowRight" });
  expect(screen.getByRole("radio", { name: "20" })).toHaveAttribute("aria-checked", "true");
  expect(input).toHaveValue(20);
});
