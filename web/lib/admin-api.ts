// Modified by the Gradus project, 2026.
import { apiFetch, apiUrl } from "@/core/http/client";
import type { AccountRole } from "@/lib/account-role";

export interface UserRecord {
  id: string;
  username: string;
  role: AccountRole;
  created_at: string;
  disabled?: boolean;
  /** User-chosen display name; null/absent falls back to the username. */
  display_name?: string | null;
  /** Avatar marker: "", "icon:<name>:<color>", or "img:<version>". */
  avatar?: string;
}

export async function listUsers(): Promise<UserRecord[]> {
  const res = await apiFetch(apiUrl("/api/auth/users"));
  if (!res.ok) throw new Error("Failed to fetch users");
  return res.json();
}

export async function deleteUser(username: string): Promise<void> {
  const res = await apiFetch(
    apiUrl(`/api/auth/users/${encodeURIComponent(username)}`),
    {
      method: "DELETE",
    },
  );
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new Error(data.detail ?? "Failed to delete user");
  }
}

export interface UserBatchResult {
  row?: number;
  username: string;
  ok: boolean;
  error?: string | null;
  user?: CreatedUser;
}

export interface UserImportResult {
  ok: boolean;
  created_count: number;
  failed_count: number;
  results: UserBatchResult[];
}

export interface UserBatchDeleteResult {
  ok: boolean;
  deleted_count: number;
  failed_count: number;
  results: Omit<UserBatchResult, "row">[];
}

export async function importUsers(file: File): Promise<UserImportResult> {
  const body = new FormData();
  body.append("file", file);
  const res = await apiFetch(apiUrl("/api/auth/users/import"), {
    method: "POST",
    body,
  });
  if (!res.ok) {
    const data = (await res.json().catch(() => ({}))) as { detail?: unknown };
    throw new Error(
      typeof data.detail === "string"
        ? data.detail
        : "Failed to import users",
    );
  }
  return (await res.json()) as UserImportResult;
}

export async function deleteUsers(
  usernames: string[],
): Promise<UserBatchDeleteResult> {
  const res = await apiFetch(apiUrl("/api/auth/users/batch-delete"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ usernames }),
  });
  if (!res.ok) {
    const data = (await res.json().catch(() => ({}))) as { detail?: unknown };
    throw new Error(
      typeof data.detail === "string"
        ? data.detail
        : "Failed to delete users",
    );
  }
  return (await res.json()) as UserBatchDeleteResult;
}

export async function setUserRole(
  username: string,
  role: AccountRole,
): Promise<void> {
  const res = await apiFetch(
    apiUrl(`/api/auth/users/${encodeURIComponent(username)}/role`),
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ role }),
    },
  );
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new Error(data.detail ?? "Failed to update role");
  }
}

/**
 * Reset another account's password (admin only). The backend marks the
 * account must-change-password, so the user picks a new one at next sign-in.
 * Wraps the existing PUT /users/{username}/password endpoint; no backend change.
 */
export async function resetUserPassword(
  username: string,
  newPassword: string,
): Promise<void> {
  const res = await apiFetch(
    apiUrl(`/api/auth/users/${encodeURIComponent(username)}/password`),
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ new_password: newPassword }),
    },
  );
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    const detail = data?.detail;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail) && detail.length > 0 && detail[0]?.msg
          ? String(detail[0].msg)
          : "Failed to reset password";
    throw new Error(message);
  }
}

export interface CreatedUser {
  user_id: string;
  username: string;
  role: AccountRole;
  is_admin: boolean;
  display_name?: string | null;
}

/**
 * A failed account creation, carrying the HTTP status so the dialog can map
 * display-name failures (422 invalid, 400 unsupported deployment) to
 * translated messages instead of showing the raw backend detail.
 */
export class CreateUserError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function createUser(
  username: string,
  password: string,
  displayName?: string,
): Promise<CreatedUser> {
  const res = await apiFetch(apiUrl("/api/auth/users"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      username,
      password,
      ...(displayName ? { display_name: displayName } : {}),
    }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    const detail = data?.detail;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail) && detail.length > 0 && detail[0]?.msg
          ? String(detail[0].msg)
          : "Failed to create user";
    throw new CreateUserError(res.status, message);
  }
  return (await res.json()) as CreatedUser;
}
