"use client";

// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * A draft section's knowledge points, one level under the section row.
 *
 * Each point is one bulleted line. When the API or the build-time demo bridge carries the
 * “can do” sentence, an ⓘ at the row's end opens it. A version mark extends to this level as the
 * same 3px stripe the section uses, plus visually hidden words.
 */

import { Info } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { DraftKnowledgePointChange } from "@/lib/course-draft-history";
import { canDoText } from "@/lib/kp-can-do";
import Tooltip from "@/shared/ui/Tooltip";

import { KNOWLEDGE_POINT_MARK_SR, MARK_STRIPE } from "./draft-marks";

export interface DraftKnowledgePoint {
  id: string;
  name: string;
  can_do?: string;
}

export function CourseDraftKpList({
  id,
  points,
  marks,
  canDoOverlay,
}: {
  /** The list id the section's toggle owns through `aria-controls`. */
  id: string;
  points: readonly DraftKnowledgePoint[];
  marks?: ReadonlyMap<string, DraftKnowledgePointChange>;
  canDoOverlay?: Readonly<Record<string, string>>;
}) {
  const { t } = useTranslation();
  if (!points.length) return null;
  return (
    <ul id={id} className="mb-1 ml-10 mr-1.5 space-y-0.5 bg-[var(--background)]">
      {points.map((point, index) => {
        const mark = marks?.get(point.id);
        const canDo = canDoText(point, canDoOverlay);
        return (
          <li
            key={point.id || `point-${index}`}
            className="relative flex min-h-7 items-center gap-2 rounded-md py-1 pl-2 pr-1"
          >
            {mark ? (
              <span
                aria-hidden
                className={`draft-mark-stripe absolute bottom-1 left-0 top-1 w-[3px] rounded-full ${MARK_STRIPE[mark.kind]}`}
              />
            ) : null}
            <span aria-hidden className="shrink-0 text-[12px] text-[var(--muted-foreground)]">
              ·
            </span>
            <span className="min-w-0 flex-1 truncate text-[12.5px] leading-5 text-[var(--foreground)]">
              {point.name}
            </span>
            {canDo ? (
              <Tooltip label={canDo} className="shrink-0">
                <button
                  type="button"
                  aria-label={t("What you can do: {{name}}", { name: point.name })}
                  className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-[var(--muted-foreground)] hover:bg-[var(--accent)] hover:text-[var(--foreground)]"
                >
                  <Info aria-hidden className="h-3.5 w-3.5" strokeWidth={1.8} />
                </button>
              </Tooltip>
            ) : null}
            {mark ? <span className="sr-only">{t(KNOWLEDGE_POINT_MARK_SR[mark.kind])}</span> : null}
          </li>
        );
      })}
    </ul>
  );
}
