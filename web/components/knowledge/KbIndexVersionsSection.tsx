"use client";
// Modified by the Gradus project, 2026.

import Tooltip from "@/shared/ui/Tooltip";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Layers,
  Loader2,
  RefreshCw,
  Star,
} from "lucide-react";
import {
  formatKnowledgeTimestamp,
  kbCanReindex,
  kbNeedsReindex,
  kbProvider,
  kbProviderMissing,
  providerUsesEmbeddingMetadata,
  resolveKbStatus,
  type IndexVersion,
  type KnowledgeBase,
} from "@/lib/knowledge-helpers";
import type { TaskState } from "@/hooks/useKnowledgeProgress";
import KbIndexFailureBanner from "./KbIndexFailureBanner";

interface KbIndexVersionsSectionProps {
  kb: KnowledgeBase;
  task?: TaskState;
  onReindex: () => Promise<void>;
}

export default function KbIndexVersionsSection({
  kb,
  task,
  onReindex,
}: KbIndexVersionsSectionProps) {
  const { t } = useTranslation();
  const [submitting, setSubmitting] = useState(false);
  const provider = kbProvider(kb);
  const missingProvider = kbProviderMissing(kb);
  const modelIndependentProvider = !providerUsesEmbeddingMetadata(provider);
  const versions = kb.statistics?.index_versions ?? [];
  const activeSig = modelIndependentProvider
    ? null
    : (kb.statistics?.active_signature ?? null);
  const needsReindex = kbNeedsReindex(kb);
  const isError = resolveKbStatus(kb) === "error";
  const mismatch = Boolean(kb.metadata?.embedding_mismatch);
  const isReindexingHere =
    (task?.kind === "reindex" || task?.kind === "retry") && task.executing;
  const lastIndexed = formatKnowledgeTimestamp(kb.metadata?.last_indexed_at);
  const lastIndexedCount = kb.metadata?.last_indexed_count;

  const handleReindex = async () => {
    setSubmitting(true);
    try {
      await onReindex();
    } finally {
      setSubmitting(false);
    }
  };

  const showReindexCta = !missingProvider && kbCanReindex(kb);

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <Layers className="h-3.5 w-3.5 text-[var(--muted-foreground)]" />
          <div>
            <div className="text-[12.5px] font-medium text-[var(--foreground)]">
              {t("Index versions")}
              <span className="ml-2 rounded-full bg-[var(--muted)] px-1.5 py-0.5 text-[10px] font-normal text-[var(--muted-foreground)]">
                {versions.length}
              </span>
            </div>
            <p className="text-[11px] text-[var(--muted-foreground)]">
              {t(
                modelIndependentProvider
                  ? "Index versions preserve rebuild history."
                  : "Each embedding configuration gets its own stored vector index.",
              )}
            </p>
          </div>
        </div>

        {showReindexCta && (
          <Tooltip label={
              isError
                ? t(
                    "Retry indexing from the documents already stored in this knowledge base.",
                  )
                : t(
                    modelIndependentProvider
                      ? "Rebuild this knowledge base. Existing index versions are preserved."
                      : "Choose an embedding model to rebuild this knowledge base. Existing index versions are preserved.",
                  )
            } side="top">
            <button
              type="button"
              onClick={handleReindex}
              disabled={submitting || isReindexingHere}
              className={`inline-flex shrink-0 items-center gap-1.5 rounded-md border px-2.5 py-1 text-[12px] font-medium transition-colors disabled:opacity-50 ${
                isError
                  ? "border-destructive/30 bg-destructive-surface text-destructive-surface-foreground hover:bg-destructive/15"
                  : "border-warning/40 bg-warning-surface text-warning-foreground hover:bg-warning/15"
              }`}
            >
              {submitting || isReindexingHere ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <RefreshCw className="h-3 w-3" />
              )}
              {isReindexingHere
                ? isError
                  ? t("Retrying…")
                  : t("Re-indexing…")
                : isError
                  ? t("Retry indexing")
                  : t("Re-index")}
            </button>
          </Tooltip>
        )}
      </div>

      {missingProvider && (
        <div
          role="alert"
          className="rounded-lg border border-destructive/30 bg-destructive-surface px-3 py-2 text-[12px] text-destructive-surface-foreground"
        >
          {t("Missing retrieval engine")}
        </div>
      )}
      {isError && <KbIndexFailureBanner kb={kb} />}
      {kb.metadata?.embedding_status === "missing" && (
        <p
          role="alert"
          className="rounded-lg border border-warning/40 p-3 text-xs text-warning-foreground"
        >
          {t(
            "The bound embedding model was deleted. Your documents and indexes are preserved. Select another model to re-index this knowledge base.",
          )}
        </p>
      )}
      {kb.metadata?.embedding_status === "unconfigured" && (
        <p
          role="alert"
          className="rounded-lg border border-warning/40 p-3 text-xs text-warning-foreground"
        >
          {t(
            "The bound embedding model is not configured. Check its provider settings.",
          )}
        </p>
      )}

      {!modelIndependentProvider &&
        !isError &&
        (needsReindex || mismatch) && (
          <div className="rounded-lg border border-warning/30 bg-warning-surface px-3 py-2 text-[12px] text-warning-foreground">
            {t(
              "The active embedding configuration doesn't match any ready index version. Re-index to rebuild against the current embedding model.",
            )}
          </div>
        )}

      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-[var(--border)] bg-[var(--muted)]/30 px-3 py-2 text-[11.5px] text-[var(--muted-foreground)]">
        <Clock className="h-3.5 w-3.5 shrink-0" />
        <span>
          {t("Last indexed")}:{" "}
          <span className="font-medium text-[var(--foreground)]">
            {lastIndexed || t("Not recorded yet")}
          </span>
        </span>
        {typeof lastIndexedCount === "number" && (
          <span>
            ·{" "}
            {t(
              lastIndexedCount === 1
                ? "{{count}} indexed doc"
                : "{{count}} indexed docs",
              {
                count: lastIndexedCount,
              },
            )}
          </span>
        )}
      </div>

      {versions.length > 0 ? (
        <ul className="divide-y divide-[var(--border)] rounded-lg border border-[var(--border)] bg-[var(--background)]">
          {versions.map((version) => (
            <IndexVersionRow
              key={
                version.version ??
                version.signature ??
                `${version.model}-${version.dimension}-${version.created_at}`
              }
              version={version}
              activeSignature={activeSig}
            />
          ))}
        </ul>
      ) : (
        <div className="rounded-lg border border-dashed border-[var(--border)] px-4 py-6 text-center text-[12px] text-[var(--muted-foreground)]">
          {t("No index versions yet.")}
        </div>
      )}

    </div>
  );
}

