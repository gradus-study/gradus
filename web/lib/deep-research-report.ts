// Modified by the Gradus project, 2026.

import type { StreamEvent } from "@/features/chat/model/protocol";

export type DeepResearchFollowupStatus = "researching" | "done" | "failed";

function eventMetadata(event: StreamEvent): Record<string, unknown> {
  return (event.metadata ?? {}) as Record<string, unknown>;
}

export function isConfirmedResearchFollowup(
  events: StreamEvent[] | undefined,
): boolean {
  if (!events?.length) return false;
  if (
    events.some(
      (event) =>
        event.type === "result" &&
        eventMetadata(event).outline_preview === true,
    )
  ) {
    return false;
  }
  return events.some(
    (event) => event.stage === "researching" || event.stage === "reporting",
  );
}

export function researchFollowupStatus(
  events: StreamEvent[] | undefined,
): DeepResearchFollowupStatus {
  const done = [...(events ?? [])]
    .reverse()
    .find((event) => event.type === "done");
  if (!done) return "researching";
  const status = String(eventMetadata(done).status || "completed");
  if (status !== "completed") return "failed";
  const response = authoritativeResearchReport(events, "");
  return isStructurallyCompleteResearchReport(response) ? "done" : "failed";
}

function isStructurallyCompleteResearchReport(content: string): boolean {
  const normalized = normalizeDeepResearchReportFormatting(content).trim();
  if (!normalized) return false;
  // A confirmed outline always has at least one researched section, so a
  // complete report needs introduction + one body section + conclusion.
  const numberedSections = normalized.match(/^##\s+\d+\.\s*\S/gm) ?? [];
  if (numberedSections.length < 3) return false;
  if (normalized.endsWith("</details>")) return true;
  return /[.!?。！？)\]）】]$/.test(normalized);
}

export function normalizeDeepResearchReportFormatting(content: string): string {
  if (!content) return content;
  return content.replace(/^(# [^\r\n]*?)(?=##\s+\d+\.\s*)/, "$1\n\n");
}

export function authoritativeResearchReport(
  events: StreamEvent[] | undefined,
  fallback: string,
): string {
  for (let index = (events?.length ?? 0) - 1; index >= 0; index -= 1) {
    const event = events?.[index];
    if (!event || event.type !== "result") continue;
    const metadata = eventMetadata(event);
    if (metadata.outline_preview === true) continue;
    const response = metadata.response;
    if (typeof response === "string" && response.trim()) {
      return normalizeDeepResearchReportFormatting(response);
    }
  }
  return normalizeDeepResearchReportFormatting(fallback);
}

export function shouldReturnToChatAfterResearch(
  events: StreamEvent[] | undefined,
): boolean {
  if (!isConfirmedResearchFollowup(events)) return false;
  return Boolean(events?.some((event) => event.type === "done"));
}

/** The two-turn Deep Research bubble model, keyed by index in the visible path. */
export interface DeepResearchMergeModel {
  /** Parent (outline-preview) index -> the merged row it renders as. */
  mergedByParent: Map<
    number,
    { mergedEvents: StreamEvent[]; mergedContent: string }
  >;
  /** Follow-up rows folded into their parent: they render no bubble. */
  followupIndices: Set<number>;
}

interface DeepResearchMergeCandidate {
  role: string;
  capability?: string;
  content: string;
  events?: StreamEvent[];
}

/**
 * Fold each confirmed Deep Research follow-up into its outline-preview parent.
 *
 * Both the transcript and in-conversation find read this model: the follow-up
 * has no row (and no `data-turn-key`), so a search that indexed it would count
 * a match that cannot be jumped to, while the parent's merged report must be
 * searchable because that is the text on screen.
 */
export function buildDeepResearchMerge(
  messages: readonly DeepResearchMergeCandidate[],
): DeepResearchMergeModel {
  const mergedByParent: DeepResearchMergeModel["mergedByParent"] = new Map();
  const followupIndices = new Set<number>();
  for (let i = 0; i < messages.length; i++) {
    const msg = messages[i];
    if (msg.role !== "assistant" || msg.capability !== "deep_research")
      continue;
    const resultEv = msg.events?.find((e) => e.type === "result");
    const meta = resultEv?.metadata as Record<string, unknown> | undefined;
    if (!meta?.outline_preview) continue;
    const nextResearchAssistantIdx = messages
      .slice(i + 1)
      .findIndex(
        (m) => m.role === "assistant" && m.capability === "deep_research",
      );
    if (nextResearchAssistantIdx === -1) continue;
    const absoluteFollowupIdx = i + 1 + nextResearchAssistantIdx;
    const followup = messages[absoluteFollowupIdx];
    if (!isConfirmedResearchFollowup(followup.events)) continue;
    mergedByParent.set(i, {
      mergedEvents: [...(msg.events ?? []), ...(followup.events ?? [])],
      mergedContent: authoritativeResearchReport(
        followup.events,
        followup.content || msg.content,
      ),
    });
    followupIndices.add(absoluteFollowupIdx);
  }
  return { mergedByParent, followupIndices };
}
