// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/deep-research-report.ts.
import { isSyntheticUserMessage } from "./message-content";
import type { StreamEvent } from "./protocol";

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
  if (!done) {
    // The page takes note of the end of a turn without keeping the event, which is only there when
    // the conversation is read again. The report itself comes last.
    if (isStructurallyCompleteResearchReport(authoritativeResearchReport(events, ""))) return "done";
    const isOver = events?.some((event) =>
      event.type === "error" && Boolean(eventMetadata(event).turn_terminal));
    return isOver ? "failed" : "researching";
  }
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

/** What the first of the two turns of a research proposes to look into. */
export interface ResearchOutline {
  topic: string;
  sub_topics: { title: string; overview: string }[];
  research_config: Record<string, unknown> | null;
}

export function researchOutlineOf({ capability, events }: {
  capability?: string; events?: StreamEvent[];
}): ResearchOutline | null {
  if (capability !== "deep_research") return null;
  const meta = events?.find(({ type }) => type === "result")?.metadata;
  if (!meta?.outline_preview) return null;
  return {
    sub_topics: (meta.sub_topics ?? []) as ResearchOutline["sub_topics"],
    topic: String(meta.topic ?? ""),
    research_config: (meta.research_config ?? null) as ResearchOutline["research_config"],
  };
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

/** The outlines that have been confirmed, each with the places of its reports. The last one counts:
 *  those before it failed, and were tried again from the outline. A confirmation asks no question,
 *  so what follows an outline without one is its report from the start on. */
export function researchReports(
  messages: readonly DeepResearchMergeCandidate[],
): Map<number, number[]> {
  const reports = new Map<number, number[]>();
  let outline = -1;
  let isAsked = false;
  messages.forEach((message, index) => {
    if (message.role === "user" && !isSyntheticUserMessage(message)) isAsked = true;
    if (message.role !== "assistant") return;
    if (researchOutlineOf(message)) {
      outline = index;
      isAsked = false;
    } else if (outline !== -1 && message.capability === "deep_research" &&
      (!isAsked || isConfirmedResearchFollowup(message.events))) {
      reports.set(outline, [...(reports.get(outline) ?? []), index]);
    }
  });
  return reports;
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
  for (const [index, reportIndices] of researchReports(messages)) {
    const msg = messages[index];
    const followup = messages[reportIndices.at(-1)!];
    mergedByParent.set(index, {
      mergedEvents: [...(msg.events ?? []), ...(followup.events ?? [])],
      mergedContent: authoritativeResearchReport(followup.events, followup.content),
    });
    reportIndices.forEach((reportIndex) => followupIndices.add(reportIndex));
  }
  return { mergedByParent, followupIndices };
}
