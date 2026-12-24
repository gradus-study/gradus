// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useEffect, useState } from "react";

import {
  fetchAdminResources,
  fetchDefaultGrant,
  fetchUserGrant,
  resetUserGrant,
  saveDefaultGrant,
  saveUserGrant,
} from "./api";
import {
  applySection,
  type AccessKind,
  type AccessSectionValues,
} from "./grant-sections";
import type { GrantPayload, MultiUserResources } from "./types";

/** The grant editor works on one user, or on the system default. */
export type GrantTarget =
  | { kind: "user"; userId: string }
  | { kind: "default" };

/** A 403 on a grant read means the account is an admin (main workspace only). */
function isForbidden(reason: unknown): boolean {
  return (
    typeof reason === "object" &&
    reason !== null &&
    "status" in reason &&
    (reason as { status?: unknown }).status === 403
  );
}

/**
 * Loads the assignable resources and one grant, and saves a single access
 * section at a time. A save re-reads the freshest grant,
 * replaces only the edited section and writes the whole document back — the
 * shape the grants API requires — so concurrent changes to other sections survive
 * untouched. Errors the
 * API returns (validation, concurrent-edit conflicts) propagate to the
 * caller, which surfaces them in the dialog.
 *
 * With ``kind: "default"`` the same editor reads and writes the system grant
 * that every account without its own file inherits. For a real user
 * the hook also reports whether the effective grant comes from that default,
 * and can reset the account to it by deleting the user's own file.
 *
 * `forbidden` separates the backend's deliberate 403 for admin accounts from
 * real failures: the detail page renders a localized explanation for it and
 * never the backend's English detail string.
 */
export function useUserGrant(target: GrantTarget) {
  const isDefault = target.kind === "default";
  const userId = target.kind === "user" ? target.userId : null;
  const [grant, setGrant] = useState<GrantPayload | null>(null);
  const [resources, setResources] = useState<MultiUserResources | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [forbidden, setForbidden] = useState(false);
  const [usesDefaultGrant, setUsesDefaultGrant] = useState(false);
  const [configured, setConfigured] = useState(false);
  const [defaultError, setDefaultError] = useState<string | null>(null);

  const read = useCallback(async () => {
    if (isDefault) {
      const view = await fetchDefaultGrant();
      return {
        grant: view.grant,
        usesDefaultGrant: false,
        configured: view.configured,
        defaultError: view.error ?? null,
      };
    }
    requireUserId(userId);
    const view = await fetchUserGrant(userId);
    return {
      grant: view.grant,
      usesDefaultGrant: view.uses_default_grant,
      configured: false,
      defaultError: null,
    };
  }, [isDefault, userId]);

  const reload = useCallback(async () => {
    setLoading(true);
    setError("");
    setForbidden(false);
    setGrant(null);
    setResources(null);
    setUsesDefaultGrant(false);
    setConfigured(false);
    setDefaultError(null);
    try {
      const [nextResources, fresh] = await Promise.all([
        fetchAdminResources(),
        read(),
      ]);
      setResources(nextResources);
      setGrant(fresh.grant);
      setUsesDefaultGrant(fresh.usesDefaultGrant);
      setConfigured(fresh.configured);
      setDefaultError(fresh.defaultError);
    } catch (reason) {
      if (isForbidden(reason)) setForbidden(true);
      else setError(reason instanceof Error ? reason.message : "Failed to load grants");
    } finally {
      setLoading(false);
    }
  }, [read]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const saveSection = useCallback(
    async (
      kind: AccessKind,
      value: AccessSectionValues[AccessKind],
    ): Promise<GrantPayload> => {
      const fresh = await read();
      const next = applySection(fresh.grant, kind, value);
      if (isDefault) {
        const saved = await saveDefaultGrant(next);
        setGrant(saved.grant);
        setConfigured(saved.configured);
        setDefaultError(saved.error ?? null);
        return saved.grant;
      }
      requireUserId(userId);
      const saved = await saveUserGrant(userId, next);
      setGrant(saved);
      // Writing the user's own file is exactly what stops it following the
      // default, even when the submitted values match the default today.
      setUsesDefaultGrant(false);
      return saved;
    },
    [isDefault, read, userId],
  );

  const resetToDefault = useCallback(async () => {
    requireUserId(userId);
    const reset = await resetUserGrant(userId);
    setGrant(reset.grant);
    setUsesDefaultGrant(reset.uses_default_grant);
    return reset;
  }, [userId]);

  return {
    grant,
    resources,
    loading,
    error,
    forbidden,
    usesDefaultGrant,
    configured,
    defaultError,
    reload,
    saveSection,
    resetToDefault,
  };
}

function requireUserId(userId: string | null): asserts userId is string {
  if (userId === null) throw new Error("A user id is required for user grants.");
}
