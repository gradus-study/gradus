"use client";
// Modified by the Gradus project, 2026.

import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTranslation } from "react-i18next";
import {
  AUTH_PROFILE_CHANGED_EVENT,
  fetchAuthStatus,
  type AuthStatus,
} from "@/lib/auth";
import { displayNameOf } from "@/lib/display-name";
import { UserAvatar } from "@/components/UserAvatar";
import Tooltip from "@/shared/ui/Tooltip";

interface ProfileLinkProps {
  collapsed?: boolean;
  menuItem?: boolean;
}

export function ProfileLink({ collapsed = false, menuItem = false }: ProfileLinkProps) {
  const pathname = usePathname();
  const { t } = useTranslation();
  const [status, setStatus] = useState<AuthStatus | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () => {
      void fetchAuthStatus().then((next) => {
        // Only surface the link when auth is on AND the user is signed in.
        if (alive && next?.enabled && next?.authenticated) setStatus(next);
      });
    };
    load();
    window.addEventListener(AUTH_PROFILE_CHANGED_EVENT, load);
    return () => {
      alive = false;
      window.removeEventListener(AUTH_PROFILE_CHANGED_EVENT, load);
    };
  }, []);

  if (!status?.username) return null;

  const active = pathname.startsWith("/profile");
  const avatar = (
    <UserAvatar
      username={status.username}
      displayName={status.display_name}
      userId={status.user_id}
      avatar={status.avatar}
      role={status.role}
      size={collapsed ? 18 : 16}
      suppressTitle
    />
  );

  if (collapsed) {
    return (
      <Tooltip label={`${t("My profile")} — ${displayNameOf(status)}`} side="right">
        <Link
          href="/profile"
          className={`rounded-lg p-2 transition-colors
            ${
              active
                ? "bg-[var(--primary)]/10 text-[var(--primary)]"
                : "text-[var(--muted-foreground)] hover:bg-[var(--background)]/50 hover:text-[var(--foreground)]"
            }`}
          aria-label={t("My profile")}
          role={menuItem ? "menuitem" : undefined}
        >
          {avatar}
        </Link>
      </Tooltip>
    );
  }

  return (
    <Tooltip label={t("My profile")} as="div" className="w-full" side="right">
      <Link
        href="/profile"
        role={menuItem ? "menuitem" : undefined}
        className={`flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-[13.5px] transition-colors
          ${
            active
              ? "bg-[var(--primary)]/10 text-[var(--primary)]"
              : "text-[var(--muted-foreground)] hover:bg-[var(--background)]/50 hover:text-[var(--foreground)]"
          }`}
      >
        {avatar}
        <span className="truncate">{displayNameOf(status)}</span>
      </Link>
    </Tooltip>
  );
}
