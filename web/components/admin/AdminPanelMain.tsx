"use client";
// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/components/settings/SettingsMain.tsx.

import { useEffect, useRef, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { ArrowLeft } from "lucide-react";
import { useTranslation } from "react-i18next";
import { PageContainer } from "@/components/layout/FeaturePage";
import { SettingsLoadStatusBanner } from "@/components/settings/SettingsLoadStatusBanner";
import { SETTINGS_RETURN_KEY } from "@/components/settings/SettingsReturnTracker";
import { useSettings } from "@/features/settings/store/SettingsStore";
import { useDevice } from "@/hooks/useDevice";
import { useShortcutHelpHotkey } from "@/hooks/useShortcutHelpHotkey";
import { browserStorage } from "@/shared/storage";
import { fetchAuthStatus } from "@/lib/auth";
import AdminPanelNav from "./AdminPanelNav";

/**
 * The admin panel shell: a separate full-page surface
 * with its own rail, in the same visual language as the settings shell —
 * desktop rail + content column, tablet icon rail, mobile two-level
 * list/detail with a back button, and a 返回应用 header. Only administrators
 * reach it; everyone else is sent home (unauthenticated visitors to login).
 */
export default function AdminPanelMain({ children }: { children: React.ReactNode }) {
  const { t } = useTranslation();
  const pathname = usePathname();
  const router = useRouter();
  const { isMobile } = useDevice();
  const { setActiveSection } = useSettings();
  useShortcutHelpHotkey();
  const [allowed, setAllowed] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const priorPath = useRef(pathname);
  const section = pathname.split("/")[2] || "";

  // Gate the whole panel: the configuration pages must never mount for a
  // non-admin account (their backend reads are admin-only).
  useEffect(() => {
    let cancelled = false;
    void fetchAuthStatus().then((status) => {
      if (cancelled) return;
      if (!status?.authenticated) {
        router.replace("/login");
        return;
      }
      if (status.role !== "admin") {
        router.replace("/");
        return;
      }
      setAllowed(true);
    });
    return () => {
      cancelled = true;
    };
  }, [router]);

  useEffect(() => {
    setActiveSection(section || "users");
    // jsdom does not implement Element.scrollTo; keep the shell mountable in
    // tests that render it without the shared setup (defensive optional call).
    scroller.current?.scrollTo?.({ top: 0, behavior: "instant" });
    if (priorPath.current !== pathname) content.current?.focus({ preventScroll: true });
    priorPath.current = pathname;
  }, [pathname, section, setActiveSection]);

  const returnToApp = () => {
    let destination = "/";
    try {
      const stored = browserStorage.readRaw("session", SETTINGS_RETURN_KEY);
      if (
        stored?.startsWith("/") &&
        !stored.startsWith("//") &&
        !stored.startsWith("/settings") &&
        !stored.startsWith("/admin")
      )
        destination = stored;
    } catch {
      /* Home is a safe fallback. */
    }
    router.push(destination);
  };

  const returnButton = (
    <button
      type="button"
      onClick={returnToApp}
      className="flex min-h-[44px] items-center gap-2 rounded-md px-2.5 py-1.5 text-[13px] font-medium text-foreground outline-hidden transition-colors hover:bg-accent/60 hover:text-foreground focus-visible:ring-2 focus-visible:ring-[var(--ring)] md:min-h-0"
    >
      <ArrowLeft size={16} strokeWidth={1.7} />
      {t("Back to app")}
    </button>
  );

  if (!allowed) {
    return (
      <div className="fixed inset-0 flex items-center justify-center bg-[var(--background)]">
        <div className="min-h-48 w-full max-w-[860px] animate-pulse rounded-xl bg-[var(--muted)]/30" aria-busy="true" />
      </div>
    );
  }

  const showList = isMobile && !section;
  const showContent = !isMobile || Boolean(section);

  return (
    <div
      className="fixed inset-0 flex h-dvh overflow-hidden bg-[var(--background)]"
      data-admin-shell
    >
      {!isMobile && (
        <aside
          data-admin-rail
          className="hidden w-[68px] shrink-0 flex-col border-r border-border/60 bg-[color-mix(in_srgb,var(--muted)_25%,var(--background))] pt-3 md:flex lg:w-[248px]"
        >
          <AdminPanelNav />
        </aside>
      )}
      <main className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <header
          data-admin-header
          className="flex h-14 shrink-0 items-center gap-2 border-b border-border/50 px-3 md:px-6"
        >
          {isMobile && section ? (
            <button
              type="button"
              onClick={() => router.push("/admin")}
              aria-label={t("Admin panel")}
              className="flex min-h-[44px] items-center gap-1.5 rounded-md px-2 text-sm font-medium text-[var(--foreground)] outline-hidden transition-colors hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
            >
              <ArrowLeft size={18} strokeWidth={1.7} aria-hidden />
              {t("Admin panel")}
            </button>
          ) : (
            <>
              {returnButton}
              <span className="text-base font-semibold text-[var(--foreground)]">
                {t("Admin panel")}
              </span>
            </>
          )}
        </header>
        {showList && (
          <div
            data-admin-list
            className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden md:hidden"
          >
            <AdminPanelNav list />
          </div>
        )}
        {showContent && (
          <div
            ref={scroller}
            data-admin-scroll
            className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden [scrollbar-gutter:stable]"
          >
            <PageContainer ref={content} tabIndex={-1} className="pb-20 outline-hidden">
              <SettingsLoadStatusBanner />
              {children}
            </PageContainer>
          </div>
        )}
      </main>
    </div>
  );
}
