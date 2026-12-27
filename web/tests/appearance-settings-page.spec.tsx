// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import AppearanceSettingsSection from "@/features/settings/sections/AppearanceSettingsSection";
import GeneralSettingsSection from "@/features/settings/sections/GeneralSettingsSection";
import { RESPONSE_LANGUAGE_OPTIONS } from "@/features/settings/store";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

initI18n("en");

const previewProps = vi.hoisted(() => ({ raw: "" }));

vi.mock("next/dynamic", () => ({
  default: () => (props: { raw?: string }) => {
    previewProps.raw = props.raw ?? "";
    return <div data-testid="code-preview" />;
  },
}));

const uiState = vi.hoisted(() => ({
  language: "en" as const,
  responseLanguage: "en" as const,
  codeBlockTheme: "oneDark" as const,
  codeBlockShowLineNumbers: false,
  codeBlockWrapLongLines: false,
  updateLanguage: vi.fn(async () => {}),
  updateResponseLanguage: vi.fn(async () => {}),
  updateCodeBlockTheme: vi.fn(async () => {}),
  updateCodeBlockShowLineNumbers: vi.fn(async () => {}),
  updateCodeBlockWrapLongLines: vi.fn(async () => {}),
}));

vi.mock("@/features/settings/store", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("@/features/settings/store")>();
  return {
    ...actual,
    useUiSettings: () => ({
      language: uiState.language,
      responseLanguage: uiState.responseLanguage,
      contentFontScale: 100,
      contentLineSpacing: "normal" as const,
      updateLanguage: uiState.updateLanguage,
      updateResponseLanguage: uiState.updateResponseLanguage,
      updateContentFontScale: vi.fn(async () => {}),
      updateContentLineSpacing: vi.fn(async () => {}),
      resetLearningText: vi.fn(async () => {}),
      codeBlockTheme: uiState.codeBlockTheme,
      codeBlockShowLineNumbers: uiState.codeBlockShowLineNumbers,
      codeBlockWrapLongLines: uiState.codeBlockWrapLongLines,
      updateCodeBlockTheme: uiState.updateCodeBlockTheme,
      updateCodeBlockShowLineNumbers: uiState.updateCodeBlockShowLineNumbers,
      updateCodeBlockWrapLongLines: uiState.updateCodeBlockWrapLongLines,
    }),
  };
});

beforeEach(() => {
  vi.clearAllMocks();
  previewProps.raw = "";
  uiState.codeBlockShowLineNumbers = false;
  uiState.codeBlockWrapLongLines = false;
  stubFetch(() => jsonResponse({ ui: { chat_response_timeout: 120 } }));
});

describe("Appearance and General settings sections", () => {
  it("keeps language controls on General with all response-language options, not on Appearance", async () => {
    const { unmount } = render(<AppearanceSettingsSection />);
    expect(screen.queryByRole("heading", { name: "Language" })).toBeNull();
    expect(screen.queryByLabelText("Model output language")).toBeNull();
    unmount();

    await act(async () => {
      render(<GeneralSettingsSection />);
    });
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
    expect(uiState.updateResponseLanguage).toHaveBeenCalledWith(
      RESPONSE_LANGUAGE_OPTIONS[1].value,
    );
  });

  it("renders Code blocks after Theme, reflects context switches, and previews a 120+ char line", async () => {
    uiState.codeBlockShowLineNumbers = true;
    uiState.codeBlockWrapLongLines = false;

    render(<AppearanceSettingsSection />);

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
    expect(uiState.updateCodeBlockShowLineNumbers).toHaveBeenCalledWith(false);
    expect(uiState.updateCodeBlockWrapLongLines).toHaveBeenCalledWith(true);

    expect(
      previewProps.raw.split("\n").some((line) => line.length >= 120),
    ).toBe(true);
  });
});
