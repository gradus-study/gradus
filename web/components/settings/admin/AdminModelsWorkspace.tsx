"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useEffect, useId, useRef, useState } from "react";
import {
  Check,
  Circle,
  CircleDot,
  Plus,
  TestTube2,
  Trash2,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button, Dialog } from "@/shared/ui";
import { PageHeader } from "@/components/layout/FeaturePage";
import ProviderIcon from "@/components/common/ProviderIcon";
import {
  FieldSaveStatus,
  ImmediateSelect,
  InlineTextConfirmField,
  type FieldSaveFeedbackState,
} from "@/components/settings/InlineSettingField";
import { RegistryModelIdField } from "@/components/settings/RegistryControls";
import { ModelTestPanel } from "@/components/settings/ModelTestPanel";
import { VoiceModelFields } from "@/components/settings/VoiceModelFields";
import { VoicePreviewPanel } from "@/components/settings/VoicePreviewPanel";
import { inputClass, selectClass } from "@/components/settings/shared";
import { createSerialQueue } from "@/lib/serial-queue";
import { formatConfiguredProviderName } from "@/lib/provider-branding";
import type {
  CatalogModel,
  ModelCapabilityKey,
  ProviderOption,
  ServiceName,
} from "@/lib/model-catalog-types";
import {
  modelProvider,
  providerRegistry,
  providerServiceSupport,
  type ProviderSource,
} from "@/lib/provider-registry";
import { voiceModelOptions } from "@/lib/voice-settings";
import { useSettings } from "@/features/settings/store/SettingsStore";
import {
  MODEL_TABS,
  modelAssignedToTask,
  modelIsDefault,
  modelLabel,
  modelManaged,
  modelRows,
  providerModelSuggestions,
  type ModelRow,
  type ModelTab,
} from "@/features/settings/admin/model-admin";
import {
  useRegistrySave,
  type RegistrySaveState,
} from "@/features/settings/admin/use-registry-save";
import { AddModelDialog } from "./AddModelDialog";
import { RowMenu } from "./RowMenu";

type FocusSection = "context" | "capabilities" | null;
const CAPABILITY_LABELS: Record<ModelCapabilityKey, string> = {
  tools: "Tool calling",
  vision: "Vision",
  json_output: "JSON output",
  reasoning: "Reasoning",
};

/**
 * Admin models: one table per model type, with the default and one "more"
 * menu per row. Context, capabilities and the connection test open from that
 * menu; selects save immediately and text fields use field-level Apply/Cancel.
 */
