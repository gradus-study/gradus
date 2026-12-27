"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Dialog, Button } from "@/shared/ui";
import ProviderIcon from "@/components/common/ProviderIcon";
import { RegistryModelIdField } from "@/components/settings/RegistryControls";
import { inputClass, selectClass } from "@/components/settings/shared";
import { formatConfiguredProviderName } from "@/lib/provider-branding";
import { randomUuid } from "@/core/random-uuid";
import type {
  CatalogModel,
  ProviderOption,
  ServiceName,
} from "@/lib/model-catalog-types";
import {
  defaultModelFor,
  providerAdapter,
  type ProviderSource,
  type RegistryEdit,
} from "@/lib/provider-registry";
import { providerModelSuggestions } from "@/features/settings/admin/model-admin";

/**
 * The add-model dialog: a configured provider, one of its listed models (or a
 * typed ID), then the name the model shows under in chat. Nothing here creates
 * a provider or edits a credential.
 */
export function AddModelDialog({
  open,
  tab,
  initialService,
  sources,
  declared,
  initialProvider,
  providers,
  connectionTargets,
  saving,
  error,
  onClose,
  onSave,
}: {
  open: boolean;
  tab: "llm" | "embedding" | "voice";
  initialService?: ServiceName;
  sources: ProviderSource[];
  declared: (source: ProviderSource, service: ServiceName) => boolean;
  initialProvider?: string;
  providers: Record<ServiceName, ProviderOption[]>;
  connectionTargets: Parameters<typeof defaultModelFor>[2];
  saving: boolean;
  error?: string | null;
  onClose: () => void;
  onSave: (edit: RegistryEdit) => Promise<boolean>;
}) {
  if (!open) return null;
  return (
    <AddModelFlow
      tab={tab}
      initialService={initialService}
      sources={sources}
      declared={declared}
      initialProvider={initialProvider}
      providers={providers}
      connectionTargets={connectionTargets}
      saving={saving}
      error={error}
      onClose={onClose}
      onSave={onSave}
    />
  );
}

function AddModelFlow({
  tab,
  initialService,
  sources,
  declared,
  initialProvider,
  providers,
  connectionTargets,
  saving,
  error,
  onClose,
  onSave,
}: {
  tab: "llm" | "embedding" | "voice";
  initialService?: ServiceName;
  sources: ProviderSource[];
  declared: (source: ProviderSource, service: ServiceName) => boolean;
  initialProvider?: string;
  providers: Record<ServiceName, ProviderOption[]>;
  connectionTargets: Parameters<typeof defaultModelFor>[2];
  saving: boolean;
  error?: string | null;
  onClose: () => void;
  onSave: (edit: RegistryEdit) => Promise<boolean>;
}) {
  const { t, i18n } = useTranslation();
  const uiLanguage = i18n?.resolvedLanguage ?? i18n?.language ?? "en";
  const services: ServiceName[] =
    tab === "voice" ? ["tts", "stt"] : [tab];
  const [service, setService] = useState<ServiceName>(
    initialService && services.includes(initialService)
      ? initialService
      : services[0],
  );
  const [providerId, setProviderId] = useState(
    initialProvider && sources.some((source) => source.id === initialProvider)
      ? initialProvider
      : "",
  );
  const [modelId, setModelId] = useState("");
  const [name, setName] = useState("");
  const [nameTouched, setNameTouched] = useState(false);

  const visible = sources.filter((source) => declared(source, service));
  const source = visible.find((item) => item.id === providerId);
  const suggestions = source
    ? providerModelSuggestions(
        source,
        defaultModelFor(source, service, connectionTargets, providers),
      )
    : [];
  const value = modelId.trim();
  const canSave = Boolean(source) && Boolean(value) && !saving;

  const chooseProvider = (id: string) => {
    setProviderId(id);
    const next = visible.find((item) => item.id === id);
    const preferred = next
      ? defaultModelFor(next, service, connectionTargets, providers)
      : "";
    setModelId(preferred);
    if (!nameTouched) setName(preferred);
  };

  const chooseModel = (next: string) => {
    setModelId(next);
    if (!nameTouched) setName(next);
  };

  const submit = async () => {
    if (!source || !value) return;
    const model: CatalogModel = {
      id: `${service}-model-${randomUuid()}`,
      model: value,
      name: name.trim() || value,
      provider_ref: providerAdapter(
        source,
        service,
        connectionTargets,
        providers,
      ),
      ...(service === "tts" ? { voice: "" } : {}),
    };
    await onSave({
      kind: "model",
      service,
      profile_id: `${service}-profile-${randomUuid()}`,
      model,
    });
  };

  return (
    <Dialog
      open
      title={t("Add model")}
      size="sm"
      busy={saving}
      onClose={() => {
        if (!saving) onClose();
      }}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={saving}>
            {t("Cancel")}
          </Button>
          <Button
            loading={saving}
            disabled={!canSave}
            onClick={() => void submit()}
          >
            {t("Finish")}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {tab === "voice" && (
          <label className="grid gap-1.5 text-[13px] font-medium">
            <span>{t("Model type")}</span>
            <select
              className={selectClass}
              aria-label={t("Model type")}
              value={service}
              onChange={(event) => {
                setService(event.target.value as ServiceName);
                setProviderId("");
                setModelId("");
              }}
            >
              <option value="tts">{t("Text-to-Speech")}</option>
              <option value="stt">{t("Speech-to-Text")}</option>
            </select>
          </label>
        )}
        <label className="grid gap-1.5 text-[13px] font-medium">
          <span>{t("Configured provider")}</span>
          <select
            data-autofocus
            className={selectClass}
            aria-label={t("Configured provider")}
            value={providerId}
            onChange={(event) => chooseProvider(event.target.value)}
          >
            <option value="">{t("Choose a provider")}</option>
            {visible.map((item) => (
              <option key={item.id} value={item.id}>
                {formatConfiguredProviderName(
                  item.provider,
                  item.name,
                  uiLanguage,
                )}
              </option>
            ))}
          </select>
        </label>
        {source && (
          <div className="flex items-center gap-2 text-[12.5px] text-[var(--muted-foreground)]">
            <ProviderIcon provider={source.provider} size={15} />
            <span className="truncate">
              {formatConfiguredProviderName(
                source.provider,
                source.name,
                uiLanguage,
              )}
            </span>
          </div>
        )}
        <RegistryModelIdField
          label={t("Model ID")}
          value={modelId}
          options={suggestions}
          onChange={chooseModel}
          placeholder={t("Choose a listed model or enter a model ID")}
          disabled={!source}
          required
        />
        <label className="grid gap-1.5 text-[13px] font-medium">
          <span>{t("Display name")}</span>
          <input
            className={inputClass}
            value={name}
            placeholder={value || t("Model ID")}
            onChange={(event) => {
              setNameTouched(true);
              setName(event.target.value);
            }}
          />
        </label>
        {error && (
          <p role="alert" className="text-[12.5px] text-red-600">
            {error}
          </p>
        )}
      </div>
    </Dialog>
  );
}
