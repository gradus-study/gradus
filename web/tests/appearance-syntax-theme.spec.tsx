// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import AppearanceSettingsSection from "@/features/settings/sections/AppearanceSettingsSection";

initI18n("en");

vi.mock("next/dynamic", () => ({
  default: () => () => <div data-testid="code-preview" />,
}));

const ui = vi.hoisted(() => ({
  updateCodeBlockTheme: vi.fn(),
}));

vi.mock("@/features/settings/store", () => ({
  useUiSettings: () => ({
    contentFontScale: 100,
    contentLineSpacing: "normal",
    updateContentFontScale: vi.fn(),
    updateContentLineSpacing: vi.fn(),
    resetLearningText: vi.fn(),
    codeBlockTheme: "oneDark",
    codeBlockShowLineNumbers: false,
    codeBlockWrapLongLines: false,
    updateCodeBlockTheme: (...args: unknown[]) => ui.updateCodeBlockTheme(...args),
    updateCodeBlockShowLineNumbers: vi.fn(),
    updateCodeBlockWrapLongLines: vi.fn(),
  }),
}));

beforeEach(() => {
  ui.updateCodeBlockTheme.mockReset();
});

function syntaxSelect() {
  return screen
    .getAllByRole("combobox")
    .find((select) =>
      Array.from(select.querySelectorAll("option")).some(
        (option) => option.textContent === "Tokyo Night Storm",
      ),
    ) as HTMLSelectElement;
}

describe("the Appearance tab", () => {
  it("offers Tokyo Night Storm as a selectable syntax theme", async () => {
    render(<AppearanceSettingsSection />);
    const select = syntaxSelect();
    expect(select).toBeTruthy();
    const option = Array.from(select.querySelectorAll("option")).find(
      (node) => node.textContent === "Tokyo Night Storm",
    );
    expect(option).toHaveAttribute("value", "tokyo-night-storm");

    await act(async () => {
      fireEvent.change(select, { target: { value: "tokyo-night-storm" } });
    });
    expect(ui.updateCodeBlockTheme).toHaveBeenCalledWith("tokyo-night-storm");
  });

  it("shows the unified theme picker under a caption-free Theme heading", () => {
    render(<AppearanceSettingsSection />);
    expect(screen.getByText("Theme")).toBeTruthy();
    expect(screen.queryByText(/Pick the colour palette/)).toBeNull();
    // The Demo picker renders one group of palette tiles.
    expect(screen.getByRole("group", { name: "Theme" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Clarity dark" })).toBeTruthy();
  });
});
