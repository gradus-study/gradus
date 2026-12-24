"use client";
// Modified by the Gradus project, 2026.

import dynamic from "next/dynamic";
import { type CSSProperties } from "react";
import {
  CONTENT_FONT_SCALES,
  CONTENT_LINE_SPACING,
  type ContentFontScale,
  type ContentLineSpacing,
} from "@/lib/learning-display";
import { useTranslation } from "react-i18next";

import type { CodeBlockThemeId } from "@/components/common/code-block-themes";
import { CODE_BLOCK_THEME_OPTIONS } from "@/components/common/code-block-themes";
import {
  FieldSaveStatus,
  ImmediateSelect,
  useFieldSaveFeedback,
} from "@/components/settings/InlineSettingField";
import { Toggle } from "@/components/settings/Toggle";
import { useUiSettings } from "@/features/settings/store";
import ThemeChoicePicker from "@/components/settings/ThemeChoicePicker";
import {
  SettingRow,
  SettingSection,
  SettingsPageHeader,
  selectClass,
  selectOptionClass,
} from "@/components/settings/shared";

const CODE_BLOCK_PREVIEW_SNIPPET = `def fibonacci(n):
    """Generate the first n Fibonacci numbers."""
    a, b = 0, 1
    result = []
    for _ in range(n):
        result.append(a)
        a, b = b, a + b
    return result


# Build a deliberately long summary so the wrapping preference is easy to see
summary = f"First twenty Fibonacci values rendered with the selected syntax theme, line-number setting, and wrapping preference: {', '.join(str(value) for value in fibonacci(20))}"
print(summary)
`;

const RichCodeBlockPreview = dynamic(
  () => import("@/components/common/RichCodeBlock"),
  { ssr: false },
);

