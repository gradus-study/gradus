"use client";
// Modified by the Gradus project, 2026.

import { useCallback, useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import { InlineNumberSettingRow } from "@/components/settings/InlineSettingField";
import {
  SettingSection,
  SettingsPageHeader,
} from "@/components/settings/shared";
import { useSerializedObjectCommit } from "@/hooks/useSerializedObjectCommit";
import { apiFetch, apiUrl } from "@/core/http/client";
import { EXTENSION_ENDPOINTS } from "@/lib/settings-extensions";

type AttachmentSettings = {
  max_file_mb: number;
  max_total_mb: number;
  max_chars_per_doc: number;
  max_chars_total: number;
};

type AttachmentSettingsPayload = {
  settings: AttachmentSettings;
  effective: {
    max_file_bytes: number;
    max_total_bytes: number;
    max_chars_per_doc: number;
    max_chars_total: number;
  };
  bounds: {
    max_file_mb: [number, number];
    max_total_mb: [number, number];
    chars: [number, number];
  };
};

function normalizeDraft(
  payload: AttachmentSettingsPayload,
): AttachmentSettings {
  return { ...payload.settings };
}

export default function AttachmentSettingsPage() {
  const { t } = useTranslation();
  const [payload, setPayload] = useState<AttachmentSettingsPayload | null>(
    null,
  );
  const [settings, setSettings] = useState<AttachmentSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const { setServerValue, commitWithLatest } =
    useSerializedObjectCommit<AttachmentSettings>();

  useEffect(() => {
    let cancelled = false;
    async function load() {
      setLoading(true);
      setError(null);
      try {
        const response = await apiFetch(
          apiUrl(EXTENSION_ENDPOINTS["chat-attachments"]),
        );
        const data = (await response.json().catch(() => ({}))) as
          | AttachmentSettingsPayload
          | { detail?: string };
        if (!response.ok) {
          throw new Error(
            "detail" in data && data.detail
              ? data.detail
              : t("Failed to load attachment settings."),
          );
        }
        if (cancelled) return;
        const next = data as AttachmentSettingsPayload;
        const normalized = normalizeDraft(next);
        setServerValue(normalized);
        setPayload(next);
        setSettings(normalized);
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : String(err));
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, [setServerValue, t]);

  const commitField = useCallback(
    async (field: keyof AttachmentSettings, value: number) => {
      await commitWithLatest(async (current) => {
        const candidate = { ...current, [field]: value };
        const response = await apiFetch(
          apiUrl(EXTENSION_ENDPOINTS["chat-attachments"]),
          {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(candidate),
          },
        );
        const data = (await response.json().catch(() => ({}))) as
          | AttachmentSettingsPayload
          | { detail?: string };
        if (!response.ok) {
          throw new Error(
            "detail" in data && data.detail
              ? String(data.detail)
              : t("Failed to save attachment settings."),
          );
        }
        const next = data as AttachmentSettingsPayload;
        const normalized = normalizeDraft(next);
        setPayload(next);
        setSettings(normalized);
        return { saved: normalized };
      });
    },
    [commitWithLatest, t],
  );

  const bounds = payload?.bounds;

  return (
    <div>
      <SettingsPageHeader
        title={t("Attachments")}
        description={t(
          "Upload caps and extraction budgets for chat attachments.",
        )}
      />

      {loading && (
        <div className="flex items-center gap-2 text-[13px] text-[var(--muted-foreground)]">
          <Loader2 className="h-4 w-4 animate-spin" />
          {t("Loading attachment settings...")}
        </div>
      )}

      {!loading && error && (
        <div className="mb-5 rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-[13px] text-red-600 dark:text-red-300">
          {error}
        </div>
      )}

      {!loading && payload && settings && (
        <>
          <SettingSection
            title={t("Size limits")}
            description={t("New limits take effect immediately.")}
          >
            <InlineNumberSettingRow
              label={t("Max file size (MB)")}
              help={t("Largest single file the composer accepts.")}
              min={bounds?.max_file_mb[0] ?? 1}
              max={bounds?.max_file_mb[1] ?? 1024}
              value={settings.max_file_mb}
              onCommit={(n) => commitField("max_file_mb", n)}
            />
            <InlineNumberSettingRow
              label={t("Max total per message (MB)")}
              help={t(
                "Combined size of all attachments on a single message. Never below the per-file cap.",
              )}
              min={bounds?.max_total_mb[0] ?? 1}
              max={bounds?.max_total_mb[1] ?? 2048}
              value={settings.max_total_mb}
              onCommit={(n) => commitField("max_total_mb", n)}
            />
          </SettingSection>

          <SettingSection
            title={t("Extraction budgets")}
            description={t(
              "Documents are converted to text and inlined into the model context. These budgets bound how much text a single file and a whole message may contribute — raise them for large documents, at the cost of context window and tokens.",
            )}
          >
            <InlineNumberSettingRow
              label={t("Max characters per document")}
              help={t(
                "Text extracted beyond this from one file is truncated with a notice.",
              )}
              min={bounds?.chars[0] ?? 10000}
              max={bounds?.chars[1] ?? 5000000}
              step={10000}
              inputWidthClass="w-36"
              value={settings.max_chars_per_doc}
              onCommit={(n) => commitField("max_chars_per_doc", n)}
            />
            <InlineNumberSettingRow
              label={t("Max characters per message")}
              help={t(
                "Total extracted text across all documents on one message.",
              )}
              min={bounds?.chars[0] ?? 10000}
              max={bounds?.chars[1] ?? 5000000}
              step={10000}
              inputWidthClass="w-36"
              value={settings.max_chars_total}
              onCommit={(n) => commitField("max_chars_total", n)}
            />
          </SettingSection>

          <p className="mt-2 text-[11.5px] leading-relaxed text-[var(--muted-foreground)]">
            {t(
              "Note: images are sent to the model provider as-is — provider-side size limits still apply regardless of these caps.",
            )}
          </p>
        </>
      )}
    </div>
  );
}
