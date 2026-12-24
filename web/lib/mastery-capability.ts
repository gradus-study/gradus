// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The one place that knows the current and historical Mastery capability ids.
 *
 * `workspace_mode` is a separate concept and stays `mastery_path`; never use
 * these constants for it, for mastery_path_id, or for notebook/pending scopes.
 */
import { MASTERY_WORKSPACE_MODE } from "@/lib/workspace-mode";

export const TM_MASTERY_CAPABILITY_VALUE = "tm_mastery";
export const LEGACY_MASTERY_CAPABILITY_VALUE = "mastery_path";
export const MASTERY_CAPABILITY_VALUE = TM_MASTERY_CAPABILITY_VALUE;

/**
 * The capability a mastery conversation runs on, by its mode. Designing the
 * outline is DeepTutor's own mastery agent (`mastery_path`: mastery_build,
 * mastery_sources, the course draft); tm-service has no outline handling.
 * Study and review stay on `tm_mastery`.
 */
export function masteryCapabilityForMode(
  mode: string | null | undefined,
): string {
  return mode === "outline"
    ? LEGACY_MASTERY_CAPABILITY_VALUE
    : TM_MASTERY_CAPABILITY_VALUE;
}

export function isMasteryCapability(
  value: string | null | undefined,
): boolean {
  return (
    value === TM_MASTERY_CAPABILITY_VALUE ||
    value === LEGACY_MASTERY_CAPABILITY_VALUE
  );
}

export function restoreSessionCapability(
  capability: string | null | undefined,
  workspaceMode: string | null | undefined,
): string | null {
  const restored = capability || null;
  if (!restored || restored === workspaceMode) return null;
  if (
    restored === TM_MASTERY_CAPABILITY_VALUE &&
    workspaceMode !== MASTERY_WORKSPACE_MODE
  ) {
    return null;
  }
  return restored;
}
