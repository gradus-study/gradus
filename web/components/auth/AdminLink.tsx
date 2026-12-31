"use client";
// Modified by the Gradus project, 2026.

import Link from "next/link";
import { usePathname } from "next/navigation";
import { ShieldCheck } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useAuthStatus } from "@/hooks/useAuthStatus";
import Tooltip from "@/shared/ui/Tooltip";

interface AdminLinkProps {
  collapsed?: boolean;
  menuItem?: boolean;
}

export function AdminLink({ collapsed = false, menuItem = false }: AdminLinkProps) {
  const pathname = usePathname();
  const { t } = useTranslation();
  const { enabled, isAdmin } = useAuthStatus();

  if (!enabled || !isAdmin) return null;

  const active = pathname.startsWith("/admin");

  if (collapsed) {
    return (
      <Tooltip label={t("Admin — User Management")} side="right">
        <Link
          href="/admin/users"
          className={`rounded-lg p-2 transition-colors
            ${
              active
                ? "bg-[var(--primary)]/10 text-[var(--primary)]"
                : "text-[var(--muted-foreground)] hover:bg-[var(--background)]/50 hover:text-[var(--foreground)]"
            }`}
          aria-label={t("Admin")}
          role={menuItem ? "menuitem" : undefined}
        >
          <ShieldCheck size={16} strokeWidth={1.5} />
        </Link>
      </Tooltip>
    );
  }

  return (
    <Link
      href="/admin/users"
      role={menuItem ? "menuitem" : undefined}
      className={`flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-[13.5px] transition-colors
        ${
          active
            ? "bg-[var(--primary)]/10 text-[var(--primary)]"
            : "text-[var(--muted-foreground)] hover:bg-[var(--background)]/50 hover:text-[var(--foreground)]"
        }`}
    >
      <ShieldCheck size={16} strokeWidth={1.5} />
      <span>{t("Admin")}</span>
    </Link>
  );
}
