"use client";

// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The knowledge points of one section on a course page.
 *
 * A point reads as one line: the same three-dot scale as the section and its name. The optional
 * “can do” sentence is a hint behind the ⓘ button, so the list itself stays quiet; the hint never
 * disables anything — the plan moves on.
 */

import { Info } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useAcademicMetadata } from "@/hooks/useAcademicMetadata";
import { AcademicMetadataRetry } from "@/components/AcademicMetadataRetry";

import { canDoText } from "@/lib/kp-can-do";
import type { MapKnowledgePoint, MapModule } from "@/lib/learning-api";
import Tooltip from "@/shared/ui/Tooltip";

import { knowledgePointLevel } from "./my-learning";
import { MasteryDots } from "./MasteryDots";

export function SectionKnowledgePoints({
  id,
  module,
  canDoOverlay,
}: {
  /** The list id the section's toggle owns through `aria-controls`. */
  id: string;
  module: Pick<MapModule, "knowledge_points">;
  canDoOverlay?: Readonly<Record<string, string>>;
}) {
  if (!module.knowledge_points.length) return null;
  return (
    <ul id={id} className="tm-outline-kps">
      {module.knowledge_points.map((point) => (
        <KnowledgePointRow key={point.id} point={point} canDoOverlay={canDoOverlay} />
      ))}
    </ul>
  );
}

function KnowledgePointRow({
  point,
  canDoOverlay,
}: {
  point: MapKnowledgePoint;
  canDoOverlay?: Readonly<Record<string, string>>;
}) {
  const { t } = useTranslation();
  const { data, failed } = useAcademicMetadata();
  const canDo = canDoText(point, canDoOverlay);
  const mastered = point.status === "mastered";
  return (
    <li className="tm-kp" data-mastered={mastered || undefined}>
      {failed ? (
        <AcademicMetadataRetry />
      ) : (
        <MasteryDots level={knowledgePointLevel(point, data?.mastery_thresholds)} labelled />
      )}
      <span className="tm-kp-name">{point.name}</span>
      {canDo ? (
        <Tooltip label={canDo} className="shrink-0">
          <button
            type="button"
            aria-label={t("What you can do: {{name}}", { name: point.name })}
            className="tm-kp-info"
          >
            <Info aria-hidden size={13} strokeWidth={1.8} />
          </button>
        </Tooltip>
      ) : null}
    </li>
  );
}
