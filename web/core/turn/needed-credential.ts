// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/setup-signals.ts.
import type { StreamEvent } from "./protocol";
import { toolResultMetadata } from "./tool-event";

/** A credential that a step needs and the assistant must not touch, and where to enter it. */
export interface NeededCredential {
  service: string;
  label: string;
  settingsPath: string;
  reason: string;
}

export function toolMetadataOf(event: StreamEvent): Record<string, unknown> | null {
  if (event.type !== "tool_result") return null;
  return toolResultMetadata(event.metadata);
}

/**
 * The most recent credential hand-off in this message, if any.
 *
 * `settingsPath` is required to be an in-app settings route: it is rendered as
 * a navigation target, and constraining it here means a malformed or hostile
 * value cannot turn the card into an open redirect.
 */
export function extractSetupCredential(
  events: StreamEvent[] | undefined,
): NeededCredential | null {
  if (!events || events.length === 0) return null;
  let latest: NeededCredential | null = null;
  for (const event of events) {
    const toolMetadata = toolMetadataOf(event);
    if (!toolMetadata) continue;
    const raw = toolMetadata.setup_credential;
    if (!raw || typeof raw !== "object") continue;
    const payload = raw as Record<string, unknown>;
    const settingsPath = String(payload.settings_path ?? "").trim();
    if (!settingsPath.startsWith("/settings")) continue;
    latest = {
      service: String(payload.service ?? ""),
      label: String(payload.label ?? ""),
      settingsPath,
      reason: String(payload.reason ?? ""),
    };
  }
  return latest;
}
