// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import Link from "next/link";
import { ArrowLeft } from "lucide-react";
import { useTranslation } from "react-i18next";

import { SettingsPageHeader } from "@/components/settings/shared";
import { UserAccessSections } from "./UserAccessSections";

/**
 * The system-wide grant every assignable account inherits until an admin
 * writes that account's own file. Admin accounts use the main
 * workspace and are never affected by it.
 */
export function DefaultGrantPage() {
  const { t } = useTranslation();
  return (
    <div data-admin-default-grant>
      <Link
        href="/admin/users"
        className="mb-5 inline-flex items-center gap-1.5 text-sm text-[var(--muted-foreground)] hover:text-[var(--foreground)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
      >
        <ArrowLeft size={15} aria-hidden />
        {t("Back to users")}
      </Link>
      <SettingsPageHeader
        title={t("Default authorization")}
        description={t(
          "Applies to every user who has no individual access settings. Admin accounts are not affected.",
        )}
      />
      <UserAccessSections mode="default" />
    </div>
  );
}

export default DefaultGrantPage;
