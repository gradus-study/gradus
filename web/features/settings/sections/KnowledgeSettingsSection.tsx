// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import {
  SettingRow,
  SettingSection,
  SettingsPageHeader,
} from "@/components/settings/shared";
import { useSettingsAccess } from "@/features/settings/navigation/SettingsAccessProvider";
import { formatFileSize } from "@/lib/knowledge-helpers";
import { useLibraryStorage } from "./library-availability";

/**
 * The Library tab, one component for every role. It shows the same rows for admins and students: the library's
 * stored size from the workspace data-discovery endpoint. Model and engine
 * configuration lives under the admin Models & services group, not here.
 * The demo's quota bar and indexing defaults have
 * no backing API today and are omitted.
 *
 * Discovery is closed to restricted learner accounts (403). For
 * them the storage row is omitted entirely; with no rows left the rail hides
 * the tab and a direct link returns to General. Retry is offered only for
 * transient failures: network errors and 5xx.
 */
export default function KnowledgeSettingsSection() {
  const { t } = useTranslation();
  const access = useSettingsAccess();
  const { state, bytes, retry } = useLibraryStorage(access);
  const showStorage = state !== "unavailable";

  return (
    <div data-settings-page="kb">
      <SettingsPageHeader title={t("Settings tab library")} />

      {!showStorage ? (
        <p className="py-4 text-sm text-[var(--muted-foreground)]">
          {t("No library settings available.")}
        </p>
      ) : (
        <SettingSection title={t("Storage usage")}>
          {state === "loading" ? (
            <div
              role="status"
              className="flex items-center gap-2 py-4 text-sm text-[var(--muted-foreground)]"
            >
              <Loader2 size={16} className="animate-spin" aria-hidden />
              {t("Loading...")}
            </div>
          ) : state === "error" ? (
            <p role="alert" className="py-3 text-sm text-[var(--destructive)]">
              {t("Unable to load storage usage.")}{" "}
              <button
                type="button"
                onClick={retry}
                className="underline underline-offset-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
              >
                {t("Retry")}
              </button>
            </p>
          ) : (
            <SettingRow
              title={t("Knowledge bases")}
              control={
                <span className="text-sm text-[var(--muted-foreground)]">
                  {t("Used {{size}}", { size: formatFileSize(bytes) })}
                </span>
              }
            />
          )}
        </SettingSection>
      )}
    </div>
  );
}
