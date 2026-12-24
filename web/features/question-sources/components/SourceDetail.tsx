"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowLeft, FileQuestion, Pencil } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/shared/ui/Button";
import { EmptyState } from "@/shared/ui/EmptyState";
import { InlineAlert } from "@/shared/ui/InlineAlert";
import { getSourceStats, type QuestionSource, type SourceStats } from "@/lib/question-sources-api";
import { KIND_LABEL, bookName } from "@/lib/question-sources";
import { EnableSwitch } from "./EnableSwitch";
import { ItemPreview } from "./ItemPreview";
import { SourceStatsPanel } from "./SourceStatsPanel";

export const OVERVIEW_HREF = "/admin/question-sources";

export function BackToSources() {
  const { t } = useTranslation();
  return (
    <Link
      href={OVERVIEW_HREF}
      className="mb-4 inline-flex items-center gap-1.5 rounded-md text-sm text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
    >
      <ArrowLeft aria-hidden size={16} />
      {t("Back to all sources")}
    </Link>
  );
}

/** One source: what it is, whether students get it, its numbers, and its questions. */
export function SourceDetail({
  source,
  busy,
  onToggleEnabled,
  onEdit,
}: {
  source: QuestionSource;
  busy: boolean;
  onToggleEnabled: () => void;
  onEdit: () => void;
}) {
  const { t } = useTranslation();
  const [stats, setStats] = useState<SourceStats | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    getSourceStats(source.source_id)
      .then((s) => {
        if (cancelled) return;
        setStats(s);
        setError("");
      })
      .catch((e) => !cancelled && setError(e instanceof Error ? e.message : t("Failed to load statistics")));
    return () => {
      cancelled = true;
    };
  }, [source.source_id, source.item_count, attempt, t]);

  const edition = /^\d+$/.test(source.edition.trim()) ? t("Edition {{n}}", { n: source.edition.trim() }) : source.edition;
  // A source registered under a kind this build no longer knows still reads: show the stored kind as its label.
  const facts = [t(KIND_LABEL[source.kind] ?? source.kind), edition, bookName(source)].filter(Boolean).join(" · ");

  return (
    <div data-testid="source-detail">
      <BackToSources />
      <header className="mb-6 flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <h1 className="break-words font-sans text-xl font-semibold text-foreground">{source.name}</h1>
          <p className="mt-0.5 break-words text-sm text-muted-foreground">{facts}</p>
          {source.solution_document_key && (
            <p className="break-words text-sm text-muted-foreground">
              {t("Answers in {{book}}", { book: bookName({ document_key: source.solution_document_key }) })}
            </p>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-4">
          <EnableSwitch enabled={source.enabled} busy={busy} onToggle={onToggleEnabled} />
          <Button variant="secondary" size="sm" icon={<Pencil aria-hidden size={14} />} onClick={onEdit}>
            {t("Edit source")}
          </Button>
        </div>
      </header>

      {error ? (
        <InlineAlert
          tone="danger"
          action={
            <Button
              variant="secondary"
              size="sm"
              onClick={() => {
                setError("");
                setAttempt((n) => n + 1);
              }}
            >
              {t("Retry")}
            </Button>
          }
        >
          {error}
        </InlineAlert>
      ) : !stats ? (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4" aria-hidden>
          {[0, 1, 2, 3].map((i) => (
            <div key={i} className="h-28 animate-pulse rounded-xl bg-muted motion-reduce:animate-none" />
          ))}
        </div>
      ) : stats.total === 0 ? (
        <div className="rounded-xl border border-border bg-card">
          <EmptyState
            icon={<FileQuestion aria-hidden size={20} />}
            title={t("No questions yet")}
            description={t("Once import is available, imported questions appear here.")}
          />
        </div>
      ) : (
        <div className="space-y-8">
          <SourceStatsPanel stats={stats} />
          <ItemPreview sourceId={source.source_id} mode={source.display_mode} stats={stats} />
        </div>
      )}
    </div>
  );
}
