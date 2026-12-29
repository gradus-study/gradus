"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  AlertTriangle,
  CheckCircle2,
  Clock3,
  Loader2,
  RefreshCw,
} from "lucide-react";
import { useAuthStatus } from "@/hooks/useAuthStatus";
import {
  getKnowledgeBaseVectorStatus,
  triggerKnowledgeBaseVectorRebuild,
  type KnowledgeBaseVectorReasonCode,
  type KnowledgeBaseVectorState,
  type KnowledgeBaseVectorStatus,
} from "@/features/knowledge/api/client";
import { formatKnowledgeTimestamp } from "@/lib/knowledge-helpers";

interface KnowledgeBaseVectorStatusPanelProps {
  kbName: string;
}

const STATE_TONE: Record<KnowledgeBaseVectorState, string> = {
  ready: "bg-success-surface text-success-foreground",
  missing: "bg-warning-surface text-warning-foreground",
  backfilling: "bg-info-surface text-info-foreground",
  loading: "bg-info-surface text-info-foreground",
  corrupt: "bg-destructive-surface text-destructive-surface-foreground",
  model_mismatch: "bg-warning-surface text-warning-foreground",
  error: "bg-destructive-surface text-destructive-surface-foreground",
  disabled: "bg-[var(--muted)] text-[var(--muted-foreground)]",
};

const TERMINAL_STATES = new Set<KnowledgeBaseVectorState>([
  "ready",
  "error",
  "corrupt",
  "missing",
  "disabled",
  "model_mismatch",
]);

export function formatClippedRatio(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value)
    ? `${(value * 100).toFixed(1)}%`
    : "—";
}

function renderStateIcon(state: KnowledgeBaseVectorState) {
  if (state === "ready") {
    return <CheckCircle2 className="h-3 w-3" aria-hidden="true" />;
  }
  if (state === "backfilling" || state === "loading") {
    return <Clock3 className="h-3 w-3" aria-hidden="true" />;
  }
  return <AlertTriangle className="h-3 w-3" aria-hidden="true" />;
}

