"use client";
// Modified by the Gradus project, 2026.

import { useTranslation } from "react-i18next";
import { useEffect, useState } from "react";
import { ArrowRight, Star, Trash2 } from "lucide-react";
import { knowledgeBaseRef } from "@/lib/knowledge-helpers";
import { useAuthStatus } from "@/hooks/useAuthStatus";
import {
  getKbStudentVisibility,
  setKbStudentVisibility,
} from "@/features/knowledge/api/client";
import { cn } from "@/shared/ui/styles";
import {
  listWorkspaces,
  previewKnowledgeMove,
  type ChatWorkspaceRegistration,
  type KnowledgeMovePreview,
} from "@/lib/workspaces-api";
import {
  formatKnowledgeTimestamp,
  isDefaultShareableKb,
  isMarginNoteKb,
  kbProvider,
  kbProviderMissing,
  providerUsesEmbeddingMetadata,
  type KnowledgeBase,
} from "@/lib/knowledge-helpers";
import KnowledgeBaseVectorStatusPanel from "./KnowledgeBaseVectorStatusPanel";

interface KbSettingsSectionProps {
  kb: KnowledgeBase;
  onSetDefault: () => Promise<void>;
  onDelete: () => Promise<void>;
  onMove?: (targetWorkspaceId: string) => Promise<void>;
}

