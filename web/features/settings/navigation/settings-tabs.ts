// MIT-licensed project file (not derived from DeepTutor sources).

import type { SettingsAccess } from "./settings-access";
import { resolveSettingsKey } from "./settings-nav";

/**
 * User settings: one rail for every role, holding only
 * the things that affect the signed-in person. Admin configuration lives in
 * the separate `/admin` panel; old admin links under `/settings` redirect
 * there for admins and fall back to General for everyone else.
 */
export const SHARED_SETTINGS_TABS = [
  "general",
  "appearance",
  "kb",
  "archive",
  "ext",
] as const;

export const SETTINGS_TABS = [...SHARED_SETTINGS_TABS, "about"] as const;

export type SettingsTabKey = (typeof SETTINGS_TABS)[number];

export function isSettingsTabKey(value: string): value is SettingsTabKey {
  return (SETTINGS_TABS as readonly string[]).includes(value);
}

export const SETTINGS_PANEL_ID = "settings-tabpanel";
export const settingsTabId = (key: string) => `settings-tab-${key}`;

export interface SettingsRoute {
  /** The rail entry this URL selects (a shared tab, or "general" while redirecting). */
  tab: string;
  /** A legacy key the shared tab fully replaces; the URL is rewritten to it. */
  redirectTo?: SettingsTabKey;
  /** A destination outside the settings document (/profile, /admin/<key>). */
  externalRedirectTo?: string;
  /** An upstream page component rendered inside the panel for this route. */
  pageKey?: string;
  /** Admin configuration is closed to non-admin accounts. */
  adminOnly?: boolean;
  /** The link is not a settings page this shell knows. */
  unknown?: boolean;
}

/** Keys whose page fully moved into a shared tab for every role. */
const MOVED_TO_TAB: Record<string, SettingsTabKey> = {
  overview: "general",
  knowledge: "kb",
  // The shortcuts tab became an app-wide help dialog (? / Ctrl-⌘-/), with a
  // View row on General.
  keys: "general",
};

/**
 * Admin configuration pages. They left the settings rail for the `/admin`
 * panel: an admin deep link under `/settings` redirects
 * to the matching panel page; a student link lands on the unavailable state.
 */
const ADMIN_ONLY = new Set([
  "connections",
  "llm",
  "models",
  "task-models",
  "embedding",
  "search",
  "document-parsing",
  "tts",
  "stt",
  "voice",
  "agents",
  "tools",
  "capabilities",
  "attachments",
  "workspace",
  "data-migration",
  "usage",
  "network",
  "status",
  "users",
  "question-sources",
]);

export function isAdminOnlySettingsKey(key: string): boolean {
  return ADMIN_ONLY.has(key) || key.startsWith("agent-");
}

/**
 * Map every `/settings/<section>` key — canonical, aliased or legacy — onto
 * the user rail, the profile page, or the admin panel.
 */
export function resolveSettingsRoute(
  section: string,
  access: SettingsAccess,
): SettingsRoute {
  const rawKey = (section || "general").trim() || "general";
  const key = resolveSettingsKey(rawKey);
  const admin = access.resolved && !access.hideAdminOnly;

  if (isSettingsTabKey(key)) return { tab: key };
  // The profile is its own page now, shared by every role.
  if (key === "profile") return { tab: "general", externalRedirectTo: "/profile" };
  // The upstream alias folds "document-parsing" into "knowledge" (Library),
  // so branch on the raw key: the engine page is an admin panel entry.
  if (rawKey === "document-parsing") {
    return admin
      ? { tab: "general", externalRedirectTo: "/admin/document-parsing" }
      : { tab: "general", adminOnly: true };
  }
  const moved = MOVED_TO_TAB[key];
  if (moved) return { tab: moved, redirectTo: moved };
  if (isAdminOnlySettingsKey(key)) {
    return admin
      ? { tab: "general", externalRedirectTo: `/admin/${key}` }
      : { tab: "general", adminOnly: true };
  }
  return { tab: "general", unknown: true };
}
