// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/components/settings/SettingsOverview.tsx.
"use client";

import { useTranslation } from "react-i18next";

import { ImmediateSelect } from "@/components/settings/InlineSettingField";
import {
  SettingRow,
  SettingSection,
  SettingsPageHeader,
  selectClass,
  selectOptionClass,
} from "@/components/settings/shared";
import { OutlineButton } from "@/components/settings/OutlineButton";
import ChatResponseTimeoutSection from "@/components/settings/ChatResponseTimeoutSection";
import { RESPONSE_LANGUAGE_OPTIONS, useUiSettings } from "@/features/settings/store";
import { APP_LANGUAGES, isAppLanguage, type AppLanguage } from "@/i18n/init";
import { openShortcutHelp } from "@/lib/shortcut-help";

function LanguageSelect({
  label,
  value,
  onCommit,
}: {
  label: string;
  value: string;
  onCommit: (next: AppLanguage) => Promise<void>;
}) {
  const { t } = useTranslation();
  return (
    <ImmediateSelect
      aria-label={label}
      className={`${selectClass} min-w-[200px]`}
      value={value}
      onCommit={(next) => {
        if (isAppLanguage(next)) return onCommit(next);
      }}
    >
      {APP_LANGUAGES.map(({ code, labelKey }) => (
        <option key={code} value={code} className={selectOptionClass}>
          {t(labelKey)}
        </option>
      ))}
    </ImmediateSelect>
  );
}

export default function GeneralSettingsSection() {
  const { t } = useTranslation();
  const { language, responseLanguage, updateLanguage, updateResponseLanguage } =
    useUiSettings();

  return (
    <div data-settings-page="general">
      <SettingsPageHeader title={t("Settings tab general")} />

      <SettingSection title={t("Language")}>
        <SettingRow
          title={t("Interface language")}
          description={t("Controls navigation, settings, and status text only.")}
          control={
            <LanguageSelect
              label={t("Interface language")}
              value={language}
              onCommit={updateLanguage}
            />
          }
        />
        <SettingRow
          title={t("Model output language")}
          description={t(
            "Sets the default language for chat and capability responses.",
          )}
          control={
            <ImmediateSelect
              aria-label={t("Model output language")}
              value={responseLanguage}
              onCommit={(next) =>
                updateResponseLanguage(next as typeof responseLanguage)
              }
              className={`${selectClass} min-w-[200px] pr-8`}
            >
              {RESPONSE_LANGUAGE_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </ImmediateSelect>
          }
        />
      </SettingSection>

      <ChatResponseTimeoutSection />

      {/* The shortcuts tab became an app-wide help dialog; General keeps the
          entry point as one quiet row. */}
      <div className="border-t border-[color-mix(in_srgb,var(--border)_60%,transparent)]">
        <SettingRow
          title={t("Keyboard shortcuts")}
          control={
            <OutlineButton size="md" onClick={openShortcutHelp}>
              {t("View")}
            </OutlineButton>
          }
        />
      </div>
    </div>
  );
}
