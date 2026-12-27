// MIT-licensed project file (not derived from DeepTutor sources).
// Shared source form actions used by registration and metadata scenarios.
import { fireEvent, render, screen, within } from "@testing-library/react";
import { vi } from "vitest";

import { SourceFormDialog } from "@/features/question-sources/components/SourceFormDialog";

export function renderSourceDialog(onSubmit = vi.fn()) {
  render(
    <SourceFormDialog
      open
      source={null}
      busy={false}
      error=""
      onSubmit={onSubmit}
      onCancel={vi.fn()}
    />,
  );
  return onSubmit;
}

export const typeSourceName = (name: string) =>
  fireEvent.change(screen.getByPlaceholderText("e.g. Linear Algebra, 4th ed. exercises"), {
    target: { value: name },
  });
export const openBookPicker = (index = 0) =>
  fireEvent.click(screen.getAllByText("Choose a book")[index]);
export const pickSourceBook = async (title: string) =>
  fireEvent.click(
    await within(await screen.findByTestId("book-picker-results")).findByText(title),
  );
export const chooseAnswerMode = (label: RegExp) =>
  fireEvent.click(screen.getByLabelText(label));
