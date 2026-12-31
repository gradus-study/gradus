// Modified by the Gradus project, 2026.
"use client";

import Tooltip from "@/shared/ui/Tooltip";
import type { EmbeddingModelSelection } from "@/features/knowledge/model/types";

import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  AlertTriangle,
  Check,
  ChevronRight,
  Database,
  FolderSearch,
  Link2,
  Loader2,
  Plus,
} from "lucide-react";
import Modal from "@/components/common/Modal";
import {
  probeLinkedFolder,
  type KnowledgeUploadPolicy,
  type LinkedFolderProbe,
  type RagProviderSummary,
} from "@/features/knowledge/api/catalog";
import {
  uploadPolicyForProvider,
  validateFiles,
} from "@/lib/knowledge-helpers";
import { forbiddenKbNameChars, isValidKbName } from "@/lib/kb-name";
import { activeWorkspaceId } from "@/lib/workspace-scope";
import FileDropZone from "./FileDropZone";
import KnowledgeEngineIcon from "./KnowledgeEngineIcon";

const EXAMPLE_INDEX_PATH = "/Users/you/knowledge_bases/my-kb";

type Mode = "new" | "link";

interface CreateKbModalProps {
  isOpen: boolean;
  onClose: () => void;
  providers: RagProviderSummary[];
  uploadPolicy: KnowledgeUploadPolicy;
  onCreate: (params: {
    name: string;
    provider: string;
    files: File[];
    storageWorkspaceId?: string;
    embeddingModel?: EmbeddingModelSelection;
  }) => Promise<void>;
  /** Link a pre-built engine index folder in place (no copy, no re-index). */
  onConnectLinkedFolder: (params: {
    name: string;
    folderPath: string;
    provider: string;
  }) => Promise<void>;
  /** Open the RAG pipeline settings (to add a missing API key). */
  onConfigureProvider?: (providerId: string) => void;
}