export default function KnowledgeBaseVectorStatusPanel({
  kbName,
}: KnowledgeBaseVectorStatusPanelProps) {
  const { t } = useTranslation();
  const auth = useAuthStatus();
  const [status, setStatus] = useState<KnowledgeBaseVectorStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [rebuilding, setRebuilding] = useState(false);
  const [rebuildNotice, setRebuildNotice] = useState<string | null>(null);
  const [rebuildError, setRebuildError] = useState<string | null>(null);

  const loadIdRef = useRef(0);
  const rebuildIdRef = useRef(0);
  const isMountedRef = useRef(true);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  // Backend `require_admin` rejects with 403 when auth is disabled or role != admin.
  const canRebuild = auth.statusAvailable && auth.enabled && auth.isAdmin;

  const loadStatus = useCallback(
    async (options?: { clearNotice?: boolean }) => {
      const loadId = ++loadIdRef.current;
      setLoading(true);
      setLoadError(null);
      if (options?.clearNotice) {
        setRebuildNotice(null);
        setRebuildError(null);
      }
      try {
        const next = await getKnowledgeBaseVectorStatus(kbName);
        if (!isMountedRef.current || loadId !== loadIdRef.current) return;
        setStatus(next);
        if (next.operation_id === null && TERMINAL_STATES.has(next.vector_state)) {
          setRebuildNotice(null);
        }
      } catch {
        if (!isMountedRef.current || loadId !== loadIdRef.current) return;
        setLoadError(t("Unable to load vector index status."));
      } finally {
        if (isMountedRef.current && loadId === loadIdRef.current) {
          setLoading(false);
        }
      }
    },
    [kbName, t],
  );

  useEffect(() => {
    loadIdRef.current += 1;
    rebuildIdRef.current += 1;
    setStatus(null);
    setLoadError(null);
    setRebuildNotice(null);
    setRebuildError(null);
    setRebuilding(false);
    void loadStatus();
  }, [loadStatus]);

  const handleRebuild = async () => {
    if (!canRebuild || rebuilding) return;
    const rebuildId = ++rebuildIdRef.current;
    setRebuilding(true);
    setRebuildError(null);
    setRebuildNotice(null);
    try {
      const response = await triggerKnowledgeBaseVectorRebuild(kbName);
      if (!isMountedRef.current || rebuildId !== rebuildIdRef.current) return;
      setRebuildNotice(
        response.state === "running"
          ? t("Vector rebuild running.")
          : t("Vector rebuild queued."),
      );
      await loadStatus();
    } catch {
      if (!isMountedRef.current || rebuildId !== rebuildIdRef.current) return;
      setRebuildError(t("Unable to rebuild vector index."));
    } finally {
      if (isMountedRef.current && rebuildId === rebuildIdRef.current) {
        setRebuilding(false);
      }
    }
  };

  const stateLabel = (state: KnowledgeBaseVectorState): string => {
    switch (state) {
      case "ready":
        return t("Vector status ready");
      case "missing":
        return t("Vector status missing");
      case "backfilling":
        return t("Vector status backfilling");
      case "corrupt":
        return t("Vector status corrupt");
      case "model_mismatch":
        return t("Vector status model mismatch");
      case "error":
        return t("Vector status error");
      case "loading":
        return t("Vector status loading");
      case "disabled":
        return t("Vector status disabled");
    }
  };

  const reasonLabel = (code: KnowledgeBaseVectorReasonCode): string | null => {
    switch (code) {
      case "none":
        return null;
      case "vector_index_missing":
        return t("Vector index missing");
      case "vector_index_corrupt":
        return t("Vector index corrupt");
      case "vector_model_mismatch":
        return t("Vector model mismatch");
      case "vector_backfill_failed":
        return t("Vector backfill failed");
      case "service_loading":
        return t("Service loading");
    }
  };

  const formattedUpdated = status
    ? formatKnowledgeTimestamp(status.last_updated_at ?? undefined) || "—"
    : "—";
  const formattedClipped = status ? formatClippedRatio(status.clipped_ratio) : "—";
  const activeReason = status ? reasonLabel(status.reason_code) : null;
  const hasDocCounts =
    status !== null &&
    (status.vector_documents_complete > 0 ||
      status.vector_documents_backfilling > 0 ||
      status.vector_documents_disabled > 0);

  return (
    <section className="space-y-3 rounded-lg border border-[var(--border)] bg-[var(--background)] p-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="flex items-center gap-2">
            <span className="text-[12.5px] font-medium text-[var(--foreground)]">
              {t("Vector index")}
            </span>
            <span aria-live="polite" className="inline-flex items-center">
              {status && (
                <span
                  className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium ${STATE_TONE[status.vector_state]}`}
                >
                  {renderStateIcon(status.vector_state)}
                  {stateLabel(status.vector_state)}
                </span>
              )}
            </span>
          </div>
          <p className="mt-0.5 text-[11.5px] text-[var(--muted-foreground)]">
            {t("Semantic search index status for this knowledge base.")}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void loadStatus({ clearNotice: true })}
            disabled={loading}
            aria-label={t("Refresh status")}
            className="inline-flex items-center gap-1 rounded-md border border-[var(--border)] bg-[var(--background)] px-2 py-1 text-[12px] font-medium text-[var(--foreground)] transition-colors hover:bg-[var(--muted)] disabled:opacity-50"
          >
            <RefreshCw
              className={`h-3 w-3 ${loading ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
          </button>
          {canRebuild && (
            <button
              type="button"
              onClick={() => void handleRebuild()}
              disabled={rebuilding}
              className="inline-flex items-center gap-1.5 rounded-md border border-warning/40 bg-warning-surface px-2.5 py-1 text-[12px] font-medium text-warning-foreground transition-colors hover:bg-warning/15 disabled:opacity-50"
            >
              {rebuilding ? (
                <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
              ) : (
                <RefreshCw className="h-3 w-3" aria-hidden="true" />
              )}
              {rebuilding ? t("Rebuilding…") : t("Rebuild vector index")}
            </button>
          )}
        </div>
      </div>

      {loading && !status && (
        <p className="text-[11.5px] text-[var(--muted-foreground)]">
          {t("Loading…")}
        </p>
      )}

      {loadError && (
        <p
          role="alert"
          className="text-[11.5px] text-destructive-surface-foreground"
        >
          {loadError}
        </p>
      )}

      {status && (
        <dl className="grid gap-3 pt-1 sm:grid-cols-2">
          <div>
            <dt className="text-[10.5px] uppercase tracking-[0.14em] text-[var(--muted-foreground)]">
              {t("Last updated")}
            </dt>
            <dd className="mt-1 text-[12.5px] text-[var(--foreground)]">
              {formattedUpdated}
            </dd>
          </div>
          <div>
            <dt className="text-[10.5px] uppercase tracking-[0.14em] text-[var(--muted-foreground)]">
              {t("Clipped ratio")}
            </dt>
            <dd className="mt-1 text-[12.5px] text-[var(--foreground)]">
              {formattedClipped}
            </dd>
          </div>
          {activeReason && (
            <div className="sm:col-span-2">
              <dt className="text-[10.5px] uppercase tracking-[0.14em] text-[var(--muted-foreground)]">
                {t("Reason code")}
              </dt>
              <dd className="mt-1 text-[12.5px] text-[var(--foreground)]">
                {activeReason}
                <span className="ml-2 font-mono text-[10.5px] text-[var(--muted-foreground)]">
                  ({status.reason_code})
                </span>
              </dd>
            </div>
          )}
          {hasDocCounts && (
            <div className="sm:col-span-2">
              <dt className="text-[10.5px] uppercase tracking-[0.14em] text-[var(--muted-foreground)]">
                {t("Vector documents")}
              </dt>
              <dd className="mt-1 text-[12.5px] text-[var(--foreground)]">
                {t(
                  "{{complete}} complete · {{backfilling}} backfilling · {{disabled}} disabled",
                  {
                    complete: status.vector_documents_complete,
                    backfilling: status.vector_documents_backfilling,
                    disabled: status.vector_documents_disabled,
                  },
                )}
              </dd>
            </div>
          )}
        </dl>
      )}

      {rebuildNotice && (
        <p role="status" className="text-[11.5px] text-info-foreground">
          {rebuildNotice}
        </p>
      )}

      {rebuildError && (
        <p
          role="alert"
          className="text-[11.5px] text-destructive-surface-foreground"
        >
          {rebuildError}
        </p>
      )}
    </section>
  );
}
