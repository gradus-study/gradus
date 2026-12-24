// Modified by the Gradus project, 2026.
/**
 * Case-insensitive username / display-name filter backing the admin Users
 * search box, so admins can find an account by either name.
 * An empty / whitespace-only query returns the input list unchanged.
 *
 * Generic over `{ username, display_name? }` (rather than importing
 * UserRecord) so the module stays alias-free and loadable by the node unit
 * tests.
 */
export function filterUsersByQuery<
  T extends { username: string; display_name?: string | null },
>(
  users: T[],
  query: string,
): T[] {
  const normalized = query.trim().toLowerCase();
  if (!normalized) return users;
  return users.filter(
    (user) =>
      user.username.toLowerCase().includes(normalized) ||
      (user.display_name ?? "").toLowerCase().includes(normalized),
  );
}