export default function CreateKbModal({
  isOpen,
  onClose,
  providers,
  uploadPolicy,
  onCreate,
  onConnectLinkedFolder,
  onConfigureProvider,
}: CreateKbModalProps) {
  const { t } = useTranslation();
  const [mode, setMode] = useState<Mode>("new");
  const [name, setName] = useState("");
  const [provider, setProvider] = useState("library_search");
  const [files, setFiles] = useState<File[]>([]);
  const [linkSource, setLinkSource] = useState("");
  const [folderPath, setFolderPath] = useState("");
  const [probe, setProbe] = useState<LinkedFolderProbe | null>(null);
  const [probing, setProbing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const firstLinkable = providers.find((p) => p.linkable)?.id;

  const handleClose = onClose;
  const handleModeChange = setMode;
  const handleLinkSourceChange = setLinkSource;

  // Reset the form only on the closed → open transition. While the modal is
  // open, background indexing polls replace `providers` (and friends) every
  // few seconds, and a data refresh must never wipe user input (#691).
  const wasOpenRef = useRef(false);
  useEffect(() => {
    const justOpened = isOpen && !wasOpenRef.current;
    wasOpenRef.current = isOpen;
    if (!justOpened) return;
    setMode("new");
    setName("");
    setFiles([]);
    setError(null);
    setProvider(
      providers.find((p) => p.id === "library_search")?.id ??
        providers[0]?.id ??
        "library_search",
    );
    setLinkSource(firstLinkable || "");
    setFolderPath("");
    setProbe(null);
    setProbing(false);
  }, [isOpen, providers, firstLinkable]);

  // A fresh path / source invalidates a stale probe verdict.
  useEffect(() => {
    setProbe(null);
  }, [folderPath, linkSource]);

  // ---- New mode (build a fresh index) ----------------------------------
  const activeProvider = providers.find((p) => p.id === provider);
  const providerNeedsKey =
    !!activeProvider?.requires_api_key && activeProvider?.configured === false;
  const providerUnavailable = activeProvider?.configured === false;
  const modeOptions = activeProvider?.modes ?? [];

  const policyForProvider = uploadPolicyForProvider(uploadPolicy, provider);

  const selection = validateFiles(files, policyForProvider, t);

  // ---- Link mode (mount an existing folder) ----------------------------
  const trimmed = name.trim();
  const trimmedPath = folderPath.trim();


  // Mirrors the backend rule so the name is rejected under the field rather
  // than as an English 400 after Create. The connect-* paths give no error at
  // all today, which is how a "/" name got registered in the first place.
  const nameProblems = forbiddenKbNameChars(trimmed);

  const canSubmit = (() => {
    if (submitting) return false;
    if (!trimmed) return false;
    if (!isValidKbName(trimmed)) return false;
    if (mode === "new") {
      return !providerUnavailable;
    }
    // An engine index must pass the probe before it can be linked.
    return !!trimmedPath && !!linkSource && !!probe?.ok;
  })();

  const handleProbe = async () => {
    if (!trimmedPath || !linkSource || probing) return;
    setProbing(true);
    setError(null);
    try {
      const result = await probeLinkedFolder({
        folderPath: trimmedPath,
        provider: linkSource,
      });
      setProbe(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setProbing(false);
    }
  };

  const handleSubmit = async () => {
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    try {
      if (mode === "new") {
          await onCreate({
            name: trimmed,
            provider,
            files: selection.validFiles,
            // A new base is stored in the workspace the library is opened in.
            storageWorkspaceId: activeWorkspaceId(),
          });
      } else {
        await onConnectLinkedFolder({
          name: trimmed,
          folderPath: trimmedPath,
          provider: linkSource,
        });
      }
      handleClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  const submitLabel = mode === "new" ? t("Create") : t("Link");

  return (
    <Modal
      isOpen={isOpen}
      onClose={submitting ? () => {} : handleClose}
      title={t("Create knowledge base")}
      titleIcon={<Plus size={16} />}
      width="lg"
      closeOnBackdrop={!submitting}
      closeOnEscape={!submitting}
      footer={
        <div className="flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={handleClose}
            disabled={submitting}
            className="rounded-md px-3 py-1.5 text-[12.5px] font-medium text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)] disabled:opacity-40"
          >
            {t("Cancel")}
          </button>
          <button
            type="button"
            onClick={() => void handleSubmit()}
            disabled={!canSubmit}
            className="inline-flex items-center gap-1.5 rounded-md bg-[var(--primary)] px-3.5 py-1.5 text-[12.5px] font-medium text-[var(--primary-foreground)] transition-colors hover:bg-[var(--primary-hover)] disabled:cursor-not-allowed disabled:opacity-40"
          >
            {submitting ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : mode === "new" ? (
              <Plus size={14} />
            ) : (
              <Link2 size={14} />
            )}
            {submitLabel}
          </button>
        </div>
      }
    >
      <div className="space-y-4 px-5 py-4">
        {/* New vs. link existing */}
        <ModeToggle
          mode={mode}
          onChange={handleModeChange}
          disabled={submitting}
          t={t}
        />

        <div>
          <label className="mb-1 block text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
            {t("Knowledge base name")}
          </label>
          <input
            value={name}
            onChange={(event) => setName(event.target.value)}
            autoFocus
            disabled={submitting}
            placeholder={t("e.g. project-papers")}
            aria-invalid={nameProblems.length > 0}
            className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-[13px] text-[var(--foreground)] outline-hidden transition-colors focus:border-[var(--foreground)]/25 disabled:opacity-50"
          />
          {nameProblems.length > 0 && (
            <p className="mt-1 text-[11px] text-[var(--destructive)]">
              {t(
                "A knowledge base name cannot contain {{chars}} — these separate paths and URLs.",
                { chars: nameProblems.join(" ") },
              )}
            </p>
          )}
        </div>

        {mode === "new" ? (
          <NewModeFields
            providers={providers}
            provider={provider}
            setProvider={setProvider}
            submitting={submitting}
            providerUnavailable={providerUnavailable}
            providerNeedsKey={providerNeedsKey}
            onConfigureProvider={onConfigureProvider}
            activeProvider={activeProvider}
            modeOptions={modeOptions}
            files={files}
            setFiles={setFiles}
            policyForProvider={policyForProvider}
            t={t}
          />
        ) : (
          <LinkModeFields
            providers={providers}
            linkSource={linkSource}
            setLinkSource={handleLinkSourceChange}
            folderPath={folderPath}
            setFolderPath={setFolderPath}
            submitting={submitting}
            probing={probing}
            probe={probe}
            onProbe={handleProbe}
            t={t}
          />
        )}

        {error && (
          <div className="rounded-lg border border-destructive/30 bg-destructive-surface px-3 py-2 text-[12px] text-destructive-surface-foreground">
            <pre className="whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed">
              {error}
            </pre>
          </div>
        )}
      </div>
    </Modal>
  );
}

type TFn = (key: string, options?: Record<string, unknown>) => string;

function ModeToggle({
  mode,
  onChange,
  disabled,
  t,
}: {
  mode: Mode;
  onChange: (mode: Mode) => void;
  disabled: boolean;
  t: TFn;
}) {
  const options: {
    id: Mode;
    label: string;
    hint: string;
    icon: typeof Plus;
  }[] = [
    {
      id: "new",
      label: t("Create new"),
      hint: t("Upload documents and build a fresh index."),
      icon: Plus,
    },
    {
      id: "link",
      label: t("Link existing"),
      hint: t(
        "Reuse an index you already built — read in place, no upload or re-index.",
      ),
      icon: Link2,
    },
  ];
  return (
    <div className="grid grid-cols-2 gap-2">
      {options.map((opt) => {
        const selected = mode === opt.id;
        const Icon = opt.icon;
        return (
          <button
            key={opt.id}
            type="button"
            disabled={disabled}
            onClick={() => onChange(opt.id)}
            className={`flex flex-col gap-1 rounded-2xl border p-3 text-left transition-colors disabled:opacity-50 ${
              selected
                ? "border-[var(--primary)] bg-[var(--primary)]/5"
                : "border-[var(--border)] hover:border-[var(--ring)]"
            }`}
          >
            <span className="flex items-center gap-1.5 text-[13px] font-medium text-[var(--foreground)]">
              <Icon className="h-3.5 w-3.5" />
              {opt.label}
            </span>
            <span className="text-[11px] leading-snug text-[var(--muted-foreground)]">
              {opt.hint}
            </span>
          </button>
        );
      })}
    </div>
  );
}

function NewModeFields({
  providers,
  provider,
  setProvider,
  activeProvider,
  modeOptions,
  submitting,
  providerUnavailable,
  providerNeedsKey,
  onConfigureProvider,
  files,
  setFiles,
  policyForProvider,
  t,
}: {
  providers: RagProviderSummary[];
  provider: string;
  setProvider: (id: string) => void;
  activeProvider?: RagProviderSummary;
  modeOptions: string[];
  submitting: boolean;
  providerUnavailable: boolean;
  providerNeedsKey: boolean;
  onConfigureProvider?: (providerId: string) => void;
  files: File[];
  setFiles: (files: File[]) => void;
  policyForProvider: KnowledgeUploadPolicy;
  t: TFn;
}) {
  const readinessReason = providers.find(
    (item) => item.id === provider,
  )?.readiness_reason;
  return (
    <>
      <div>
        <label className="mb-1.5 block text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
          {t("Index engine")}
        </label>
        <div className="grid gap-2 sm:grid-cols-2">
          {providers.map((p) => {
            const selected = provider === p.id;
            const needsKey = !!p.requires_api_key && p.configured === false;
            const unavailable = p.configured === false && !p.requires_api_key;
            return (
              <div key={p.id} className="flex flex-col gap-1">
                <button
                  type="button"
                  disabled={submitting}
                  onClick={() => {
                    setProvider(p.id);
                  }}
                  className={`group flex w-full flex-1 flex-col gap-1 rounded-2xl border p-3 text-left transition-colors disabled:opacity-50 ${
                    selected
                      ? "border-[var(--primary)] bg-[var(--primary)]/5"
                      : "border-[var(--border)] hover:border-[var(--ring)]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex min-w-0 items-center gap-2 text-[13px] font-medium text-[var(--foreground)]">
                      <KnowledgeEngineIcon engine={p.id} size={24} />
                      <span className="truncate">{t(p.name)}</span>
                    </span>
                    {needsKey ? (
                      <span className="inline-flex items-center gap-1 rounded-full bg-warning-surface px-1.5 py-0.5 text-[10px] font-medium text-warning-foreground">
                        {t("Needs key")}
                      </span>
                    ) : unavailable ? (
                      <span className="inline-flex items-center gap-1 rounded-full bg-[var(--muted)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--muted-foreground)]">
                        {t("Not installed")}
                      </span>
                    ) : selected ? (
                      <Check className="h-3.5 w-3.5 text-[var(--primary)]" />
                    ) : null}
                  </div>
                  <span className="text-[11.5px] leading-snug text-[var(--muted-foreground)]">
                    {t(p.description)}
                  </span>
                </button>
              </div>
            );
          })}
        </div>
        {providerUnavailable && (
          <div className="mt-2 flex items-center justify-between gap-2 rounded-lg border border-warning/30 bg-warning-surface px-3 py-2 text-[12px] text-warning-foreground">
            <span className="flex items-center gap-1.5">
              <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
              {providerNeedsKey
                ? t(
                    "This engine needs an API key. Configure it before creating.",
                  )
                : t(
                    readinessReason ||
                      "This engine isn't ready on the server. Check its requirements before creating.",
                  )}
            </span>
            {providerNeedsKey && onConfigureProvider && (
              <button
                type="button"
                onClick={() => onConfigureProvider(provider)}
                className="shrink-0 rounded-md px-2 py-1 text-[11.5px] font-medium text-warning-foreground underline-offset-2 hover:underline"
              >
                {t("Configure")}
              </button>
            )}
          </div>
        )}
      </div>

      <div>
        <label className="mb-2 block text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
          {t("Initial documents")}
          <span className="ml-1 normal-case tracking-normal text-[var(--muted-foreground)]">
            ({t("optional")})
          </span>
        </label>
        <FileDropZone
          files={files}
          onChange={setFiles}
          uploadPolicy={policyForProvider}
          disabled={submitting}
        />
        <p className="mt-1.5 text-[11px] text-[var(--muted-foreground)]">
          {t(
            "Skip for now — you can add GitHub sources or upload documents after creation.",
          )}
        </p>
      </div>
    </>
  );
}

function LinkModeFields({
  providers,
  linkSource,
  setLinkSource,
  folderPath,
  setFolderPath,
  submitting,
  probing,
  probe,
  onProbe,
  t,
}: {
  providers: RagProviderSummary[];
  linkSource: string;
  setLinkSource: (id: string) => void;
  folderPath: string;
  setFolderPath: (value: string) => void;
  submitting: boolean;
  probing: boolean;
  probe: LinkedFolderProbe | null;
  onProbe: () => void;
  t: TFn;
}) {
  return (
    <>
      <div>
        <label className="mb-1.5 block text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
          {t("Source")}
        </label>
        <div className="grid gap-2 sm:grid-cols-2">
          {providers.map((p) => {
            const selected =
              linkSource === p.id;
            const enabled = Boolean(p.linkable);
            const disabled = submitting || !enabled;
            return (
              <Tooltip
                key={p.id}
                label={enabled ? p.name : t("This engine's index lives in the cloud and can't be linked.")}
                suppressed={enabled}
                side="top"
              >
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => setLinkSource(p.id)}
                  aria-label={t(p.name)}
                  className={`group flex h-full w-full flex-col gap-1 rounded-2xl border p-3 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
                    selected
                      ? "border-[var(--primary)] bg-[var(--primary)]/5"
                      : "border-[var(--border)] hover:border-[var(--ring)]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex min-w-0 items-center gap-2 text-[13px] font-medium text-[var(--foreground)]">
                      <KnowledgeEngineIcon engine={p.id} size={24} />
                      <span className="truncate">{t(p.name)}</span>
                    </span>
                    {selected ? (
                      <Check className="h-3.5 w-3.5 text-[var(--primary)]" />
                    ) : !enabled ? (
                      <span className="inline-flex items-center gap-1 rounded-full bg-[var(--muted)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--muted-foreground)]">
                        {t("Cloud index")}
                      </span>
                    ) : null}
                  </div>
                  <span className="text-[11.5px] leading-snug text-[var(--muted-foreground)]">
                    {t(p.description)}
                  </span>
                </button>
              </Tooltip>
            );
          })}

        </div>
      </div>

        <>
          <div>
            <label className="mb-1 block text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
              {t("Folder path")}
            </label>
            <div className="flex gap-2">
              <input
                value={folderPath}
                onChange={(event) => setFolderPath(event.target.value)}
                disabled={submitting}
                placeholder={EXAMPLE_INDEX_PATH}
                className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 font-mono text-[12.5px] text-[var(--foreground)] outline-hidden transition-colors focus:border-[var(--foreground)]/25 disabled:opacity-50"
              />
              <button
                type="button"
                onClick={onProbe}
                disabled={
                  submitting || probing || folderPath.trim().length === 0
                }
                className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-[var(--border)] px-3 text-[12px] font-medium text-[var(--foreground)] transition-colors hover:border-[var(--ring)] disabled:cursor-not-allowed disabled:opacity-40"
              >
                {probing ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <FolderSearch className="h-3.5 w-3.5" />
                )}
                {t("Check folder")}
              </button>
            </div>
            <p className="mt-1 text-[11px] text-[var(--muted-foreground)]">
              {t(
                "The absolute path to a knowledge base folder on this machine — nothing is copied.",
              )}
            </p>
          </div>

          {probe && <ProbeVerdict probe={probe} t={t} />}
      </>
    </>
  );
}

function ProbeVerdict({ probe, t }: { probe: LinkedFolderProbe; t: TFn }) {
  if (!probe.ok) {
    return (
      <div className="rounded-lg border border-destructive/30 bg-destructive-surface px-3 py-2 text-[12px] text-destructive-surface-foreground">
        <span className="flex items-center gap-1.5 font-medium">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
          {t("This folder can't be linked")}
        </span>
        {probe.error && <p className="mt-1 leading-relaxed">{probe.error}</p>}
      </div>
    );
  }

  return (
    <div className="space-y-2 rounded-lg border border-[var(--border)] bg-[var(--muted)]/40 px-3 py-2.5 text-[12px]">
      <div className="flex items-center gap-1.5 font-medium text-success-foreground">
        <Check className="h-3.5 w-3.5 shrink-0" />
        {t("Ready index found")}
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11.5px] text-[var(--muted-foreground)]">
        {probe.version && <span className="font-mono">{probe.version}</span>}
        {probe.doc_count != null && (
          <span>{t("{{count}} documents", { count: probe.doc_count })}</span>
        )}
      </div>
      {probe.warnings.map((warning, index) => (
        <p
          key={index}
          className="flex items-start gap-1.5 leading-relaxed text-warning-foreground"
        >
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>{warning}</span>
        </p>
      ))}
    </div>
  );
}
