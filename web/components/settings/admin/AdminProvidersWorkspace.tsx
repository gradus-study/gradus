"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useEffect, useMemo, useRef, useState } from "react";
import {
  ChevronDown,
  LockKeyhole,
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
  InlineFieldActions,
  InlineTextConfirmField,
  type FieldSaveFeedbackState,
  useFieldSaveFeedback,
  useInlineFieldEdit,
} from "@/components/settings/InlineSettingField";
import { RegistryProbe } from "@/components/settings/RegistryControls";
import { inputClass } from "@/components/settings/shared";
import { createSerialQueue } from "@/lib/serial-queue";
import { formatConfiguredProviderName } from "@/lib/provider-branding";
import {
  providerAdapter,
  providerProbeInput,
  providerRegistry,
  providerUsage,
  type Discovery,
  type ProviderSource,
} from "@/lib/provider-registry";
import { useSettings } from "@/features/settings/store/SettingsStore";
import {
  providerAutoServices,
  providerChoices,
  providerDefaultUrl,
  providerDeleteEdit,
  providerDraft,
  providerHasStoredKey,
  providerNameLocked,
  validProviderAddress,
} from "@/features/settings/admin/provider-admin";
import { ProviderAdvancedFields } from "@/features/settings/admin/ProviderAdvancedFields";
import { useRegistrySave } from "@/features/settings/admin/use-registry-save";
import { AddProviderDialog } from "./AddProviderDialog";
import { RowMenu } from "./RowMenu";

function ProviderKeyField({
  keySet,
  onCommitKey,
}: {
  keySet: boolean;
  onCommitKey: (nextKey: string) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [editing, setEditing] = useState(false);
  const inline = useInlineFieldEdit({
    value: "",
    clearAfterCommit: true,
    onCommit: async (val) => {
      await onCommitKey(val);
      setEditing(false);
    },
  });

  if (keySet && !editing) {
    return (
      <div className="space-y-1.5">
        <div className="flex min-h-10 items-center gap-3 rounded-lg border border-[var(--border)] px-3">
          <span
            aria-hidden
            className="text-[13px] tracking-[0.22em] text-[var(--muted-foreground)]"
          >
            ●●●●●
          </span>
          <button
            type="button"
            onClick={() => {
              inline.cancel();
              setEditing(true);
            }}
            className="ml-auto rounded text-[12.5px] underline underline-offset-4 focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
          >
            {t("Replace key")}
          </button>
        </div>
        <FieldSaveStatus feedback={inline.feedback} />
      </div>
    );
  }

  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-2">
        <input
          type="password"
          autoComplete="off"
          className={`${inputClass} min-w-0 flex-1`}
          aria-label={t("API key")}
          value={inline.draftValue}
          readOnly={inline.isSaving}
          aria-busy={inline.isSaving || undefined}
          placeholder={t("API key")}
          onChange={(event) => inline.setDraftValue(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.preventDefault();
              inline.cancel();
              if (keySet) setEditing(false);
              return;
            }
            inline.handleKeyDown(event);
          }}
        />
        {inline.isDirty ? (
          <InlineFieldActions
            dirty={inline.isDirty}
            saving={inline.isSaving}
            onApply={() => {
              void inline.apply();
            }}
            onCancel={() => {
              inline.cancel();
              if (keySet) setEditing(false);
            }}
          />
        ) : (
          keySet && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                inline.cancel();
                setEditing(false);
              }}
            >
              {t("Cancel")}
            </Button>
          )
        )}
      </div>
      <FieldSaveStatus feedback={inline.feedback} />
    </div>
  );
}

/**
 * Admin providers: one row per saved provider, expanded in place.
 *
 * Selects and service toggles save directly on change; text fields use
 * field-level Apply/Cancel confirmation. The row header answers whether a key
 * is configured and how many models use it.
 */
