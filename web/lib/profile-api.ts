// Modified by the Gradus project, 2026.
import { apiFetch, apiUrl } from "@/core/http/client";
import type { AccountRole } from "@/lib/account-role";

export interface ProfileInfo {
  id: string;
  username: string;
  role: AccountRole;
  created_at: string;
  disabled?: boolean;
  /** User-chosen display name; null/absent falls back to the username. */
  display_name?: string | null;
  /** True while the account still uses an administrator-assigned password. */
  must_change_password?: boolean;
  can_change_password?: boolean;
  /** Avatar marker: "", "icon:<name>:<color>", or "img:<version>". */
  avatar?: string;
}

function extractDetail(data: unknown, fallback: string): string {
  if (typeof data === "object" && data !== null && "detail" in data) {
    const detail = (data as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
  }
  return fallback;
}

/** Change the signed-in user's own password (requires the current one). */
export async function changeOwnPassword(
  currentPassword: string,
  newPassword: string,
): Promise<void> {
  const res = await apiFetch(apiUrl("/api/auth/profile/password"), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      current_password: currentPassword,
      new_password: newPassword,
    }),
  });
  if (res.ok) return;
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    // Non-JSON error body: fall through to the generic message.
  }
  throw new Error(extractDetail(data, "Failed to change password"));
}

/** Fetch the signed-in user's own profile. */
export async function getProfile(): Promise<ProfileInfo> {
  const res = await apiFetch(apiUrl("/api/auth/profile"));
  if (!res.ok) throw new Error("Failed to fetch profile");
  return res.json();
}

/** A display-name save failure, carrying the HTTP status for translation. */
export class DisplayNameError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

/**
 * Set (or clear, with an empty string) the signed-in user's display name.
 * Returns the stored value, or null when cleared. The status is preserved on
 * failure so the UI maps 422 / 400 / 404 to translated messages.
 */
export async function setOwnDisplayName(
  displayName: string,
): Promise<string | null> {
  const res = await apiFetch(apiUrl("/api/auth/profile/display-name"), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ display_name: displayName }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    throw new DisplayNameError(
      res.status,
      extractDetail(data, "Failed to update display name"),
    );
  }
  const data = (await res.json()) as {
    ok?: boolean;
    display_name?: string | null;
  };
  return data.display_name ?? null;
}

/**
 * Persist an icon-based avatar choice ("icon:<name>:<color>") or reset to the
 * deterministic fallback (""). Uploaded-image markers are managed by
 * `uploadAvatarImage`.
 */
export async function setAvatarMarker(avatar: string): Promise<string> {
  const res = await apiFetch(apiUrl("/api/auth/profile"), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ avatar }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new Error(extractDetail(data, "Failed to update avatar"));
  }
  const data = await res.json();
  return String(data.avatar ?? avatar);
}

/** Upload an avatar image (already cropped/resized client-side). */
export async function uploadAvatarImage(blob: Blob): Promise<string> {
  const form = new FormData();
  form.append("file", blob, "avatar");
  const res = await apiFetch(apiUrl("/api/auth/profile/avatar"), {
    method: "PUT",
    body: form,
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new Error(extractDetail(data, "Failed to upload avatar"));
  }
  const data = await res.json();
  return String(data.avatar ?? "");
}

/** Remove the uploaded avatar image and reset the marker. */
export async function removeAvatarImage(): Promise<void> {
  const res = await apiFetch(apiUrl("/api/auth/profile/avatar"), {
    method: "DELETE",
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new Error(extractDetail(data, "Failed to remove avatar"));
  }
}

/** Build the image URL for an "img:<version>" marker (version cache-busts). */
export function avatarImageUrl(userId: string, marker: string): string {
  const version = marker.startsWith("img:") ? marker.slice(4) : "0";
  return apiUrl(
    `/api/auth/avatar/${encodeURIComponent(userId)}?v=${encodeURIComponent(version)}`,
  );
}
