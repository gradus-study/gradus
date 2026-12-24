// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The draft page's change marks. A mark is a 3px stripe at the row's start
 * and the words for it live in visually hidden text; the knowledge-point list uses its own, more
 * precise words so a screen reader does not hear “added section” inside a section it already entered.
 */
import type { DraftMark } from "@/lib/course-draft-history";

export const MARK_STRIPE: Record<DraftMark, string> = {
  add: "bg-[var(--success)]",
  chg: "bg-[var(--warning)]",
  over: "bg-[var(--warning)]",
};

export const MARK_SR: Record<DraftMark, string> = {
  add: "Added section",
  chg: "AI changed",
  over: "AI changed",
};

export const KNOWLEDGE_POINT_MARK_SR: Record<DraftMark, string> = {
  add: "Added knowledge point",
  chg: "AI changed knowledge point",
  over: "AI replaced this knowledge point",
};