export function AdminModelsWorkspace({
  initialTab = "llm",
  initialService,
}: {
  initialTab?: ModelTab;
  initialService?: ServiceName;
}) {
  const { t, i18n } = useTranslation();
  const uiLanguage = i18n?.resolvedLanguage ?? i18n?.language ?? "en";
  const {
    catalog,
    providers,
    connectionTargets,
    catalogEditable,
    saveRegistryWithStatus,
    getLatestCatalog,
  } = useSettings();
  const { save, stateFor, reset } = useRegistrySave();
  const [tab, setTab] = useState<ModelTab>(initialTab);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [focusSection, setFocusSection] = useState<FocusSection>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [testKey, setTestKey] = useState<string | null>(null);

  const rows = modelRows(catalog, tab);
  const sources = providerRegistry(catalog);
  const selectable = sources.filter(
    (source) =>
      !("managed_by" in source.source && source.source.managed_by),
  );
  const declared = (source: ProviderSource, service: ServiceName) =>
    providerServiceSupport(source, service, connectionTargets, providers)
      .enabled;
  const testRow = rows.find((row) => row.key === testKey);

  if (!catalogEditable)
    return (
      <p className="text-sm text-[var(--muted-foreground)]">
        {t("Only administrators can manage models.")}
      </p>
    );

  const openRow = (key: string, focus: FocusSection = null) => {
    setExpanded(key);
    setFocusSection(focus);
  };
  const closeRow = (key: string) => {
    setExpanded((current) => (current === key ? null : current));
    setFocusSection(null);
    reset(`model:${key}`);
  };

  return (
    <div>
      <PageHeader
        title={t("Models")}
        action={
          <Button
            icon={<Plus size={14} aria-hidden />}
            onClick={() => setAddOpen(true)}
          >
            {t("Add model")}
          </Button>
        }
      />
      <div
        role="tablist"
        aria-label={t("Models")}
        className="mb-4 flex flex-wrap gap-1 border-b border-[var(--border)]"
      >
        {MODEL_TABS.map((item) => {
          const selected = tab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={selected}
              onClick={() => {
                setTab(item.id);
                setExpanded(null);
              }}
              className={`-mb-px border-b-2 px-3 py-2 text-[13px] font-medium transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-[var(--ring)] ${
                selected
                  ? "border-[var(--foreground)] text-[var(--foreground)]"
                  : "border-transparent text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
              }`}
            >
              {t(item.label)}
            </button>
          );
        })}
      </div>
      {rows.length ? (
        <div className="overflow-x-auto rounded-2xl border border-[var(--border)]">
          <table className="w-full min-w-[36rem] border-collapse text-left">
            <thead>
              <tr className="border-b border-[var(--border)] text-[11.5px] font-medium uppercase tracking-[0.04em] text-[var(--muted-foreground)]">
                <th scope="col" className="px-4 py-2.5 font-medium">
                  {t("Display name")}
                </th>
                <th scope="col" className="px-4 py-2.5 font-medium">
                  {t("Provider")} · {t("Model ID")}
                </th>
                <th scope="col" className="w-16 px-2 py-2.5 text-center font-medium">
                  {t("Default")}
                </th>
                <th scope="col" className="w-12 px-2 py-2.5">
                  <span className="sr-only">{t("Actions")}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const provider = modelProvider(
                  catalog,
                  row.service,
                  row.profile,
                  row.model,
                );
                const isDefault = modelIsDefault(catalog, row);
                const assigned = modelAssignedToTask(catalog, row);
                const managed = modelManaged(row);
                const label = modelLabel(row);
                const providerName = provider
                  ? formatConfiguredProviderName(
                      provider.provider,
                      provider.name,
                      uiLanguage,
                    )
                  : t("Provider unavailable");
                const open = expanded === row.key;
                const state = stateFor(`model:${row.key}`);
                return (
                  <ModelTableRow
                    key={row.key}
                    row={row}
                    label={label}
                    provider={provider}
                    providerName={providerName}
                    providerId={provider?.provider}
                    isDefault={isDefault}
                    open={open}
                    assigned={assigned}
                    managed={managed}
                    defaultSaving={stateFor(`default:${row.key}`).status === "saving"}
                    state={state}
                    focusSection={open ? focusSection : null}
                    onOpen={(focus) => openRow(row.key, focus)}
                    onClose={() => closeRow(row.key)}
                    onCommitModel={async (nextModel) => {
                      if (!nextModel.model.trim()) {
                        throw new Error(t("Model ID is required."));
                      }
                      const res = await saveRegistryWithStatus({
                        kind: "model",
                        service: row.service,
                        profile_id: row.profile.id,
                        model: nextModel,
                      });
                      if (!res.ok) {
                        throw new Error(res.message ?? t("Save failed"));
                      }
                      const latestCatalog = getLatestCatalog?.();
                      const savedProfile = latestCatalog?.services[
                        row.service
                      ].profiles.find((p) => p.id === row.profile.id);
                      const savedModel = savedProfile?.models.find(
                        (m) => m.id === nextModel.id,
                      );
                      return savedModel ?? nextModel;
                    }}
                    onSetDefault={async () => {
                      await save(`default:${row.key}`, {
                        kind: "default",
                        service: row.service,
                        profile_id: row.profile.id,
                        model_id: row.model?.id,
                      });
                    }}
                    onDelete={async () => {
                      await save(`delete:${row.key}`, {
                        kind: "model",
                        service: row.service,
                        profile_id: row.profile.id,
                        model_id: row.model?.id,
                        delete: true,
                      });
                    }}
                    onTest={() => setTestKey(row.key)}
                    providers={providers}
                  />
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="rounded-2xl border border-dashed border-[var(--border)] px-5 py-10 text-center text-[13px] text-[var(--muted-foreground)]">
          {t("No models configured yet.")}
        </div>
      )}
      <AddModelDialog
        open={addOpen}
        tab={tab}
        initialService={initialService}
        sources={selectable}
        declared={declared}
        providers={providers}
        connectionTargets={connectionTargets}
        saving={stateFor("new:model").status === "saving"}
        error={stateFor("new:model").message}
        onClose={() => {
          setAddOpen(false);
          reset("new:model");
        }}
        onSave={async (edit) => {
          const saved = await save("new:model", edit);
          if (saved) {
            setAddOpen(false);
            reset("new:model");
          }
          return saved;
        }}
      />
      <Dialog
        open={Boolean(testRow)}
        title={t("Test connection")}
        size="md"
        onClose={() => setTestKey(null)}
        footer={
          <Button variant="secondary" onClick={() => setTestKey(null)}>
            {t("Back")}
          </Button>
        }
      >
        {testRow?.model && (
          <ModelTestPanel
            service={testRow.service}
            profile={testRow.profile}
            model={testRow.model}
          />
        )}
      </Dialog>
    </div>
  );
}