export default function AppearanceSettingsPage() {
  const { t } = useTranslation();
  const {
    contentFontScale,
    contentLineSpacing,
    updateContentFontScale,
    updateContentLineSpacing,
    resetLearningText,
    codeBlockTheme,
    codeBlockShowLineNumbers,
    codeBlockWrapLongLines,
    updateCodeBlockTheme,
    updateCodeBlockShowLineNumbers,
    updateCodeBlockWrapLongLines,
  } = useUiSettings();

  const resetTextFeedback = useFieldSaveFeedback();
  const lineNumbersFeedback = useFieldSaveFeedback();
  const wrapLinesFeedback = useFieldSaveFeedback();

  // All code-block values come straight from the settings context (backed by
  // AppShellContext, the single source of truth), so the toggles reflect the
  // current preference without any local mirror state.
  const handleShowLineNumbersChange = (next: boolean) => {
    void lineNumbersFeedback.runSave(() => updateCodeBlockShowLineNumbers(next));
  };

  const handleWrapLongLinesChange = (next: boolean) => {
    void wrapLinesFeedback.runSave(() => updateCodeBlockWrapLongLines(next));
  };

  return (
    <div data-tour="tour-appearance">
      <SettingsPageHeader
        title={t("Appearance")}
      />

      <SettingSection
        title={t("Theme")}
      >
        {/* One list for every palette, browser-local, with the
            OS-following upstream skin migrated to a real tile on load. */}
        <ThemeChoicePicker />
      </SettingSection>

      <SettingSection
        title={t("Learning text")}
        description={t(
          "Adjust messages, lessons, and practice text.",
        )}
      >
        <SettingRow
          title={t("Text size")}
          description={t(
            "Scale learning content while keeping navigation and controls the same size.",
          )}
          control={
            <ImmediateSelect
              aria-label={t("Learning text size")}
              value={String(contentFontScale)}
              onCommit={(next) =>
                updateContentFontScale(Number(next) as ContentFontScale)
              }
              className={selectClass}
            >
              {CONTENT_FONT_SCALES.map((scale) => (
                <option key={scale} value={scale} className={selectOptionClass}>
                  {scale}%
                </option>
              ))}
            </ImmediateSelect>
          }
        />
        <SettingRow
          title={t("Line spacing")}
          description={t("Choose the space between lines of learning text.")}
          control={
            <ImmediateSelect
              aria-label={t("Learning line spacing")}
              value={contentLineSpacing}
              onCommit={(next) =>
                updateContentLineSpacing(next as ContentLineSpacing)
              }
              className={selectClass}
            >
              <option value="compact" className={selectOptionClass}>
                {t("Compact")}
              </option>
              <option value="normal" className={selectOptionClass}>
                {t("Normal")}
              </option>
              <option value="relaxed" className={selectOptionClass}>
                {t("Relaxed")}
              </option>
            </ImmediateSelect>
          }
        />
        <div className="border-t border-[var(--border)]/50 py-4">
          <div className="mb-3 text-[13.5px] font-medium">
            {t("Learning text preview")}
          </div>
          <div
            data-testid="learning-text-preview"
            className="learning-text space-y-3 rounded-lg bg-[var(--muted)]/40 p-4 font-sans [overflow-wrap:anywhere]"
            style={
              {
                "--learning-text-base": "16px",
                "--learning-font-scale": contentFontScale / 100,
                "--learning-line-height":
                  CONTENT_LINE_SPACING[contentLineSpacing],
              } as CSSProperties
            }
          >
            <p lang="en">
              Learning starts with a question. Explore an idea, connect it to
              what you know, and explain it in your own words.
            </p>
            <p lang="zh">
              学习从一个问题开始。探索新的想法，将它与已有的知识联系起来，再用自己的语言解释。
            </p>
          </div>
          <div className="mt-4 flex flex-wrap items-center gap-3">
            <button
              type="button"
              onClick={() => void resetTextFeedback.runSave(resetLearningText)}
              className="rounded-md border border-[var(--border)] px-3 py-2 text-[13px] font-medium transition-colors hover:bg-[var(--muted)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
            >
              {t("Reset learning text")}
            </button>
            <FieldSaveStatus feedback={resetTextFeedback.feedback} />
          </div>
        </div>
      </SettingSection>

      <SettingSection
        title={t("Code blocks")}
        description={t("Choose how code snippets look across the app.")}
      >
        <div className="border-t border-[var(--border)]/50 py-3.5 first:border-t-0">
          <div className="text-[13.5px] font-medium text-[var(--foreground)]">
            {t("Preview")}
          </div>
          <p className="mb-3 mt-1 text-[12px] leading-relaxed text-[var(--muted-foreground)]">
            {t("Updates live as you change the settings below.")}
          </p>
          <RichCodeBlockPreview
            raw={CODE_BLOCK_PREVIEW_SNIPPET}
            lang="python"
          />
        </div>

        <SettingRow
          title={t("Syntax theme")}
          description={t(
            "Select the Prism theme used for highlighted code blocks.",
          )}
          control={
            <ImmediateSelect
              value={codeBlockTheme}
              onCommit={(next) =>
                updateCodeBlockTheme(next as CodeBlockThemeId)
              }
              className={`${selectClass} min-w-[220px] pr-8`}
            >
              {CODE_BLOCK_THEME_OPTIONS.map((option) => (
                <option
                  key={option.id}
                  value={option.id}
                  className={selectOptionClass}
                >
                  {option.label}
                </option>
              ))}
            </ImmediateSelect>
          }
        />

        <SettingRow
          title={t("Show line numbers")}
          description={t(
            "Display a gutter with line numbers beside each code block.",
          )}
          control={
            <div className="flex flex-col items-end gap-1.5">
              <Toggle
                checked={codeBlockShowLineNumbers}
                onChange={handleShowLineNumbersChange}
              />
              <FieldSaveStatus feedback={lineNumbersFeedback.feedback} />
            </div>
          }
        />

        <SettingRow
          title={t("Wrap long lines")}
          description={t(
            "Wrap long code lines instead of forcing horizontal scrolling.",
          )}
          control={
            <div className="flex flex-col items-end gap-1.5">
              <Toggle
                checked={codeBlockWrapLongLines}
                onChange={handleWrapLongLinesChange}
              />
              <FieldSaveStatus feedback={wrapLinesFeedback.feedback} />
            </div>
          }
        />
      </SettingSection>
    </div>
  );
}
