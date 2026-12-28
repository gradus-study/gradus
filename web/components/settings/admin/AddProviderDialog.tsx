"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useState } from "react";
import { Search } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Dialog, Button } from "@/shared/ui";
import ProviderIcon from "@/components/common/ProviderIcon";
import { CodexOAuthCard } from "@/components/settings/CodexOAuthCard";
import { CodeBuddyAuthCard } from "@/components/settings/CodeBuddyAuthCard";
import { inputClass } from "@/components/settings/shared";
import { formatProviderLabel } from "@/lib/provider-branding";
import { randomUuid } from "@/core/random-uuid";
import type {
  ApiFormat,
  ProviderServiceOverrides,
} from "@/lib/model-catalog-types";
import {
  PROVIDER_FILTERS,
  newProviderEdit,
  providerChoiceAutoServices,
  providerMatchesFilter,
  validProviderAddress,
  type ProviderChoice,
  type ProviderFilter,
} from "@/features/settings/admin/provider-admin";
import { ProviderAdvancedFields } from "@/features/settings/admin/ProviderAdvancedFields";
import type { RegistryEdit } from "@/lib/provider-registry";

/**
 * Two steps in one small dialog: pick a vendor, then type the one thing the
 * vendor cannot know — where this account lives and how it authenticates.
 * The whole vendor card wall is gone; the list is one column and the common
 * four sit at its head.
 */
export function AddProviderDialog({
  open,
  choices,
  saving,
  error,
  onClose,
  onSave,
}: {
  open: boolean;
  choices: ProviderChoice[];
  saving: boolean;
  error?: string | null;
  onClose: () => void;
  onSave: (edit: RegistryEdit) => Promise<boolean>;
}) {
  // Mounted only while open so a cancelled dialog never keeps the previous
  // step, query or typed key for the next one.
  if (!open) return null;
  return (
    <AddProviderFlow
      choices={choices}
      saving={saving}
      error={error}
      onClose={onClose}
      onSave={onSave}
    />
  );
}