export function AdminProvidersWorkspace() {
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
  const sources = providerRegistry(catalog);
  const catalogRef = useRef(catalog);
  const inFlightRef = useRef(0);
  const providerQueuesRef = useRef<
    Map<string, ReturnType<typeof createSerialQueue>>
  >(new Map());
  useEffect(() => {
    if (inFlightRef.current === 0) {
      catalogRef.current = catalog;
    }
  }, [catalog]);
  const choices = useMemo(
    () => providerChoices(providers, connectionTargets),
    [providers, connectionTargets],
  );
  const [expanded, setExpanded] = useState<string | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [testTarget, setTestTarget] = useState<ProviderSource | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ProviderSource | null>(null);
  const advancedFeedback = useFieldSaveFeedback();

  if (!catalogEditable)
    return (
      <p className="text-sm text-[var(--muted-foreground)]">
        {t("Only administrators can manage providers.")}
      </p>
    );

  const queueForProvider = (id: string) => {
    let queue = providerQueuesRef.current.get(id);
    if (!queue) {
      queue = createSerialQueue();
      providerQueuesRef.current.set(id, queue);
    }
    return queue;
  };

  const commitProviderFields = async (
    source: ProviderSource,
    fieldsOrUpdater:
      | Record<string, unknown>
      | ((latest: ProviderSource) => Record<string, unknown>),
  ) => {
    inFlightRef.current += 1;
    try {
      await queueForProvider(source.id)(async () => {
        const latestSource =
          providerRegistry(catalogRef.current).find(
            (item) => item.id === source.id,
          ) ?? source;
        const fields =
          typeof fieldsOrUpdater === "function"
            ? fieldsOrUpdater(latestSource)
            : fieldsOrUpdater;
        const result = await saveRegistryWithStatus({
          kind: "provider",
          ref: latestSource.ref,
          fields,
        });
        if (!result.ok) {
          throw new Error(result.message ?? t("Save failed"));
        }
        const latestCatalog = getLatestCatalog?.();
        if (latestCatalog) {
          catalogRef.current = latestCatalog;
        }
      });
    } finally {
      inFlightRef.current -= 1;
    }
  };

  const close = (id: string) => {
    setExpanded((current) => (current === id ? null : current));
    reset(`provider:${id}`);
  };
  const toggle = (source: ProviderSource) => {
    if (expanded === source.id) close(source.id);
    else {
      advancedFeedback.resetFeedback();
      setExpanded(source.id);
    }
  };

  return (
    <div>
      <PageHeader
        title={t("Providers")}
        action={
          <Button
            icon={<Plus size={14} aria-hidden />}
            onClick={() => setAddOpen(true)}
          >
            {t("Add provider")}
          </Button>
        }
      />
      {sources.length ? (
        <div className="overflow-visible rounded-2xl border border-[var(--border)]">
          {sources.map((source) => {
            const key = `provider:${source.id}`;
            const state = stateFor(key);
            const open = expanded === source.id;
            const current = providerDraft(source);
            const locked = providerNameLocked(source);
            const count = providerUsage(catalog, source);
            const keySet = providerHasStoredKey(source);
            const choice = choices.find(
              (item) => item.value === source.provider,
            );
            const summary = keySet ? t("Key set") : t("Key not set");
            return (
              <section
                key={source.id}
                aria-label={formatConfiguredProviderName(
                  source.provider,
                  source.name,
                  uiLanguage,
                )}
                className="border-b border-[var(--border)] last:border-b-0"
              >
                <div className="flex items-center gap-2 px-3 py-2.5 sm:px-4">
                  <button
                    type="button"
                    aria-expanded={open}
                    aria-controls={`provider-panel-${source.id}`}
                    onClick={() => toggle(source)}
                    className="flex min-h-10 min-w-0 flex-1 items-center gap-3 rounded-lg px-1 text-left outline-hidden transition-colors hover:bg-[var(--accent)] focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                  >
                    <ProviderIcon provider={source.provider} size={18} />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[14px] font-medium">
                        {formatConfiguredProviderName(
                          source.provider,
                          source.name,
                          uiLanguage,
                        )}
                      </span>
                      <span className="mt-0.5 block truncate text-[12px] text-[var(--muted-foreground)]">
                        {summary}
                        {count > 0 &&
                          ` · ${t("{{count}} models", { count })}`}
                      </span>
                    </span>
                    <ChevronDown
                      size={15}
                      aria-hidden
                      className={`shrink-0 text-[var(--muted-foreground)] transition-transform ${open ? "rotate-180" : ""}`}
                    />
                  </button>
                  <RowMenu
                    label={`${t("More")} · ${formatConfiguredProviderName(
                      source.provider,
                      source.name,
                      uiLanguage,
                    )}`}
                    items={[
                      {
                        key: "test",
                        label: t("Test connection"),
                        icon: <TestTube2 size={14} />,
                        onSelect: () => setTestTarget(source),
                      },
                      {
                        key: "delete",
                        label: t("Delete"),
                        icon: <Trash2 size={14} />,
                        danger: true,
                        disabled: count > 0 || Boolean(
                          (source.source as { managed_by?: string }).managed_by,
                        ),
                        disabledReason:
                          count > 0
                            ? t("In use by {{count}} models", { count })
                            : undefined,
                        onSelect: () => setDeleteTarget(source),
                      },
                    ]}
                  />
                </div>
                {state.status === "error" && (
                  <p
                    role="alert"
                    className="px-4 pb-2 text-[12.5px] text-red-600"
                  >
                    {state.message || t("Save failed")}
                  </p>
                )}
                {open && (
                  <div
                    id={`provider-panel-${source.id}`}
                    className="space-y-4 border-t border-[var(--border)] bg-[color-mix(in_srgb,var(--muted)_18%,transparent)] px-3 py-4 sm:px-4"
                  >
                    <div className="grid gap-4 sm:grid-cols-2">
                      <div className="grid gap-1.5 text-[13px] font-medium">
                        <span className="flex items-center gap-1.5">
                          {t("Name")}
                          {locked && (
                            <>
                              <LockKeyhole
                                size={12}
                                aria-hidden
                                className="text-[var(--muted-foreground)]"
                              />
                              <span className="sr-only">
                                {t("Custom providers keep their saved name.")}
                              </span>
                            </>
                          )}
                        </span>
                        <InlineTextConfirmField
                          className={inputClass}
                          ariaLabel={t("Name")}
                          value={current.name}
                          disabled={locked}
                          onCommit={(nextName) =>
                            commitProviderFields(source, (latest) => ({
                              name:
                                nextName.trim() || providerDraft(latest).name,
                            }))
                          }
                        />
                      </div>
                      <div className="grid gap-1.5 text-[13px] font-medium">
                        <span className="flex items-center justify-between gap-2">
                          <span>{t("Address")}</span>
                          {!current.baseUrl.trim() && (
                            <span className="text-[11.5px] font-normal text-[var(--muted-foreground)]">
                              {t("Default")}
                            </span>
                          )}
                        </span>
                        <InlineTextConfirmField
                          className={inputClass}
                          ariaLabel={t("Address")}
                          value={current.baseUrl}
                          placeholder={providerDefaultUrl(source, choice)}
                          validate={(val) =>
                            val.trim() && !validProviderAddress(val.trim())
                              ? t("Enter a valid HTTP or HTTPS provider address.")
                              : null
                          }
                          onCommit={(nextUrl) =>
                            commitProviderFields(source, {
                              base_url: nextUrl.trim(),
                              discovery: null,
                            })
                          }
                        />
                      </div>
                    </div>
                    <div className="grid gap-1.5">
                      <span className="text-[13px] font-medium">
                        {t("Key")}
                      </span>
                      <ProviderKeyField
                        keySet={keySet}
                        onCommitKey={(nextKey) =>
                          commitProviderFields(source, {
                            api_key: nextKey,
                            discovery: null,
                          })
                        }
                      />
                    </div>
                    <div className="space-y-2">
                      <ProviderAdvancedFields
                        key={source.id}
                        apiFormat={current.apiFormat}
                        apiFormats={choice?.api_formats}
                        onApiFormatChange={(apiFormat) =>
                          commitProviderFields(source, {
                            api_format: apiFormat,
                            discovery: null,
                          })
                        }
                        overrides={current.serviceOverrides}
                        autoServices={providerAutoServices(
                          source,
                          connectionTargets,
                          providers,
                        )}
                        bindingFor={(service) =>
                          providerAdapter(
                            source,
                            service,
                            connectionTargets,
                            providers,
                          ).binding
                        }
                        onOverridesChange={(serviceOverrides) =>
                          void advancedFeedback.runSave(() =>
                            commitProviderFields(source, {
                              service_overrides: serviceOverrides,
                            }),
                          )
                        }
                        onOverridesUpdate={(updater) =>
                          void advancedFeedback.runSave(() =>
                            commitProviderFields(source, (latest) => ({
                              service_overrides: updater(
                                providerDraft(latest).serviceOverrides,
                              ),
                            })),
                          )
                        }
                      />
                      <FieldSaveStatus
                        feedback={advancedFeedback.feedback as FieldSaveFeedbackState}
                      />
                    </div>
                  </div>
                )}
              </section>
            );
          })}
        </div>
      ) : (
        <div className="rounded-2xl border border-dashed border-[var(--border)] px-5 py-10 text-center text-[13px] text-[var(--muted-foreground)]">
          {t("Add your first provider to start configuring models.")}
        </div>
      )}
      <AddProviderDialog
        open={addOpen}
        choices={choices}
        saving={stateFor("new:provider").status === "saving"}
        error={stateFor("new:provider").message}
        onClose={() => {
          setAddOpen(false);
          reset("new:provider");
        }}
        onSave={async (edit) => {
          const saved = await save("new:provider", edit);
          if (saved) {
            setAddOpen(false);
            reset("new:provider");
          }
          return saved;
        }}
      />
      <TestConnectionDialog
        source={testTarget}
        onClose={() => setTestTarget(null)}
        onResult={async (source, discovery) => {
          await save(`provider:${source.id}`, {
            kind: "provider",
            ref: source.ref,
            fields: { discovery },
          });
        }}
      />
      <Dialog
        open={Boolean(deleteTarget)}
        title={t("Remove provider")}
        size="sm"
        busy={stateFor("delete:provider").status === "saving"}
        onClose={() => {
          setDeleteTarget(null);
          reset("delete:provider");
        }}
        footer={
          <>
            <Button
              variant="secondary"
              onClick={() => setDeleteTarget(null)}
            >
              {t("Cancel")}
            </Button>
            <Button
              variant="danger"
              loading={stateFor("delete:provider").status === "saving"}
              onClick={async () => {
                if (!deleteTarget) return;
                const saved = await save(
                  "delete:provider",
                  providerDeleteEdit(deleteTarget),
                );
                if (saved) {
                  close(deleteTarget.id);
                  setDeleteTarget(null);
                  reset("delete:provider");
                }
              }}
            >
              {t("Delete")}
            </Button>
          </>
        }
      >
        <p className="text-sm leading-relaxed text-[var(--muted-foreground)]">
          {t("This cannot be undone.")}
        </p>
        {stateFor("delete:provider").status === "error" && (
          <p role="alert" className="mt-3 text-[12.5px] text-red-600">
            {stateFor("delete:provider").message || t("Save failed")}
          </p>
        )}
      </Dialog>
    </div>
  );
}

function TestConnectionDialog({
  source,
  onClose,
  onResult,
}: {
  source: ProviderSource | null;
  onClose: () => void;
  onResult: (
    source: ProviderSource,
    result: Discovery,
  ) => Promise<void>;
}) {
  const { t } = useTranslation();
  if (!source) return null;
  return (
    <Dialog
      open
      title={t("Test connection")}
      size="md"
      onClose={onClose}
      footer={
        <Button variant="secondary" onClick={onClose}>
          {t("Back")}
        </Button>
      }
    >
      <RegistryProbe
        input={providerProbeInput(source)}
        discovery={source.source.discovery ?? undefined}
        showCapabilities={false}
        onResult={(result) => void onResult(source, result)}
      />
    </Dialog>
  );
}
