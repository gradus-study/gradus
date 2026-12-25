// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/recovery-principal.ts.
/** Recovery ownership comes only from a resolved server authentication status. */
export const RECOVERY_PRINCIPAL_CHANGED = "deeptutor:recovery-principal-changed";
let principal: string | null = null;
let lastKnown: string | null = null;
let changes = 0;

export function recoveryPrincipal(): string | null {
  return principal;
}

/** Whose page this is: the last resolved account, also while its status is being asked again. */
export function pageAccount(): string | null {
  return lastKnown;
}

/** How often another account has taken over this page. */
export function pageAccountChanges(): number {
  return changes;
}

const PAGE_ACCOUNT_LEFT = "gradus:page-account-left";

/** The page's account signed out or another one took over; not when it is only being asked again. */
export function onPageAccountLeft(listener: () => void): () => void {
  window.addEventListener(PAGE_ACCOUNT_LEFT, listener);
  return () => window.removeEventListener(PAGE_ACCOUNT_LEFT, listener);
}

export function onRecoveryPrincipalChange(listener: () => void): () => void {
  window.addEventListener(RECOVERY_PRINCIPAL_CHANGED, listener);
  return () => window.removeEventListener(RECOVERY_PRINCIPAL_CHANGED, listener);
}

export function updateRecoveryPrincipal(status: {
  enabled: boolean; authenticated: boolean; user_id?: string;
} | null): void {
  const next = status?.enabled === false ? "single-user"
    : status?.enabled === true && status.authenticated === true &&
      typeof status.user_id === "string" && status.user_id.trim()
      ? "user:" + status.user_id : null;
  const signedOut = status !== null && next === null;
  if (lastKnown !== null && (signedOut || (next !== null && next !== lastKnown)) &&
      typeof window !== "undefined") {
    window.dispatchEvent(new Event(PAGE_ACCOUNT_LEFT));
  }
  if (next === principal) return;
  principal = next;
  if (next !== null) {
    if (lastKnown !== null && next !== lastKnown) changes += 1;
    lastKnown = next;
  }
  if (typeof window !== "undefined") window.dispatchEvent(new Event(RECOVERY_PRINCIPAL_CHANGED));
}
