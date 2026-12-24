// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { Fragment, useRef } from "react";
import { usePathname, useRouter } from "next/navigation";
import { useTranslation } from "react-i18next";
import Tooltip from "@/shared/ui/Tooltip";
import { useDevice } from "@/hooks/useDevice";
import { settingsPageFamily } from "@/features/settings/navigation/settings-pages";
import {
  ADMIN_PANEL_ID,
  ADMIN_PAGE_GROUPS,
  adminPanelHref,
  adminTabId,
  resolveAdminRoute,
} from "@/features/admin/navigation/admin-pages";

/**
 * The admin panel rail: the same visual language as the
 * settings rail — shared row tokens, a tablet icon rail with shared Tooltips,
 * group headings that collapse to a divider on the icon rail, and the same
 * arrow/Home/End keyboard navigation. Every entry is an in-panel tab.
 */
export default function AdminPanelNav({
  onNavigate,
  list = false,
}: {
  onNavigate?: () => void;
  list?: boolean;
}) {
  const { t, i18n } = useTranslation();
  const zh = i18n.language?.toLowerCase().startsWith("zh");
  const pathname = usePathname();
  const router = useRouter();
  const { isDesktop } = useDevice();
  const refs = useRef<Record<string, HTMLAnchorElement | null>>({});
  const section = pathname.split("/")[2] || "";
  const active = resolveAdminRoute(section).key;

  const groups = ADMIN_PAGE_GROUPS.map((group) => ({
    label: zh ? group.label.zh : t(group.label.en),
    entries: group.entries.map((entry) => ({
      key: entry.key,
      label: zh ? entry.label.zh : t(entry.label.en),
      icon: entry.icon,
      href: adminPanelHref(entry.key),
    })),
  }));
  const entries = groups.flatMap((group) => group.entries);

  const select = (href: string) => {
    onNavigate?.();
    router.push(href);
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLAnchorElement>) => {
    const index = entries.findIndex((entry) =>
      settingsPageFamily(entry.key).includes(active),
    );
    let next: number | null = null;
    if (event.key === "ArrowDown" || event.key === "ArrowRight") {
      next = (index + 1) % entries.length;
    } else if (event.key === "ArrowUp" || event.key === "ArrowLeft") {
      next = (index - 1 + entries.length) % entries.length;
    } else if (event.key === "Home") {
      next = 0;
    } else if (event.key === "End") {
      next = entries.length - 1;
    }
    if (next === null) return;
    event.preventDefault();
    const entry = entries[next];
    refs.current[entry.key]?.focus();
    select(entry.href);
  };

  const renderEntry = (entry: (typeof entries)[number]) => {
    const Icon = entry.icon;
    const selected = settingsPageFamily(entry.key).includes(active);
    const link = (
      <a
        key={entry.key}
        ref={(node) => {
          refs.current[entry.key] = node;
        }}
        href={entry.href}
        role="tab"
        id={adminTabId(entry.key)}
        aria-selected={selected}
        aria-controls={list ? undefined : ADMIN_PANEL_ID}
        aria-label={entry.label}
        tabIndex={selected ? 0 : -1}
        onClick={(event) => {
          event.preventDefault();
          select(entry.href);
        }}
        onKeyDown={onKeyDown}
        className={`flex shrink-0 items-center gap-2.5 rounded-lg text-sm outline-hidden transition-colors focus-visible:ring-2 focus-visible:ring-[var(--ring)] ${
          list ? "min-h-[44px] px-3" : "h-10 w-full justify-center px-2.5 lg:justify-start"
        } ${
          selected
            ? "bg-[var(--accent)] font-medium text-[var(--foreground)]"
            : "text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
        }`}
      >
        <Icon size={16} strokeWidth={1.7} aria-hidden className="shrink-0" />
        <span className={`min-w-0 flex-1 truncate ${list ? "" : "hidden lg:block"}`}>
          {entry.label}
        </span>
      </a>
    );
    if (list || isDesktop) return link;
    return (
      <Tooltip key={entry.key} label={entry.label} side="right" className="w-full">
        {link}
      </Tooltip>
    );
  };

  const renderHeading = (label: string) => (
    <Fragment key={`heading-${label}`}>
      <p
        role="presentation"
        className={`px-2.5 pb-1 pt-4 text-xs font-medium text-[var(--muted-foreground)] ${list ? "" : "hidden lg:block"}`}
      >
        {label}
      </p>
      <div
        aria-hidden
        className={`mx-2.5 my-2 border-t border-[var(--border)]/60 ${list ? "hidden" : "lg:hidden"}`}
      />
    </Fragment>
  );

  return (
    <nav
      role="tablist"
      aria-label={t("Admin panel")}
      aria-orientation="vertical"
      className={
        list
          ? "flex flex-col gap-1 px-3 pb-6 pt-2"
          : "flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto px-2.5 pb-6 pt-1"
      }
      data-admin-tabs
    >
      {groups.map((group) => (
        <Fragment key={group.label}>
          {renderHeading(group.label)}
          {group.entries.map(renderEntry)}
        </Fragment>
      ))}
    </nav>
  );
}
