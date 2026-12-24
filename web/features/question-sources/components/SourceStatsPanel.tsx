"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import type { ReactNode } from "react";
import { ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { SourceStats } from "@/lib/question-sources-api";
import { VERIFIABILITY_INFO, summaryCounts, verifiabilityCounts } from "@/lib/question-sources";

function Count({ label, value, note, attention }: { label: string; value: number; note?: string; attention?: boolean }) {
  return (
    <div className="rounded-xl border border-border bg-card px-4 py-3">
      <div className="text-sm text-muted-foreground">{label}</div>
      <div className={`mt-0.5 text-2xl font-semibold tabular-nums ${attention ? "text-warning" : "text-foreground"}`}>
        {value}
      </div>
      {note && <p className="mt-1 text-xs leading-5 text-muted-foreground">{note}</p>}
    </div>
  );
}

/** A section that starts collapsed; its title says what it is for. */
function Fold({ title, children, testId }: { title: string; children: ReactNode; testId: string }) {
  return (
    <details className="group rounded-xl border border-border bg-card" data-testid={testId}>
      <summary className="flex cursor-pointer list-none items-start gap-2 rounded-xl px-4 py-3 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
        <ChevronRight
          aria-hidden
          size={16}
          className="mt-0.5 shrink-0 text-muted-foreground transition-transform group-open:rotate-90 motion-reduce:transition-none"
        />
        <span className="min-w-0 text-sm font-medium text-foreground">{title}</span>
      </summary>
      <div className="border-t border-border px-4 py-2">{children}</div>
    </details>
  );
}

/**
 * A source's numbers, all counts: four summary figures first, then two folded sections for the
 * moments they are needed (checking an import chapter by chapter; seeing why some questions do not count).
 */
export function SourceStatsPanel({ stats }: { stats: SourceStats }) {
  const { t } = useTranslation();
  const c = summaryCounts(stats);
  const questions = (n: number) => t("{{n}} questions", { n });
  return (
    <div className="space-y-3" data-testid="source-stats">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Count
          label={t("Question count")}
          value={c.total}
          note={t("{{active}}/{{total}} questions available", { active: c.active, total: c.total })}
        />
        <Count label={t("Scorable")} value={c.scorable} />
        <Count label={t("Unverified")} value={c.unverified} />
        <Count
          label={t("Out of date")}
          value={c.stale}
          attention={c.stale > 0}
        />
      </div>

      <Fold
        testId="chapter-check"
        title={t("Check by chapter")}
      >
        <ul className="divide-y divide-border text-sm">
          {stats.chapters.map((ch) => (
            <li key={ch.chapter_key} className="flex items-center justify-between gap-3 py-2">
              <span className="min-w-0 break-words text-foreground">{ch.chapter_label || ch.chapter_key || t("(no chapter)")}</span>
              <span className="shrink-0 tabular-nums text-muted-foreground">{questions(ch.count)}</span>
            </li>
          ))}
        </ul>
      </Fold>

      <Fold
        testId="why-not-scored"
        title={t("Why some questions are not scored")}
      >
        <p className="py-2 text-sm text-muted-foreground">
          {t("Only questions checkable by program that have an official or verified solution are scored.")}
        </p>
        <ul className="divide-y divide-border text-sm">
          {verifiabilityCounts(stats).map(({ key, count }) => (
            <li key={key} className="flex items-start justify-between gap-3 py-2">
              <span className="min-w-0">
                <span className="block text-foreground">{t(VERIFIABILITY_INFO[key].label)}</span>
                <span className="block text-xs leading-5 text-muted-foreground">{t(VERIFIABILITY_INFO[key].hint)}</span>
              </span>
              <span className="shrink-0 tabular-nums text-muted-foreground">{questions(count)}</span>
            </li>
          ))}
        </ul>
      </Fold>
    </div>
  );
}
