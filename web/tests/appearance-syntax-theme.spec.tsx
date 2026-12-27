// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import AppearanceSettingsSection from "@/features/settings/sections/AppearanceSettingsSection";
import { jsonResponse, stubFetch, type RecordedFetch } from "@/tests/helpers/boundary";
import { renderWithSettings } from "@/tests/helpers/settings-shell";

initI18n("en");

vi.mock("next/dynamic", () => ({
  default: () => () => <div data-testid="code-preview" />,
}));

vi.mock("next/navigation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/navigation")>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

let calls: RecordedFetch[];

beforeEach(() => {
  localStorage.clear();
  ({ calls } = stubFetch((request) => {
    if (request.pathname === "/api/settings" && request.method === "GET") {
      return jsonResponse({ ui: { theme: "light", language: "en", code_block_theme: "oneDark" } });
    }
    if (request.pathname === "/api/settings/ui" && request.method === "PUT") {
      return jsonResponse(request.json());
    }
    return undefined;
  }));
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
    await renderWithSettings(<AppearanceSettingsSection />, calls);
    const select = syntaxSelect();
    expect(select).toBeTruthy();
    const option = Array.from(select.querySelectorAll("option")).find(
      (node) => node.textContent === "Tokyo Night Storm",
    );
    expect(option).toHaveAttribute("value", "tokyo-night-storm");

    await act(async () => {
      fireEvent.change(select, { target: { value: "tokyo-night-storm" } });
    });
    await waitFor(() =>
      expect(
        calls
          .filter((call) => call.pathname === "/api/settings/ui" && call.method === "PUT")
          .map((call) => call.json()),
      ).toEqual([{ code_block_theme: "tokyo-night-storm" }]),
    );
  });

  it("shows the unified theme picker under a caption-free Theme heading", async () => {
    await renderWithSettings(<AppearanceSettingsSection />, calls);
    expect(screen.getByText("Theme")).toBeTruthy();
    expect(screen.queryByText(/Pick the colour palette/)).toBeNull();
    // The Demo picker renders one group of palette tiles.
    expect(screen.getByRole("group", { name: "Theme" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Clarity dark" })).toBeTruthy();
  });
});
