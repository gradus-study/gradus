// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { usePathname } from "next/navigation";

import { usePageSlotRef } from "@/components/layout/PageChrome";
import { useDevice } from "@/hooks/useDevice";

/**
 * The top bar on a wide screen: what is open (a conversation's title, handed
 * up by the page) and the page's own actions. It carries no location crumbs:
 * the sidebar already shows where the page is. Phones keep AppShell's own
 * row, which owns the drawer.
 */
export function TmPageBar() {
  const { isMobile } = useDevice();
  const pathname = usePathname();
  const instanceRef = usePageSlotRef("instance");
  const actionsRef = usePageSlotRef("actions");
  if (isMobile || pathname?.startsWith("/learning/reader/")) return null;
  return (
    <div className="dt-page-bar tm-topbar">
      <div ref={instanceRef} className="dt-page-bar-instance" />
      <div ref={actionsRef} className="dt-page-bar-actions" />
    </div>
  );
}