export default function KbSettingsSection({
  kb,
  onSetDefault,
  onDelete,
  onMove,
}: KbSettingsSectionProps) {
  const { t } = useTranslation();
  const [workspaces, setWorkspaces] = useState<ChatWorkspaceRegistration[]>([]);
  const [targetWorkspaceId, setTargetWorkspaceId] = useState("");
  const [movePreview, setMovePreview] = useState<KnowledgeMovePreview | null>(null);
  const [moveBusy, setMoveBusy] = useState(false);
  const [moveError, setMoveError] = useState<string | null>(null);
  const auth = useAuthStatus();
  // The flag only governs the shared-by-default read set, so the switch is an
  // admin affordance on admin (shared) libraries — never on a student's own KB
  // or on a read-only shared library a student is merely reading. Connected /
  // pointer and subagent kinds are never default-shared, so the switch would
  // have no effect on them and stays hidden (matches DefaultSharedLibraries).
  const canManageStudents =
    auth.statusAvailable &&
    (!auth.enabled || auth.isAdmin) &&
    kb.source === "admin" &&
    isDefaultShareableKb(kb);
  const [studentVisible, setStudentVisible] = useState<boolean | null>(null);
  const [visibilityBusy, setVisibilityBusy] = useState(false);
  const [visibilityError, setVisibilityError] = useState<string | null>(null);
  const sourceId = knowledgeBaseRef(kb);
  const sourceWorkspaceId = sourceId.startsWith("account:kb:")
    ? ""
    : sourceId.startsWith("workspace:")
      ? sourceId.slice("workspace:".length).split(":kb:")[0]
      : null;

  useEffect(() => {
    void listWorkspaces().then(setWorkspaces).catch(() => setWorkspaces([]));
  }, []);

  useEffect(() => {
    if (!canManageStudents) return;
    let alive = true;
    getKbStudentVisibility(kb.name)
      .then((value) => {
        if (alive) setStudentVisible(value);
      })
      .catch(() => {
        if (alive) setStudentVisible(true);
      });
    return () => {
      alive = false;
    };
  }, [canManageStudents, kb.name]);

  const toggleStudentVisibility = async () => {
    if (studentVisible === null) return;
    setVisibilityBusy(true);
    setVisibilityError(null);
    try {
      setStudentVisible(await setKbStudentVisibility(kb.name, !studentVisible));
    } catch (error) {
      setVisibilityError(error instanceof Error ? error.message : String(error));
    } finally {
      setVisibilityBusy(false);
    }
  };

  const reviewMove = async () => {
    setMoveBusy(true);
    setMoveError(null);
    try {
      setMovePreview(await previewKnowledgeMove(sourceId, targetWorkspaceId));
    } catch (error) {
      setMoveError(error instanceof Error ? error.message : String(error));
    } finally {
      setMoveBusy(false);
    }
  };

  const commitMove = async () => {
    setMoveBusy(true);
    setMoveError(null);
    try {
      await onMove?.(targetWorkspaceId);
    } catch (error) {
      setMoveError(error instanceof Error ? error.message : String(error));
    } finally {
      setMoveBusy(false);
    }
  };
  const meta = kb.metadata || {};
  // A MarginNote library runs no engine and no embedding, and its `path` is
  // a name rather than a folder that exists — reporting the ordinary fields
  // described a pipeline and a directory it never has.
  const isMarginNote = isMarginNoteKb(kb);
  const resolvedProvider = kbProvider(kb);
  const providerLabel = isMarginNote ? t("MarginNote 4") : resolvedProvider;
  const modelIndependentProvider =
    isMarginNote || !providerUsesEmbeddingMetadata(resolvedProvider);
  const embeddingLabel = meta.embedding_model
    ? typeof meta.embedding_dim === "number"
      ? `${meta.embedding_model} · ${meta.embedding_dim}${t("d")}`
      : meta.embedding_model
    : t("Default embedding");
  const created = formatKnowledgeTimestamp(meta.created_at);
  const updated = formatKnowledgeTimestamp(meta.last_updated);
  const lastIndexed = formatKnowledgeTimestamp(meta.last_indexed_at);

  return (
    <div className="space-y-6">
      <section className="space-y-3">
        <div>
          <div className="text-[13px] font-medium text-[var(--foreground)]">
            {t("Overview")}
          </div>
          <p className="mt-0.5 text-[11.5px] text-[var(--muted-foreground)]">
            {t("Read-only metadata. Use the actions below to manage this KB.")}
          </p>
        </div>

        <dl className="grid gap-3 rounded-lg border border-[var(--border)] bg-[var(--background)] p-3 sm:grid-cols-2">
          <Field label={t("RAG provider")}>
            {providerLabel ?? (kbProviderMissing(kb) ? (
              <span
                role="alert"
                className="text-destructive-surface-foreground"
              >
                {t("Missing retrieval engine")}
              </span>
            ) : "—")}
          </Field>
          {!modelIndependentProvider && (
            <Field label={t("Embedding")}>{embeddingLabel}</Field>
          )}
          <Field label={t("Created")}>{created || "—"}</Field>
          <Field label={t("Updated")}>{updated || "—"}</Field>
          {!isMarginNote && (
            <Field label={t("Last indexed")}>{lastIndexed || "—"}</Field>
          )}
          {!isMarginNote && kb.path && (
            <Field label={t("On-disk path")} className="sm:col-span-2">
              <span className="font-mono text-[10.5px] text-[var(--muted-foreground)]">
                {kb.path}
              </span>
            </Field>
          )}
        </dl>
      </section>

      {!isMarginNote && kb.metadata?.type !== "kiwix" && (
        <KnowledgeBaseVectorStatusPanel kbName={kb.name} />
      )}

      {/* The default is stored with its library, so only the owner sets one. */}
      {(kb.is_default || (!kb.read_only && !kb.assigned)) && (
        <section className="space-y-3 rounded-lg border border-[var(--border)] bg-[var(--background)] p-3">
          <div>
            <div className="text-[12.5px] font-medium text-[var(--foreground)]">
              {t("Default knowledge base")}
            </div>
            <p className="mt-0.5 text-[11.5px] text-[var(--muted-foreground)]">
              {t("The default KB is selected automatically in chat.")}
            </p>
          </div>
          {kb.is_default ? (
            <span className="inline-flex items-center gap-1.5 rounded-md bg-warning-surface px-2.5 py-1 text-[12px] font-medium text-warning-foreground">
              <Star className="h-3 w-3" fill="currentColor" />
              {t("Currently default")}
            </span>
          ) : (
            <button
              type="button"
              onClick={() => void onSetDefault()}
              className="inline-flex items-center gap-1.5 rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1 text-[12px] font-medium text-[var(--foreground)] transition-colors hover:bg-[var(--muted)]"
            >
              <Star className="h-3 w-3" />
              {t("Set as default")}
            </button>
          )}
        </section>
      )}

      {canManageStudents && (
        <section className="space-y-3 rounded-lg border border-[var(--border)] bg-[var(--background)] p-3">
          <div className="flex items-start justify-between gap-3">
            <div>
              <div className="text-[12.5px] font-medium text-[var(--foreground)]">
                {t("Visible to students")}
              </div>
              <p className="mt-0.5 text-[11.5px] text-[var(--muted-foreground)]">
                {t(
                  "Students can read this shared library by default. Turn off to hide it unless explicitly assigned.",
                )}
              </p>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={studentVisible === true}
              aria-label={t("Visible to students")}
              disabled={visibilityBusy || studentVisible === null}
              onClick={() => void toggleStudentVisibility()}
              className={cn(
                "relative inline-flex h-6 w-11 shrink-0 items-center rounded-full p-0.5 transition-colors",
                "focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background",
                "disabled:cursor-wait disabled:opacity-50",
                studentVisible ? "bg-primary" : "bg-muted ring-1 ring-inset ring-border",
              )}
            >
              <span
                aria-hidden
                className={cn(
                  "inline-block h-5 w-5 rounded-full shadow-sm transition-transform motion-reduce:transition-none",
                  studentVisible
                    ? "translate-x-5 bg-primary-foreground"
                    : "translate-x-0 bg-muted-foreground",
                )}
              />
            </button>
          </div>
          {visibilityError && (
            <p role="alert" className="text-[11.5px] text-destructive-surface-foreground">
              {visibilityError}
            </p>
          )}
        </section>
      )}

      {!kb.read_only && onMove && sourceWorkspaceId !== null && (
        <section className="space-y-3 rounded-lg border border-[var(--border)] bg-[var(--background)] p-3">
          <div>
            <div className="text-[12.5px] font-medium text-[var(--foreground)]">
              {t("Move knowledge base")}
            </div>
            <p className="mt-0.5 text-[11.5px] text-[var(--muted-foreground)]">
              {t("Move this knowledge base with its documents, settings, and indexes. Existing workspace assignments are updated.")}
            </p>
          </div>
          <select
            value={targetWorkspaceId}
            onChange={(event) => {
              setTargetWorkspaceId(event.target.value);
              setMovePreview(null);
            }}
            disabled={moveBusy}
            className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-[12px]"
          >
            <option value="" disabled={sourceWorkspaceId === ""}>{t("Account library")}</option>
            {workspaces
              .filter((row) => row.kind === "workspace" && !row.archived && row.status === "ready" && row.workspace_id !== sourceWorkspaceId)
              .map((row) => (
                <option key={row.workspace_id} value={row.workspace_id}>{row.display_name}</option>
              ))}
          </select>
          <button
            type="button"
            disabled={moveBusy || targetWorkspaceId === sourceWorkspaceId}
            onClick={() => void reviewMove()}
            className="rounded-md border border-[var(--border)] px-2.5 py-1 text-[12px] disabled:opacity-50"
          >
            {t("Review move")}
          </button>
          {movePreview && (
            <div className="space-y-2 text-[11.5px] text-[var(--muted-foreground)]">
              <p>{t("{{count}} files · {{bytes}} bytes", { count: movePreview.files, bytes: movePreview.bytes })}</p>
              {movePreview.assignments.length > 0 && (
                <p>{t("Assignments updated: {{names}}", { names: movePreview.assignments.map((row) => row.display_name).join(", ") })}</p>
              )}
              {movePreview.blockers.map((blocker) => (
                <p key={blocker} role="alert" className="text-destructive-surface-foreground">{blocker}</p>
              ))}
              {movePreview.blockers.length === 0 && (
                <button
                  type="button"
                  disabled={moveBusy}
                  onClick={() => void commitMove()}
                  className="inline-flex items-center gap-1 rounded-md bg-[var(--primary)] px-2.5 py-1 text-[var(--primary-foreground)] disabled:opacity-50"
                >
                  <ArrowRight className="h-3 w-3" />
                  {t("Move knowledge base")}
                </button>
              )}
            </div>
          )}
          {moveError && <p role="alert" className="text-[11.5px] text-destructive-surface-foreground">{moveError}</p>}
        </section>
      )}

      {!kb.read_only && (!kb.assigned || auth.isAdmin) && (
        <section className="space-y-3 rounded-lg border border-destructive/30 bg-destructive-surface p-3">
          <div>
            <div className="text-[12.5px] font-medium text-destructive-surface-foreground">
              {t("Danger zone")}
            </div>
            <p className="mt-0.5 text-[11.5px] text-destructive-surface-foreground">
              {isMarginNote
                ? t(
                    "Deleting this library removes its synced objects and unpairs every device. Nothing in MarginNote 4 itself is touched.",
                  )
                : t(
                    "Deleting a knowledge base permanently removes its raw documents and index versions.",
                  )}
            </p>
          </div>
          <button
            type="button"
            onClick={() => void onDelete()}
            className="inline-flex items-center gap-1.5 rounded-md border border-destructive/40 bg-destructive-surface px-2.5 py-1 text-[12px] font-medium text-destructive-surface-foreground transition-colors hover:bg-destructive/15"
          >
            <Trash2 className="h-3 w-3" />
            {t("Delete knowledge base")}
          </button>
        </section>
      )}
    </div>
  );
}

function Field({
  label,
  children,
  className = "",
}: {
  label: string;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={className}>
      <dt className="text-[10.5px] uppercase tracking-[0.14em] text-[var(--muted-foreground)]">
        {label}
      </dt>
      <dd className="mt-1 text-[12.5px] text-[var(--foreground)]">
        {children}
      </dd>
    </div>
  );
}
