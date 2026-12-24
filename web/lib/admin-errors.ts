// MIT-licensed project file (not derived from DeepTutor sources).

import { CreateUserError } from "@/lib/admin-api";

/**
 * Translated create-user errors for the add-user dialog.
 * Display-name failures map by HTTP status like the self-service route
 * (422 invalid input), reusing the profile
 * display-name keys. The status alone is not enough: a 422 can also come
 * from username/password validation, so only a display-name detail is
 * mapped to the display-name message. Other failures keep their message,
 * with a translated generic fallback.
 */
export function createUserErrorText(
  t: (key: string) => string,
  reason: unknown,
): string {
  if (reason instanceof CreateUserError) {
    if (reason.status === 422 && reason.message.startsWith("display_name"))
      return t("Invalid display name");
  }
  return reason instanceof Error && reason.message
    ? reason.message
    : t("Failed to create user");
}
