// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import AppearanceSettingsSection from "@/features/settings/sections/AppearanceSettingsSection";
import GeneralSettingsSection from "@/features/settings/sections/GeneralSettingsSection";
import { RESPONSE_LANGUAGE_OPTIONS } from "@/features/settings/store";
import { jsonResponse, stubFetch, type RecordedFetch } from "@/tests/helpers/boundary";
import { renderWithSettings } from "@/tests/helpers/settings-shell";

initI18n("en");

const previewProps = vi.hoisted(() => ({ raw: "" }));

vi.mock("next/dynamic", () => ({
  default: () => (props: { raw?: string }) => {
    previewProps.raw = props.raw ?? "";
    return <div data-testid="code-preview" />;
  },
}));

vi.mock("next/navigation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/navigation")>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

let calls: RecordedFetch[];
/** What the page saved to the account's UI settings, one patch per request. */
const savedPatches = () =>
  calls
    .filter((call) => call.pathname === "/api/settings/ui" && call.method === "PUT")
    .map((call) => call.json());

beforeEach(() => {
  previewProps.raw = "";
  localStorage.clear();
  ({ calls } = stubFetch((request) => {
    if (request.pathname === "/api/settings" && request.method === "GET") {
      return jsonResponse({ ui: { theme: "light", language: "en", response_language: "en" } });
    }
    if (request.pathname === "/api/settings/ui" && request.method === "PUT") {
      return jsonResponse(request.json());
    }
    return jsonResponse({ ui: { chat_response_timeout: 120 } });
  }));
});

describe("Appearance and General settings sections", () => {
  it("keeps language controls on General with all response-language options, not on Appearance", async () => {
    const { unmount } = await renderWithSettings(<AppearanceSettingsSection />, calls);
    expect(screen.queryByRole("heading", { name: "Language" })).toBeNull();
    expect(screen.queryByLabelText("Model output language")).toBeNull();
    unmount();

    await renderWithSettings(<GeneralSettingsSection />, calls);
    expect(screen.getByRole("heading", { name: "Language" })).toBeTruthy();
    expect(screen.queryByRole("group", { name: "Theme" })).toBeNull();

    const responseSelect = screen.getByLabelText(
      "Model output language",
    ) as HTMLSelectElement;
    const optionValues = Array.from(responseSelect.options).map(
      (option) => option.value,
    );
    expect(optionValues).toEqual(RESPONSE_LANGUAGE_OPTIONS.map((o) => o.value));

    await act(async () => {
      fireEvent.change(responseSelect, {
        target: { value: RESPONSE_LANGUAGE_OPTIONS[1].value },
      });
    });
    await waitFor(() =>
      expect(savedPatches()).toEqual([
        { response_language: RESPONSE_LANGUAGE_OPTIONS[1].value },
      ]),
    );
  });

  it("renders Code blocks after Theme, reflects context switches, and previews a 120+ char line", async () => {
    await renderWithSettings(<AppearanceSettingsSection />, calls, {
      codeBlockShowLineNumbers: true,
      codeBlockWrapLongLines: false,
    });

    const themeHeading = screen.getByRole("heading", { name: "Theme" });
    const codeBlocksHeading = screen.getByRole("heading", {
      name: "Code blocks",
    });
    expect(
      Boolean(
        themeHeading.compareDocumentPosition(codeBlocksHeading) &
          Node.DOCUMENT_POSITION_FOLLOWING,
      ),
    ).toBe(true);

    const switches = screen.getAllByRole("switch");
    expect(switches).toHaveLength(2);
    expect(switches[0]).toHaveAttribute("aria-checked", "true");
    expect(switches[1]).toHaveAttribute("aria-checked", "false");

    await act(async () => {
      fireEvent.click(switches[0]);
      fireEvent.click(switches[1]);
    });
    await waitFor(() =>
      expect(savedPatches()).toEqual(
        expect.arrayContaining([
          { code_block_show_line_numbers: false },
          { code_block_wrap_long_lines: true },
        ]),
      ),
    );

    expect(
      previewProps.raw.split("\n").some((line) => line.length >= 120),
    ).toBe(true);
  });
});
