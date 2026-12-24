"use client";
// Modified by the Gradus project, 2026.

import dynamic from "next/dynamic";
import Link from "next/link";
import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useTranslation } from "react-i18next";
import { useSettings } from "@/features/settings/store/SettingsStore";
import { useSettingsAccess } from "@/features/settings/navigation/SettingsAccessProvider";
import { settingsAnchorHref } from "@/features/settings/navigation/settings-nav";
import {
  SETTINGS_PANEL_ID,
  resolveSettingsRoute,
  settingsTabId,
  type SettingsTabKey,
} from "@/features/settings/navigation/settings-tabs";
import { useLibraryStorage } from "@/features/settings/sections/library-availability";
import { UpstreamPage } from "./upstream-pages";

const loading = () => (
  <div
    className="min-h-48 animate-pulse rounded-xl bg-[var(--muted)]/30"
    aria-busy="true"
  />
);

// The shared user tabs: one component per page for every role.
const General = dynamic(() => import("@/features/settings/sections/GeneralSettingsSection"), { loading });
const Appearance = dynamic(() => import("@/features/settings/sections/AppearanceSettingsSection"), { loading });
const Knowledge = dynamic(() => import("@/features/settings/sections/KnowledgeSettingsSection"), { loading });
const Archive = dynamic(() => import("@/features/settings/sections/ArchiveSettingsSection"), { loading });
const Extensions = dynamic(() => import("@/features/settings/sections/ExtensionsSettingsSection"), { loading });
const About = dynamic(() => import("@/features/settings/sections/AboutSettingsSection"), { loading });

const TAB_PAGES: Record<SettingsTabKey, React.ComponentType> = {
  general: General,
  appearance: Appearance,
  kb: Knowledge,
  archive: Archive,
  ext: Extensions,
  about: About,
};

export default function SettingsPageContent({ section }: { section: string }) {
  const { t } = useTranslation();
  const router = useRouter();
  const access = useSettingsAccess();
  const { settingsLoading } = useSettings();
  const library = useLibraryStorage(access);
  const route = resolveSettingsRoute(section, access);
  const pageKey = route.pageKey;
  const unavailable = route.adminOnly || route.unknown;
  // A role with no Library rows never sees the tab; a direct link lands back
  // on General instead of an empty page.
  const kbHidden = route.tab === "kb" && access.resolved && !library.available;
  useEffect(() => {
    if (route.externalRedirectTo) {
      router.replace(route.externalRedirectTo + window.location.search, {
        scroll: false,
      });
      return;
    }
    const target = route.redirectTo ?? (kbHidden ? "general" : undefined);
    if (target)
      router.replace(settingsAnchorHref(target) + window.location.search, {
        scroll: false,
      });
  }, [route.externalRedirectTo, route.redirectTo, kbHidden, router]);
  if (!access.resolved) return loading();
  // General and Appearance read the interface catalog; keep the skeleton
  // until that read resolves.
  const waitingForSettings =
    !unavailable &&
    settingsLoading &&
    (pageKey !== undefined || route.tab === "general" || route.tab === "appearance");
  const TabPage = TAB_PAGES[route.tab as SettingsTabKey];
  return (
    <fieldset
      className="min-w-0"
      data-settings-page={route.tab}
    >
      <div
        role="tabpanel"
        id={SETTINGS_PANEL_ID}
        aria-labelledby={settingsTabId(route.tab)}
        tabIndex={0}
        className="outline-hidden"
      >
        {unavailable ? (
          <div className="space-y-4">
            <h1 className="text-xl font-semibold">
              {t("This settings page is unavailable.")}
            </h1>
            <Link
              href="/settings/general"
              className="text-sm underline underline-offset-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
            >
              {t("Back to settings")}
            </Link>
          </div>
        ) : waitingForSettings || kbHidden ? (
          loading()
        ) : pageKey ? (
          <UpstreamPage pageKey={pageKey} />
        ) : TabPage ? (
          <TabPage key={route.tab} />
        ) : null}
      </div>
    </fieldset>
  );
}
