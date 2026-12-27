// Modified by the Gradus project, 2026.
"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2, Loader2, XCircle } from "lucide-react";
import { useTranslation } from "react-i18next";

import {
  FieldSaveStatus,
  useFieldSaveFeedback,
} from "@/components/settings/InlineSettingField";
import {
  SettingRow,
  SettingSection,
  SettingsPageHeader,
} from "@/components/settings/shared";
import { apiFetch, apiUrl } from "@/core/http/client";
import { createSerialQueue } from "@/lib/serial-queue";
import { ImageDescriptionModelSetting } from "./ImageDescriptionModelSetting";

type EngineMeta = {
  id: string;
  name: string;
  description: string;
  needs_local_models: boolean;
  available: boolean;
};

type Readiness = { ready: boolean; reason: string; message: string };

type DocumentParsingPayload = {
  engine: string;
  image_description_model?: { profile_id: string; model_id: string } | null;
  engines: Record<string, Record<string, unknown>>;
  available_engines: EngineMeta[];
  readiness: Record<string, Readiness>;
};

// Engine names and descriptions are returned by the backend so unknown or
// future engines can still render. Known descriptions use locale keys to keep
// the settings page translated without changing the API metadata contract.
const ENGINE_NAME_KEYS: Record<string, string> = {
  text_only: "Text-only",
};

const ENGINE_DESCRIPTION_KEYS: Record<string, string> = {
  text_only:
    "Built-in plain text extraction for PDF/Office/text files. No optional parser package, no model download, no layout structure.",
};

