"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useId } from "react";
import { ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import { ImmediateSelect } from "@/components/settings/InlineSettingField";
import { selectClass } from "@/components/settings/shared";
import type {
  ApiFormat,
  ProviderServiceOverrides,
  ServiceName,
} from "@/lib/model-catalog-types";
import {
  PROVIDER_SERVICES,
  SERVICE_TITLES,
} from "@/lib/provider-registry";
import { useProviderAdvanced } from "./use-provider-advanced";

const PROTOCOL_LABELS: Record<ApiFormat, string> = {
  auto: "Auto",
  openai_chat: "OpenAI Chat Completions",
  openai_responses: "OpenAI Responses",
  anthropic: "Anthropic Messages",
};

/**
 * The advanced panel shared by a saved provider row and the add dialog.
 *
 * Both places edit the same three things, so both get the same layout: a
 * label column, a deliberately narrow protocol select, and service tags that
 * start from the adapter table until the user changes one.
 */
export function ProviderAdvancedFields({
  apiFormat,
  apiFormats,
  onApiFormatChange,
  overrides,
  autoServices,
  onOverridesChange,
  onOverridesUpdate,
  bindingFor,
}: {
  apiFormat: ApiFormat;
  /** Formats this vendor offers; omitted means every format is available. */
  apiFormats?: readonly string[];
  onApiFormatChange: (format: ApiFormat) => Promise<void> | void;
  overrides: ProviderServiceOverrides;
  autoServices: readonly ServiceName[];
  onOverridesChange: (next: ProviderServiceOverrides) => void;
  onOverridesUpdate?: (
    updater: (current: ProviderServiceOverrides) => ProviderServiceOverrides,
  ) => void;
  bindingFor?: (service: ServiceName) => string | undefined;
}) {
  const { t } = useTranslation();
  const protocolId = useId();
  const { manual, selected, toggleService, resetAuto } = useProviderAdvanced({
    overrides,
    autoServices,
    bindingFor,
    onOverridesChange,
    onOverridesUpdate,
  });

  const formats = Object.entries(PROTOCOL_LABELS).filter(
    ([key]) => !apiFormats || apiFormats.includes(key),
  );

  return (
    <details className="group">
      <summary className="flex cursor-pointer select-none list-none items-center gap-1 border-b border-[var(--border)] pb-2 text-[13px] font-medium [&::-webkit-details-marker]:hidden">
        <ChevronRight
          size={14}
          aria-hidden
          className="transition-transform group-open:rotate-90"
        />
        {t("Advanced")}
      </summary>
      <div className="mt-3 space-y-3">
        <div className="grid grid-cols-[8rem_minmax(0,1fr)] items-center gap-x-3 gap-y-2.5">
          <label
            htmlFor={protocolId}
            className="text-[13px] font-medium"
          >
            {t("Interface protocol")}
          </label>
          <ImmediateSelect
            id={protocolId}
            className={`${selectClass} max-w-full`}
            style={{ width: 220 }}
            value={apiFormat}
            onCommit={(next) => onApiFormatChange(next as ApiFormat)}
          >
            {formats.map(([key, label]) => (
              <option key={key} value={key}>
                {t(label)}
              </option>
            ))}
          </ImmediateSelect>
          <span className="text-[13px] font-medium">{t("Service type")}</span>
          <div
            role="group"
            aria-label={t("Service type")}
            className="flex flex-wrap gap-1.5"
          >
            {PROVIDER_SERVICES.map((service) => {
              const pressed = selected.includes(service);
              return (
                <button
                  key={service}
                  type="button"
                  aria-pressed={pressed}
                  onClick={() => toggleService(service)}
                  className={`rounded-md border px-2.5 py-1 text-[12.5px] transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-[var(--ring)] ${
                    pressed
                      ? "border-[var(--primary)] bg-[var(--primary)] text-[var(--primary-foreground)]"
                      : "border-[var(--border)] hover:bg-[var(--accent)]"
                  }`}
                >
                  {t(SERVICE_TITLES[service])}
                </button>
              );
            })}
          </div>
        </div>
        <p className="text-[11.5px] text-[var(--muted-foreground)]">
          {manual
            ? t("Manually configured")
            : t("Detected from built-in adapters")}
          {manual && (
            <>
              {" · "}
              <button
                type="button"
                onClick={resetAuto}
                className="underline underline-offset-4 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
              >
                {t("Restore auto")}
              </button>
            </>
          )}
        </p>
      </div>
    </details>
  );
}
