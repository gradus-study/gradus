"use client";
// Modified by the Gradus project, 2026.

import { Lock } from "lucide-react";
import { useTranslation } from "react-i18next";

import { CAPABILITY_LOCKED_MESSAGE, type Capability } from "@/lib/capability-routes";

import { useCapabilityAccess } from "./CapabilityAccessContext";

/**
 * Full-surface "this feature is locked" notice. Shown in place of a feature
 * page when the current user lacks the required model capability. Never hides
 * the feature — it explains why it is unavailable and what to do.
 */
export function LockedFeatureNotice({
  capability,
}: {
  capability: Capability;
}) {
  const { t } = useTranslation();

  return (
    <div className="flex h-full w-full items-center justify-center p-6">
      <div className="flex max-w-md flex-col items-center gap-4 rounded-2xl border border-[var(--border)] bg-[var(--secondary)] px-8 py-10 text-center">
        <div className="flex h-12 w-12 items-center justify-center rounded-full bg-[var(--background)] text-[var(--muted-foreground)]">
          <Lock size={20} strokeWidth={1.8} />
        </div>
        <h2 className="text-base font-semibold text-[var(--foreground)]">
          {t("Feature locked")}
        </h2>
        <p className="text-sm leading-relaxed text-[var(--muted-foreground)]">
          {t(CAPABILITY_LOCKED_MESSAGE[capability])}
        </p>
      </div>
    </div>
  );
}

/**
 * Renders {children} only when the user has the required capability; otherwise
 * renders the locked notice. Pass capability=null to never gate.
 */
export function RequireCapability({
  capability,
  children,
}: {
  capability: Capability | null;
  children: React.ReactNode;
}) {
  const { has, loading, retrying, error, refresh } = useCapabilityAccess();
  const { t } = useTranslation();
  if (capability && loading) {
    return (
      <div className="p-6" aria-busy="true">
        {retrying ? t("Can't connect right now. Trying again…") : t("Loading...")}
      </div>
    );
  }
  if (capability && error) {
    return (
      <div className="flex flex-col items-center gap-3 p-6" role="alert">
        <p>{t("Could not load access. Check your connection and retry.")}</p>
        <button type="button" onClick={() => void refresh()}>
          {t("Retry")}
        </button>
      </div>
    );
  }
  if (capability && !has(capability)) {
    return <LockedFeatureNotice capability={capability} />;
  }
  return <>{children}</>;
}