function ModelTableRow({
  row,
  label,
  provider,
  providerName,
  providerId,
  isDefault,
  open,
  assigned,
  managed,
  defaultSaving,
  state,
  focusSection,
  onOpen,
  onClose,
  onCommitModel,
  onSetDefault,
  onDelete,
  onTest,
  providers,
}: {
  row: ModelRow;
  label: string;
  provider?: ProviderSource;
  providerName: string;
  providerId?: string;
  isDefault: boolean;
  open: boolean;
  assigned: boolean;
  managed: boolean;
  defaultSaving: boolean;
  state: RegistrySaveState;
  focusSection: FocusSection;
  onOpen: (focus: FocusSection) => void;
  onClose: () => void;
  onCommitModel: (model: CatalogModel) => Promise<CatalogModel>;
  onSetDefault: () => Promise<void>;
  onDelete: () => Promise<void>;
  onTest: () => void;
  providers: Record<ServiceName, ProviderOption[]>;
}) {
  const { t } = useTranslation();
  const panelId = useId();
  const contextPanelId = useId();
  const capabilitiesId = useId();
  const reasoningId = useId();
  const sendDimensionsId = useId();
  const [immediateFeedback, setImmediateFeedback] = useState<
    Record<string, FieldSaveFeedbackState>
  >({});

  useEffect(() => {
    if (!open || !focusSection) return;
    if (focusSection === "capabilities") {
      const target = document.getElementById(capabilitiesId);
      target?.focus({ preventScroll: true });
      target?.scrollIntoView?.({ block: "nearest" });
    } else if (focusSection === "context") {
      const target = document.getElementById(contextPanelId);
      target?.scrollIntoView?.({ block: "nearest" });
      target?.querySelector("input")?.focus({ preventScroll: true });
    }
  }, [open, focusSection, capabilitiesId, contextPanelId]);

  const current = row.model ?? null;
  const modelRef = useRef<CatalogModel | null>(current);
  const inFlightRef = useRef(0);
  const queueRef = useRef<ReturnType<typeof createSerialQueue> | null>(null);
  if (!queueRef.current) queueRef.current = createSerialQueue();

  useEffect(() => {
    if (inFlightRef.current === 0) {
      modelRef.current = row.model ?? null;
    }
  }, [row.model]);

  type ModelPatch =
    | Partial<CatalogModel>
    | ((latest: CatalogModel) => Partial<CatalogModel>);

  const commitPatch = async (patch: ModelPatch) => {
    if (!modelRef.current) return;
    inFlightRef.current += 1;
    try {
      await queueRef.current!(async () => {
        const latest = modelRef.current;
        if (!latest) return;
        const resolved = typeof patch === "function" ? patch(latest) : patch;
        const saved = await onCommitModel({ ...latest, ...resolved });
        modelRef.current = saved;
      });
    } finally {
      inFlightRef.current -= 1;
    }
  };

  const runImmediate = async (key: string, patch: ModelPatch) => {
    setImmediateFeedback((curr) => ({
      ...curr,
      [key]: { status: "saving", message: null },
    }));
    try {
      await commitPatch(patch);
      setImmediateFeedback((curr) => ({
        ...curr,
        [key]: { status: "idle", message: null },
      }));
    } catch (err) {
      setImmediateFeedback((curr) => ({
        ...curr,
        [key]: {
          status: "error",
          message: err instanceof Error ? err.message : t("Save failed"),
        },
      }));
    }
  };

  return (
    <>
      <tr className="border-b border-[var(--border)] align-middle last:border-b-0">
        <td className="px-4 py-2.5">
          <button
            type="button"
            aria-expanded={open}
            aria-controls={open ? panelId : undefined}
            onClick={() => (open ? onClose() : onOpen(null))}
            className="min-h-8 max-w-full truncate rounded text-left text-[13.5px] font-medium outline-hidden hover:underline focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
          >
            {label}
          </button>
        </td>
        <td className="px-4 py-2.5 text-[12.5px] text-[var(--muted-foreground)]">
          <span className="inline-flex max-w-full items-center gap-1.5">
            <ProviderIcon provider={providerId ?? "custom"} size={14} />
            <span className="truncate">{providerName}</span>
            <span aria-hidden>·</span>
            <span className="truncate font-mono text-[11.5px]">
              {row.model?.model}
            </span>
          </span>
        </td>
        <td className="px-2 py-2.5 text-center">
          <button
            type="button"
            aria-label={isDefault ? t("Default model") : t("Set as default")}
            aria-pressed={isDefault}
            disabled={isDefault || defaultSaving}
            onClick={() => void onSetDefault()}
            className="inline-flex h-8 w-8 items-center justify-center rounded-full text-[var(--primary)] outline-hidden transition-colors hover:bg-[var(--accent)] focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:cursor-default disabled:opacity-100"
          >
            {isDefault ? (
              <CircleDot size={16} aria-hidden />
            ) : (
              <Circle
                size={16}
                aria-hidden
                className="text-[var(--muted-foreground)]"
              />
            )}
          </button>
        </td>
        <td className="px-2 py-2.5">
          <RowMenu
            label={`${t("More")} · ${label}`}
            items={[
              // The context and capability fields belong to language models;
              // the row panel below does not render them for embedding or
              // voice models, so the menu must not offer them there.
              ...(row.service === "llm"
                ? [
                    {
                      key: "context",
                      label: t("Context length (tokens)"),
                      onSelect: () => onOpen("context"),
                    },
                    {
                      key: "capabilities",
                      label: t("Model capabilities"),
                      onSelect: () => onOpen("capabilities"),
                    },
                  ]
                : []),
              {
                key: "test",
                label: t("Test connection"),
                icon: <TestTube2 size={14} />,
                onSelect: onTest,
              },
              {
                key: "default",
                label: isDefault ? t("Default model") : t("Set as default"),
                icon: isDefault ? <Check size={14} /> : undefined,
                disabled: isDefault,
                onSelect: () => void onSetDefault(),
              },
              {
                key: "delete",
                label: t("Delete"),
                icon: <Trash2 size={14} />,
                danger: true,
                disabled: assigned || managed,
                disabledReason: assigned
                  ? t(
                      "Choose another background task model before removing this model.",
                    )
                  : undefined,
                onSelect: () => void onDelete(),
              },
            ]}
          />
        </td>
      </tr>
      {open && current && (
        <tr className="border-b border-[var(--border)] last:border-b-0">
          <td colSpan={4} className="bg-[color-mix(in_srgb,var(--muted)_18%,transparent)] px-4 py-4">
            <div id={panelId} className="space-y-4">
              <div className="grid gap-4 sm:grid-cols-2">
                <div className="grid gap-1.5 text-[13px] font-medium">
                  <span>{t("Display name")}</span>
                  <InlineTextConfirmField
                    ariaLabel={t("Display name")}
                    className={inputClass}
                    value={current.name}
                    onCommit={(name) => commitPatch({ name })}
                  />
                </div>
                <div className="grid gap-1.5 text-[13px] font-medium">
                  <RegistryModelIdField
                    label={t("Model ID")}
                    value={current.model}
                    required
                    options={providerModelSuggestions(provider, "")}
                    disabled={managed}
                    onCommit={(model) => commitPatch({ model })}
                  />
                </div>
              </div>
              {row.service === "llm" && (
                <>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <div id={contextPanelId} className="grid gap-1.5 text-[13px] font-medium">
                      <span className="flex items-center justify-between gap-2">
                        <span>{t("Context length (tokens)")}</span>
                        <button
                          type="button"
                          onClick={() =>
                            void runImmediate("context_reset", {
                              context_window: "",
                              context_window_source: "default",
                              context_window_tokens: undefined,
                            })
                          }
                          className="text-[12px] font-normal underline underline-offset-4"
                        >
                          {t("Use default")}
                        </button>
                      </span>
                      <InlineTextConfirmField
                        type="number"
                        ariaLabel={t("Context length (tokens)")}
                        className={inputClass}
                        value={
                          current.context_window ??
                          String(current.context_window_tokens ?? "")
                        }
                        placeholder={t("Default")}
                        onCommit={(val) =>
                          commitPatch({
                            context_window: val,
                            context_window_source: val ? "manual" : "default",
                            context_window_tokens: undefined,
                          })
                        }
                      />
                      {immediateFeedback.context_reset && (
                        <FieldSaveStatus
                          feedback={immediateFeedback.context_reset}
                        />
                      )}
                    </div>
                    <div className="grid gap-1.5 text-[13px] font-medium">
                      <label htmlFor={reasoningId}>
                        {t("Reasoning effort")}
                      </label>
                      <ImmediateSelect
                        id={reasoningId}
                        className={selectClass}
                        value={current.reasoning_effort || ""}
                        fallbackError={t("Save failed")}
                        onCommit={(reasoning_effort) =>
                          commitPatch({ reasoning_effort })
                        }
                      >
                        <option value="">{t("Default")}</option>
                        {[
                          ...new Set([
                            ...(current.codex_supported_reasoning_levels || [
                              "none",
                              "minimal",
                              "low",
                              "medium",
                              "high",
                              "xhigh",
                              "max",
                            ]),
                            ...(current.reasoning_effort
                              ? [current.reasoning_effort]
                              : []),
                          ]),
                        ].map((level) => (
                          <option key={level} value={level}>
                            {level}
                          </option>
                        ))}
                      </ImmediateSelect>
                    </div>
                  </div>
                  <div
                    id={capabilitiesId}
                    tabIndex={-1}
                    className="grid gap-2 sm:grid-cols-4"
                  >
                    {(
                      Object.keys(CAPABILITY_LABELS) as ModelCapabilityKey[]
                    ).map((key) => {
                      const capId = `${capabilitiesId}-${key}`;
                      return (
                        <div key={key} className="grid gap-1.5 text-[12.5px]">
                          <label
                            htmlFor={capId}
                            className="text-[var(--muted-foreground)]"
                          >
                            {t(CAPABILITY_LABELS[key])}
                          </label>
                          <ImmediateSelect
                            id={capId}
                            className={selectClass}
                            fallbackError={t("Save failed")}
                            value={
                              current.capabilities?.[key] == null
                                ? "auto"
                                : String(current.capabilities[key])
                            }
                            onCommit={(value) =>
                              commitPatch((latest) => {
                                const capabilities = {
                                  ...latest.capabilities,
                                };
                                if (value === "auto") delete capabilities[key];
                                else capabilities[key] = value === "true";
                                return { capabilities };
                              })
                            }
                          >
                            <option value="auto">{t("Auto")}</option>
                            <option value="true">{t("Supported")}</option>
                            <option value="false">{t("Not supported")}</option>
                          </ImmediateSelect>
                        </div>
                      );
                    })}
                  </div>
                </>
              )}
              {row.service === "embedding" && (
                <div className="grid gap-4 sm:grid-cols-3">
                  <div className="grid gap-1.5 text-[13px] font-medium">
                    <span>{t("Dimensions")}</span>
                    <InlineTextConfirmField
                      ariaLabel={t("Dimensions")}
                      className={inputClass}
                      value={current.dimension ?? ""}
                      onCommit={(val) => commitPatch({ dimension: val })}
                    />
                  </div>
                  <div className="grid gap-1.5 text-[13px] font-medium">
                    <span>{t("Supported dimensions")}</span>
                    <InlineTextConfirmField
                      ariaLabel={t("Supported dimensions")}
                      className={inputClass}
                      value={current.supported_dimensions ?? ""}
                      onCommit={(val) =>
                        commitPatch({ supported_dimensions: val })
                      }
                    />
                  </div>
                  <div className="grid gap-1.5 text-[13px] font-medium">
                    <label htmlFor={sendDimensionsId}>
                      {t("Send dimensions in embedding requests")}
                    </label>
                    <ImmediateSelect
                      id={sendDimensionsId}
                      className={selectClass}
                      fallbackError={t("Save failed")}
                      value={
                        typeof current.send_dimensions === "boolean"
                          ? String(current.send_dimensions)
                          : "auto"
                      }
                      onCommit={(next) =>
                        commitPatch({
                          send_dimensions:
                            next === "auto" ? undefined : next === "true",
                        })
                      }
                    >
                      <option value="auto">{t("Auto")}</option>
                      <option value="true">{t("Enabled")}</option>
                      <option value="false">{t("Disabled")}</option>
                    </ImmediateSelect>
                  </div>
                </div>
              )}
              {(row.service === "tts" || row.service === "stt") && (
                <>
                  <VoiceModelFields
                    service={row.service}
                    provider={providerId ?? "custom"}
                    model={current}
                    options={
                      providers[row.service]?.find(
                        (option) => option.value === providerId,
                      )?.voice_options
                    }
                    preset={voiceModelOptions(
                      providers[row.service]?.find(
                        (option) => option.value === providerId,
                      )?.voice_options,
                      current.model,
                    )}
                    commitField={(field, value) =>
                      commitPatch({ [field]: value } as Partial<CatalogModel>)
                    }
                    disabled={managed}
                  />
                  {row.service === "tts" && row.model && (
                    <VoicePreviewPanel
                      profileId={row.profile.id}
                      modelId={row.model.id}
                    />
                  )}
                </>
              )}
              {state.status === "error" && (
                <p role="alert" className="text-[12.5px] text-red-600">
                  {state.message || t("Save failed")}
                </p>
              )}
            </div>
          </td>
        </tr>
      )}
    </>
  );
}
