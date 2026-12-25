// Modified by the Gradus project, 2026.
import type { StreamEvent } from "@/features/chat/model/protocol";
import { toolMetadataOf } from "@/core/turn/needed-credential";

export {
  extractSetupCredential,
  type NeededCredential as SetupCredentialData,
} from "@/core/turn/needed-credential";

/**
 * Reading the setup capability's signals off a turn's event stream.
 *
 * Kept as pure functions, apart from the components that render them, for the
 * same reason `lib/ask-user-state.ts` is: the interesting logic is which events
 * count and how they are deduplicated, and that deserves tests that do not need
 * a DOM.
 *
 * Mirrors the metadata written by `deeptutor/capabilities/setup/tools.py`.
 */

/**
 * Stable ids for every `setup_applied` signal across a conversation.
 *
 * One id per tool call, so a caller can honour each exactly once: replayed
 * history and ordinary re-renders must not keep re-applying a preference the
 * user may have changed by hand since. Falls back to key+seq when the transport
 * did not carry a tool call id, which still distinguishes separate writes.
 */
export function collectAppliedSettingIds(
  messages: ReadonlyArray<{ events?: StreamEvent[] }> | undefined,
): string[] {
  if (!messages || messages.length === 0) return [];
  const ids: string[] = [];
  const seen = new Set<string>();
  for (const message of messages) {
    for (const event of message.events ?? []) {
      const toolMetadata = toolMetadataOf(event);
      if (!toolMetadata) continue;
      const applied = toolMetadata.setup_applied;
      if (!applied || typeof applied !== "object") continue;
      const meta = (event.metadata ?? {}) as Record<string, unknown>;
      const callId =
        (event as { tool_call_id?: string }).tool_call_id ??
        (typeof meta.tool_call_id === "string" ? meta.tool_call_id : "");
      const key = String((applied as Record<string, unknown>).key ?? "");
      const id = callId || (key ? `${key}:${event.seq ?? ""}` : "");
      if (!id || seen.has(id)) continue;
      seen.add(id);
      ids.push(id);
    }
  }
  return ids;
}
