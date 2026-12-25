// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/workspace-mode.ts.
export type WorkspaceMode =
  "mastery_path";

export const MASTERY_WORKSPACE_MODE = "mastery_path" as const;

const CONFIGURED_WORKSPACE_ACTIONS = new Set([
  "deep_research",
]);

/** Actions whose prompt must wait for the learner to confirm their settings. */
export function workspaceActionNeedsConfiguration(
  value: string | null | undefined,
): boolean {
  return CONFIGURED_WORKSPACE_ACTIONS.has(value ?? "");
}

export function normalizeWorkspaceMode(
  value: unknown,
  legacyCapability?: unknown,
): WorkspaceMode | null {
  if (value === MASTERY_WORKSPACE_MODE) {
    return value;
  }
  if (legacyCapability === MASTERY_WORKSPACE_MODE) {
    return legacyCapability;
  }
  return null;
}