function IndexVersionRow({
  version,
  activeSignature,
}: {
  version: IndexVersion;
  activeSignature: string | null;
}) {
  const { t } = useTranslation();
  const matchesActive =
    !!version.signature && version.signature === activeSignature;
  const isActive = matchesActive && version.ready === true;
  const isPhantom = matchesActive && version.ready !== true;
  const isLegacy = !!version.legacy;

  const title =
    version.version || (isLegacy ? t("Legacy index") : t("Unknown"));

  const created = formatKnowledgeTimestamp(version.created_at);
  const statusHint = isActive
    ? t("Active version")
    : isPhantom
      ? t("Stale (matches active config but storage is empty)")
      : isLegacy
        ? t("Legacy index format")
        : t("Inactive version");

  return (
    <li className="flex items-center gap-3 px-3 py-2.5">
      <Tooltip label={statusHint} side="top">
        <div
          role="img"
          aria-label={statusHint}
          tabIndex={0}
          className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-md ${
            isActive
              ? "bg-success-surface text-success-foreground"
              : isPhantom
                ? "bg-warning-surface text-warning-foreground"
                : "bg-[var(--muted)] text-[var(--muted-foreground)]"
          }`}
        >
          {isActive ? (
            <Star className="h-3.5 w-3.5" fill="currentColor" />
          ) : isPhantom ? (
            <AlertTriangle className="h-3.5 w-3.5" />
          ) : isLegacy ? (
            <Clock className="h-3.5 w-3.5" />
          ) : (
            <CheckCircle2 className="h-3.5 w-3.5" />
          )}
        </div>
      </Tooltip>

      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span
            className={`truncate text-[12.5px] font-medium ${
              isPhantom
                ? "text-warning-foreground line-through decoration-warning/70"
                : "text-[var(--foreground)]"
            }`}
          >
            {title}
          </span>
          {isActive && (
            <span className="rounded-full bg-success-surface px-1.5 py-0.5 text-[10px] font-medium text-success-foreground">
              {t("Active")}
            </span>
          )}
          {isPhantom && (
            <span className="rounded-full bg-warning-surface px-1.5 py-0.5 text-[10px] font-medium text-warning-foreground">
              {t("Stale")}
            </span>
          )}
          {isLegacy && !isActive && (
            <span className="rounded-full bg-[var(--muted)] px-1.5 py-0.5 text-[10px] text-[var(--muted-foreground)]">
              {t("Legacy")}
            </span>
          )}
        </div>
        <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10.5px] text-[var(--muted-foreground)]">
          {typeof version.dimension === "number" && (
            <span>
              {version.dimension}
              {t("d")}
            </span>
          )}
          {version.binding && <span>{version.binding}</span>}
          {created && <span>{created}</span>}
          {version.signature && (
            <span className="font-mono">{version.signature.slice(0, 10)}</span>
          )}
          {version.failure_summary && (
            <span className="text-destructive-surface-foreground">
              {version.failure_summary}
            </span>
          )}
        </div>
      </div>
    </li>
  );
}
