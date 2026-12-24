// MIT-licensed project file (not derived from DeepTutor sources).

/**
 * The name the UI shows for an account: the user-chosen display name when
 * set, otherwise the login username. The username stays
 * the read-only login identity, shown only in Profile → Account.
 */
export function displayNameOf(user: {
  display_name?: string | null;
  username?: string | null;
}): string {
  return user.display_name?.trim() || user.username || "";
}
