"use client";
// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/components/settings/SettingsPageContent.tsx.

import Link from "next/link";
import { useTranslation } from "react-i18next";
import { useSettings } from "@/features/settings/store/SettingsStore";
import {
  ADMIN_PANEL_ID,
  adminPanelHref,
  adminTabId,
  resolveAdminRoute,
} from "@/features/admin/navigation/admin-pages";
import { UpstreamPage } from "@/components/settings/upstream-pages";

const loading = () => (
  <div
    className="min-h-48 animate-pulse rounded-xl bg-[var(--muted)]/30"
    aria-busy="true"
  />
);

/**
 * The admin panel page for an `/admin/<section>` route.
 * The user-management and question-source pages are their own static routes;
 * this renders the configuration pages. AdminPanelMain only mounts it for
 * administrators.
 */
export default function AdminPanelContent({ section }: { section: string }) {
  const { t } = useTranslation();
  const { settingsLoading } = useSettings();
  const route = resolveAdminRoute(section);
  const pageKey = route.key;

  if (route.unknown) {
    return (
      <div className="space-y-4">
        <h1 className="text-xl font-semibold">
          {t("This settings page is unavailable.")}
        </h1>
        <Link
          href={adminPanelHref("users")}
          className="text-sm underline underline-offset-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
        >
          {t("Back to settings")}
        </Link>
      </div>
    );
  }

  return (
    <fieldset
      className="min-w-0"
      data-admin-page={pageKey}
    >
      <div
        role="tabpanel"
        id={ADMIN_PANEL_ID}
        aria-labelledby={adminTabId(pageKey)}
        tabIndex={0}
        className="outline-hidden"
      >
        {settingsLoading ? (
          loading()
        ) : (
          <UpstreamPage pageKey={pageKey} />
        )}
      </div>
    </fieldset>
  );
}
