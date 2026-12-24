// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useDevice } from "@/hooks/useDevice";

/**
 * The admin panel root. Desktop lands on the first
 * entry (user management); mobile shows the panel's tab list, which the
 * shell renders at /admin. AdminPanelMain gates non-admins out.
 */
export default function AdminEntry() {
  const router = useRouter();
  const { isMobile } = useDevice();
  useEffect(() => {
    if (!isMobile) router.replace("/admin/users");
  }, [isMobile, router]);
  if (isMobile) return null;
  return <div className="min-h-48" aria-busy="true" />;
}
