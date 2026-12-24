"use client";

// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * A three-dot mastery scale (0–3). The course page uses it for a section and for each
 * knowledge point inside that section; the form carries the state, so the dots stay readable in
 * every palette.
 */

import { useTranslation } from "react-i18next";

export function MasteryDots({ level, labelled = false }: { level: number | null; labelled?: boolean }) {
  const { t } = useTranslation();
  if (level === null) return <span className="tm-mdots" aria-label={t("N/A")}>—</span>;
  return (
    <span
      className="tm-mdots"
      {...(labelled
        ? { role: "img", "aria-label": t("shell.course.mastery", { level }) }
        : { "aria-hidden": true })}
    >
      {[0, 1, 2].map((index) => (
        <i key={index} data-on={index < level || undefined} />
      ))}
    </span>
  );
}
