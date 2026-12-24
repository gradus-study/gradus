// MIT-licensed project file (not derived from DeepTutor sources).

import { DisplayNameError } from "@/lib/profile-api";

/**
 * Translated profile-error mapping shared by the profile page and its
 * dialogs. Raw server detail is never shown: known
 * messages get their own translation, anything else falls back to a
 * translated generic.
 */
export const TRANSLATABLE_PROFILE_ERRORS = new Set([
  "Failed to update avatar",
  "Failed to upload avatar",
  "Failed to remove avatar",
  "Current password is incorrect",
  "Failed to change password",
]);

export function profileErrorText(
  t: (key: string) => string,
  reason: unknown,
  fallbackKey: string,
): string {
  const message = reason instanceof Error ? reason.message : "";
  return TRANSLATABLE_PROFILE_ERRORS.has(message) ? t(message) : t(fallbackKey);
}

// Display-name failures map by HTTP status: 422 invalid
// input, 404 missing account; anything else is generic.
export function displayNameErrorText(
  t: (key: string) => string,
  reason: unknown,
): string {
  if (reason instanceof DisplayNameError) {
    if (reason.status === 422) return t("Invalid display name");
    if (reason.status === 404) return t("Account not found");
  }
  return t("Failed to update display name");
}