export default function DocumentParsingSettingsPage() {
  const { t } = useTranslation();
  const [data, setData] = useState<DocumentParsingPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const engineFeedback = useFieldSaveFeedback();
  const putQueueRef = useRef<ReturnType<typeof createSerialQueue> | null>(null);
  if (!putQueueRef.current) putQueueRef.current = createSerialQueue();
  const serverEngineRef = useRef<string | null>(null);
  const engineOpRef = useRef(0);

  const load = useCallback(async () => {
    setError(null);
    try {
      const response = await apiFetch(apiUrl("/api/settings/document-parsing"));
      const payload = (await response.json().catch(() => ({}))) as
        | DocumentParsingPayload
        | { detail?: string };
      if (!response.ok) {
        throw new Error(
          "detail" in payload && payload.detail
            ? payload.detail
            : t("Failed to load document parsing settings."),
        );
      }
      const loaded = payload as DocumentParsingPayload;
      serverEngineRef.current = loaded.engine;
      setData(loaded);
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      return false;
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
  }, [load]);

  const availableEngines = data?.available_engines ?? [];

  const putDocumentParsing = (body: Record<string, unknown>) =>
    putQueueRef.current!(async () => {
      const response = await apiFetch(
        apiUrl("/api/settings/document-parsing"),
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        },
      );
      const payload = (await response.json().catch(() => ({}))) as
        | DocumentParsingPayload
        | { detail?: string };
      if (!response.ok) {
        throw new Error(
          "detail" in payload && payload.detail
            ? payload.detail
            : t("Failed to save document parsing settings."),
        );
      }
      const saved = payload as DocumentParsingPayload;
      serverEngineRef.current = saved.engine;
      setData(saved);
    });

  return (
    <div>
      <SettingsPageHeader
        title={t("Document Parsing")}
        description={t(
          "Built-in plain text extraction for PDF, Office, and text files. No optional parser package, model download, OCR, or layout reconstruction.",
        )}
      />

      {loading && (
        <div className="flex items-center gap-2 text-[13px] text-[var(--muted-foreground)]">
          <Loader2 className="h-4 w-4 animate-spin" />
          {t("Loading...")}
        </div>
      )}

      {!loading && error && (
        <div role="alert" className="mb-5 rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-[13px] text-red-600 dark:text-red-300">
          {error}
        </div>
      )}

      {!loading && data && (
        <>
          <ImageDescriptionModelSetting
            value={data.image_description_model ?? null}
            disabled={false}
            onChange={(selection) =>
              putDocumentParsing({ image_description_model: selection })
            }
          />
          <section className="mb-10">
            <header className="mb-3">
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-[15px] font-semibold tracking-tight text-[var(--foreground)]">
                  {t("Engine")}
                </h2>
                <FieldSaveStatus feedback={engineFeedback.feedback} />
              </div>
              <p className="mt-1 text-[12.5px] leading-relaxed text-[var(--muted-foreground)]">
                {t(
                  "Built-in plain text extraction for PDF, Office, and text files. No optional parser package, model download, OCR, or layout reconstruction.",
                )}
              </p>
            </header>
            <div className="flex flex-col gap-2">
              {availableEngines.map((engine) => {
                const active = engine.id === data.engine;
                const nameKey = ENGINE_NAME_KEYS[engine.id];
                const descriptionKey = ENGINE_DESCRIPTION_KEYS[engine.id];
                return (
                  <button
                    key={engine.id}
                    type="button"
                    disabled={engineFeedback.feedback.status === "saving"}
                    onClick={() => {
                      if (active) return;
                      const opId = ++engineOpRef.current;
                      setData((curr) =>
                        curr ? { ...curr, engine: engine.id } : curr,
                      );
                      void engineFeedback.runSave(
                        () => putDocumentParsing({ engine: engine.id }),
                        {
                          onErrorRevert: () => {
                            if (engineOpRef.current !== opId) return;
                            const confirmed = serverEngineRef.current;
                            if (!confirmed) return;
                            setData((curr) =>
                              curr && curr.engine === engine.id
                                ? { ...curr, engine: confirmed }
                                : curr,
                            );
                          },
                        },
                      );
                    }}
                    className={`flex items-start justify-between gap-4 rounded-xl border px-4 py-3 text-left transition-colors disabled:opacity-60 ${
                      active
                        ? "border-[var(--foreground)] bg-[var(--card)]"
                        : "border-[var(--border)] hover:border-[var(--foreground)]/40"
                    }`}
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-[13px] font-medium text-[var(--foreground)]">
                          {nameKey ? t(nameKey) : engine.name}
                        </span>
                        {active && (
                          <span className="rounded-full bg-[var(--foreground)] px-2 py-0.5 text-[10px] font-medium text-[var(--background)]">
                            {t("Active")}
                          </span>
                        )}
                        {!engine.available && (
                          <span className="rounded-full border border-[var(--border)] px-2 py-0.5 text-[10px] text-[var(--muted-foreground)]">
                            {t("Not installed")}
                          </span>
                        )}
                      </div>
                      <p className="mt-1 text-[12px] text-[var(--muted-foreground)]">
                        {descriptionKey
                          ? t(descriptionKey)
                          : engine.description}
                      </p>
                    </div>
                  </button>
                );
              })}
            </div>
          </section>

          {data.engine === "text_only" && <TextOnlyPanel />}

        </>
      )}
    </div>
  );
}

function TextOnlyPanel() {
  const { t } = useTranslation();
  return (
    <SettingSection
      title={t("Text-only")}
      description={t(
        "Built-in plain text extraction for PDF, Office, and text files. No optional parser package, model download, OCR, or layout reconstruction.",
      )}
    >
      <SettingRow
        title={t("Model status")}
        control={
          <ReadinessBadge
            readiness={{ ready: true, reason: "ready", message: "" }}
          />
        }
      />
    </SettingSection>
  );
}

function ReadinessBadge({ readiness }: { readiness?: Readiness }) {
  const { t } = useTranslation();
  if (!readiness) return null;
  return (
    <span
      className={`inline-flex items-center gap-1 text-[12px] ${
        readiness.ready
          ? "text-emerald-600 dark:text-emerald-400"
          : "text-amber-600 dark:text-amber-400"
      }`}
    >
      {readiness.ready ? (
        <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
      ) : (
        <XCircle className="h-3.5 w-3.5 shrink-0" />
      )}
      {readiness.ready ? t("Ready to parse.") : t(readiness.message)}
    </span>
  );
}