function AddProviderFlow({
  choices,
  saving,
  error,
  onClose,
  onSave,
}: {
  choices: ProviderChoice[];
  saving: boolean;
  error?: string | null;
  onClose: () => void;
  onSave: (edit: RegistryEdit) => Promise<boolean>;
}) {
  const { t, i18n } = useTranslation();
  const uiLanguage = i18n?.resolvedLanguage ?? i18n?.language ?? "en";
  const [step, setStep] = useState<1 | 2>(1);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<ProviderFilter | null>(null);
  const [vendor, setVendor] = useState("");
  const [name, setName] = useState("");
  const [address, setAddress] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [apiFormat, setApiFormat] = useState<ApiFormat>("auto");
  const [serviceOverrides, setServiceOverrides] =
    useState<ProviderServiceOverrides>({});

  const label = (choice: ProviderChoice) =>
    choice.value === "custom"
      ? t("Custom")
      : formatProviderLabel(choice.value, choice.label, uiLanguage);
  const selected = choices.find((choice) => choice.value === vendor);
  const custom = vendor === "custom";
  const oauth = selected?.auth_mode === "oauth";
  const visible = choices.filter(
    (choice) =>
      providerMatchesFilter(choice, filter) &&
      `${label(choice)} ${choice.value}`
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  const defaultUrl =
    selected?.base_urls?.[
      (selected.default_api_format ?? "auto") as ApiFormat
    ] ??
    selected?.base_url ??
    "";
  const addressError =
    address.trim() && !validProviderAddress(address.trim())
      ? t("Enter a valid HTTP or HTTPS provider address.")
      : "";

  const choose = (choice: ProviderChoice) => {
    setVendor(choice.value);
    setApiFormat(
      (choice.default_api_format as ApiFormat | undefined) ?? "auto",
    );
    setServiceOverrides({});
    setStep(2);
  };

  const valid =
    Boolean(selected) &&
    (!custom ||
      (Boolean(name.trim()) && validProviderAddress(address.trim()))) &&
    (!address.trim() || validProviderAddress(address.trim()));

  const submit = async () => {
    if (!selected || !valid) return;
    await onSave(
      newProviderEdit({
        id: `conn-${randomUuid()}`,
        name: custom ? name.trim() : selected.label,
        provider: selected.value,
        baseUrl: address.trim(),
        apiKey,
        apiFormat,
        sourceService: selected.services[0],
        serviceOverrides,
      }),
    );
  };

  const footer =
    step === 1 ? (
      <>
        <Button variant="secondary" onClick={onClose}>
          {t("Cancel")}
        </Button>
      </>
    ) : oauth ? (
      <Button variant="secondary" onClick={onClose}>
        {t("Cancel")}
      </Button>
    ) : (
      <>
        <Button
          variant="ghost"
          onClick={() => {
            setStep(1);
          }}
        >
          {t("Back")}
        </Button>
        <Button
          loading={saving}
          disabled={!valid}
          onClick={() => void submit()}
        >
          {t("Finish")}
        </Button>
      </>
    );

  return (
    <Dialog
      open
      title={t("Add provider")}
      size="sm"
      busy={saving}
      onClose={() => {
        if (!saving) onClose();
      }}
      footer={footer}
    >
      {step === 1 ? (
        <div className="space-y-3">
          <div className="relative">
            <Search
              size={14}
              aria-hidden
              className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--muted-foreground)]"
            />
            <input
              type="search"
              data-autofocus
              className={`${inputClass} pl-8`}
              aria-label={t("Search providers")}
              placeholder={t("Search providers")}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>
          <div
            role="group"
            aria-label={t("Service type")}
            className="flex flex-wrap gap-1.5"
          >
            {PROVIDER_FILTERS.map((item) => (
              <button
                key={item.id}
                type="button"
                aria-pressed={filter === item.id}
                onClick={() =>
                  setFilter((current) =>
                    current === item.id ? null : item.id,
                  )
                }
                className={`rounded-full border px-3 py-1 text-[12.5px] transition-colors ${
                  filter === item.id
                    ? "border-[var(--foreground)] bg-[var(--foreground)] text-[var(--background)]"
                    : "border-[var(--border)] hover:bg-[var(--accent)]"
                }`}
              >
                {t(item.label)}
              </button>
            ))}
          </div>
          <ul
            aria-label={t("Provider")}
            className="max-h-[min(22rem,48dvh)] divide-y divide-[var(--border)] overflow-y-auto rounded-xl border border-[var(--border)]"
          >
            {visible.map((choice) => (
              <li key={choice.value}>
                <button
                  type="button"
                  onClick={() => choose(choice)}
                  className="flex min-h-11 w-full items-center gap-2.5 px-3 py-2 text-left text-[13.5px] transition-colors hover:bg-[var(--accent)] focus-visible:bg-[var(--accent)] focus-visible:outline-hidden"
                >
                  <ProviderIcon provider={choice.value} size={18} />
                  <span className="min-w-0 flex-1 truncate">
                    {label(choice)}
                  </span>
                </button>
              </li>
            ))}
          </ul>
          {!visible.length && (
            <p
              role="status"
              className="py-2 text-[13px] text-[var(--muted-foreground)]"
            >
              {t("Nothing here yet")}
            </p>
          )}
        </div>
      ) : (
        <div className="space-y-4">
          <div className="flex items-center gap-2.5 text-[14px] font-medium">
            <ProviderIcon provider={selected?.value ?? vendor} size={20} />
            <span className="min-w-0 truncate">
              {selected ? label(selected) : ""}
            </span>
          </div>
          {oauth ? (
            vendor === "codebuddy" ? (
              <CodeBuddyAuthCard />
            ) : (
              <CodexOAuthCard />
            )
          ) : (
            <>
              {custom && (
                <label className="grid gap-1.5 text-[13px] font-medium">
                  <span>{t("Name")}</span>
                  <input
                    data-autofocus
                    className={inputClass}
                    value={name}
                    onChange={(event) => setName(event.target.value)}
                  />
                </label>
              )}
              <label className="grid gap-1.5 text-[13px] font-medium">
                <span>{t("Address")}</span>
                <input
                  className={inputClass}
                  value={address}
                  placeholder={defaultUrl}
                  onChange={(event) => setAddress(event.target.value)}
                />
                {addressError && (
                  <span role="alert" className="text-[12px] font-normal text-red-600">
                    {addressError}
                  </span>
                )}
              </label>
              <label className="grid gap-1.5 text-[13px] font-medium">
                <span>{t("API key")}</span>
                <input
                  type="password"
                  autoComplete="off"
                  className={inputClass}
                  value={apiKey}
                  onChange={(event) => setApiKey(event.target.value)}
                />
              </label>
              <ProviderAdvancedFields
                apiFormat={apiFormat}
                apiFormats={selected?.api_formats}
                onApiFormatChange={setApiFormat}
                overrides={serviceOverrides}
                autoServices={providerChoiceAutoServices(selected)}
                bindingFor={(service) =>
                  selected &&
                  (selected.services.includes(service) ||
                    service === "llm" ||
                    service === "search")
                    ? selected.value
                    : "custom"
                }
                onOverridesChange={setServiceOverrides}
              />
              {error && (
                <p role="alert" className="text-[12.5px] text-red-600">
                  {error}
                </p>
              )}
            </>
          )}
        </div>
      )}
    </Dialog>
  );
}
