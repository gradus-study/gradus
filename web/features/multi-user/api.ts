// Modified by the Gradus project, 2026.
import { apiFetch, apiUrl } from "@/core/http/client";
import type {
  DefaultGrantView,
  GrantPayload,
  MultiUserResources,
  ResetGrantView,
  UserGrantView,
} from "./types";

/**
 * A failed multi-user request that keeps the HTTP status. Callers need the
 * status to tell a real failure apart from the backend's deliberate 403 for
 * admin accounts (which have no grant or book assignment), so they can show a
 * localized explanation instead of the backend's English detail string.
 */
export class MultiUserApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "MultiUserApiError";
    this.status = status;
  }
}

async function readError(res: Response, fallback: string): Promise<string> {
  try {
    const data = await res.json();
    return String(data?.detail || fallback);
  } catch {
    return fallback;
  }
}

async function throwIfNotOk(res: Response, fallback: string): Promise<void> {
  if (res.ok) return;
  throw new MultiUserApiError(await readError(res, fallback), res.status);
}

export async function fetchAdminResources(): Promise<MultiUserResources> {
  const res = await apiFetch(apiUrl("/api/multi-user/admin/resources"));
  await throwIfNotOk(res, "Failed to load assignable resources");
  return (await res.json()) as MultiUserResources;
}

export async function fetchUserGrant(userId: string): Promise<UserGrantView> {
  const res = await apiFetch(
    apiUrl(`/api/multi-user/users/${encodeURIComponent(userId)}/grants`),
  );
  await throwIfNotOk(res, "Failed to load user grant");
  return (await res.json()) as UserGrantView;
}

export async function saveUserGrant(
  userId: string,
  grant: GrantPayload,
): Promise<GrantPayload> {
  const res = await apiFetch(
    apiUrl(`/api/multi-user/users/${encodeURIComponent(userId)}/grants`),
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ grant }),
    },
  );
  await throwIfNotOk(res, "Failed to save user grant");
  const data = await res.json();
  return data.grant as GrantPayload;
}

export async function resetUserGrant(userId: string): Promise<ResetGrantView> {
  const res = await apiFetch(
    apiUrl(`/api/multi-user/users/${encodeURIComponent(userId)}/grants`),
    { method: "DELETE" },
  );
  await throwIfNotOk(res, "Failed to reset user grant");
  return (await res.json()) as ResetGrantView;
}

export async function fetchDefaultGrant(): Promise<DefaultGrantView> {
  const res = await apiFetch(apiUrl("/api/multi-user/admin/default-grant"));
  await throwIfNotOk(res, "Failed to load default grant");
  return (await res.json()) as DefaultGrantView;
}

export async function saveDefaultGrant(
  grant: GrantPayload,
): Promise<DefaultGrantView> {
  const res = await apiFetch(apiUrl("/api/multi-user/admin/default-grant"), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ grant }),
  });
  await throwIfNotOk(res, "Failed to save default grant");
  return (await res.json()) as DefaultGrantView;
}
