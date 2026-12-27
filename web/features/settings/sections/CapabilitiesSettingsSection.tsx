"use client";
// Modified by the Gradus project, 2026.

import { useCallback, useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useSerializedObjectCommit } from "@/hooks/useSerializedObjectCommit";
import { apiFetch, apiUrl } from "@/core/http/client";
import { EXTENSION_ENDPOINTS } from "@/lib/settings-extensions";
import {
  ImmediateToggleSettingRow,
  InlineNumberSettingRow,
} from "@/components/settings/InlineSettingField";
import {
  SettingSection,
  SettingsPageHeader,
} from "@/components/settings/shared";

// ── Shape mirrors deeptutor/services/config/capabilities_settings.py ──────

interface SimpleLLMBlock {
  temperature: number;
  max_tokens: number;
}

interface ChatBlock {
  temperature: number;
  max_rounds: number;
  stage_budgets: {
    exploring: number;
    responding: number;
  };
}

interface ResearchExtras {
  researching: {
    note_agent_mode: string;
    tool_timeout: number;
    tool_max_retries: number;
    paper_search_years_limit: number;
  };
}

interface CapabilitiesSettingsDTO {
  chat: ChatBlock;
  solve: SimpleLLMBlock;
  research: SimpleLLMBlock & ResearchExtras;
}

function isValidCapabilitiesDTO(
  value: unknown,
): value is CapabilitiesSettingsDTO {
  if (!value || typeof value !== "object") return false;
  const v = value as Record<string, unknown>;
  const chat = v.chat as Record<string, unknown> | undefined;
  const solve = v.solve as Record<string, unknown> | undefined;
  return (
    !!chat &&
    typeof chat.temperature === "number" &&
    typeof chat.max_rounds === "number" &&
    !!chat.stage_budgets &&
    !!solve &&
    typeof solve.temperature === "number" &&
    typeof solve.max_tokens === "number" &&
    !!v.research
  );
}

export default function CapabilitiesSettingsPage() {
  const { t } = useTranslation();
  const [settings, setSettings] = useState<CapabilitiesSettingsDTO | null>(
    null,
  );
  const [loadError, setLoadError] = useState<string | null>(null);
  const { setServerValue, commitWithLatest } =
    useSerializedObjectCommit<CapabilitiesSettingsDTO>();

  const load = useCallback(async () => {
    try {
      const res = await apiFetch(apiUrl(EXTENSION_ENDPOINTS.capabilities));
      if (!res.ok) {
        setLoadError(
          t(
            "Failed to load capability settings (HTTP {{status}}). Make sure the backend is running the latest build — the /api/capabilities/settings endpoint was added in this release.",
            { status: res.status },
          ),
        );
        return;
      }
      const data: unknown = await res.json();
      if (!isValidCapabilitiesDTO(data)) {
        setLoadError(
          t(
            "The backend returned an unexpected payload for /api/capabilities/settings. Restart the backend to pick up the latest schema.",
          ),
        );
        return;
      }
      setServerValue(data);
      setSettings(data);
      setLoadError(null);
    } catch (err) {
      setLoadError(
        err instanceof Error
          ? err.message
          : t("Failed to load capability settings."),
      );
    }
  }, [setServerValue, t]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void load();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [load]);

  const commitSettings = useCallback(
    async (
      updater: (current: CapabilitiesSettingsDTO) => CapabilitiesSettingsDTO,
    ) => {
      await commitWithLatest(async (current) => {
        const next = updater(current);
        const res = await apiFetch(apiUrl(EXTENSION_ENDPOINTS.capabilities), {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(next),
        });
        if (!res.ok) {
          throw new Error(
            t("Failed to save capability settings (HTTP {{status}})", {
              status: res.status,
            }),
          );
        }
        const data: unknown = await res.json();
        if (!isValidCapabilitiesDTO(data)) {
          throw new Error(
            t("Backend returned an unexpected payload after save."),
          );
        }
        setSettings(data);
        return { saved: data };
      });
    },
    [commitWithLatest, t],
  );

  function commitChat<K extends keyof ChatBlock>(key: K, value: ChatBlock[K]) {
    return commitSettings((current) => ({
      ...current,
      chat: { ...current.chat, [key]: value },
    }));
  }

  function commitStageBudget(
    stage: keyof ChatBlock["stage_budgets"],
    value: number,
  ) {
    return commitSettings((current) => ({
      ...current,
      chat: {
        ...current.chat,
        stage_budgets: { ...current.chat.stage_budgets, [stage]: value },
      },
    }));
  }

  function commitSimple(
    cap: "solve",
    value: Partial<SimpleLLMBlock>,
  ) {
    return commitSettings((current) => ({
      ...current,
      [cap]: { ...current[cap], ...value },
    }));
  }

  function commitResearch(value: Partial<SimpleLLMBlock>) {
    return commitSettings((current) => ({
      ...current,
      research: { ...current.research, ...value },
    }));
  }

  function commitResearching(value: Partial<ResearchExtras["researching"]>) {
    return commitSettings((current) => ({
      ...current,
      research: {
        ...current.research,
        researching: { ...current.research.researching, ...value },
      },
    }));
  }

  if (loadError) {
    return (
      <div className="grid h-[60vh] place-items-center px-6">
        <div className="max-w-xl rounded-lg border border-[var(--border)] bg-[var(--background)] p-4 text-[13px] text-[var(--muted-foreground)]">
          <div className="mb-2 font-medium text-[var(--foreground)]">
            {t("Couldn't load capability settings")}
          </div>
          <div>{loadError}</div>
          <button
            type="button"
            onClick={() => void load()}
            className="mt-3 rounded-md border border-[var(--border)] bg-[var(--card)] px-3 py-1 text-[12px] hover:bg-[var(--muted)]"
          >
            {t("Retry")}
          </button>
        </div>
      </div>
    );
  }

  if (!settings) {
    return (
      <div className="grid h-[60vh] place-items-center text-[13px] text-[var(--muted-foreground)]">
        <Loader2 className="h-4 w-4 animate-spin" />
      </div>
    );
  }

  return (
    <div data-tour="tour-capabilities">
      <SettingsPageHeader
        title={t("Capabilities")}
        description={t("Per-capability LLM parameters and runtime knobs.")}
      />

      <SettingSection
        title={t("Chat")}
        description={t(
          "Exploring agent loop followed by a respond stage. Stage budgets cap max_tokens per LLM round.",
        )}
      >
        <InlineNumberSettingRow
          label={t("Temperature")}
          help={t("Sampling temperature shared across every chat stage.")}
          value={settings.chat.temperature}
          onCommit={(n) => commitChat("temperature", n)}
          min={0}
          max={2}
          step={0.05}
          isFloat
        />
        <InlineNumberSettingRow
          label={t("Max rounds")}
          help={t(
            "Hard cap on exploring-loop LLM rounds per turn. A round without tool calls ends the loop early.",
          )}
          value={settings.chat.max_rounds}
          onCommit={(n) => commitChat("max_rounds", n)}
          min={1}
          max={50}
        />
        <InlineNumberSettingRow
          label={t("Exploring (max tokens)")}
          help={t("Budget per exploring-loop round (notes + tool calls).")}
          value={settings.chat.stage_budgets.exploring}
          onCommit={(n) => commitStageBudget("exploring", n)}
          min={256}
          max={200000}
          step={100}
        />
        <InlineNumberSettingRow
          label={t("Responding (max tokens)")}
          help={t("Budget for the final user-facing response.")}
          value={settings.chat.stage_budgets.responding}
          onCommit={(n) => commitStageBudget("responding", n)}
          min={256}
          max={200000}
          step={100}
        />
      </SettingSection>

      <SettingSection title={t("Reason")}>
        <InlineNumberSettingRow
          label={t("Temperature")}
          value={settings.solve.temperature}
          onCommit={(n) => commitSimple("solve", { temperature: n })}
          min={0}
          max={2}
          step={0.05}
          isFloat
        />
        <InlineNumberSettingRow
          label={t("Max tokens")}
          value={settings.solve.max_tokens}
          onCommit={(n) => commitSimple("solve", { max_tokens: n })}
          min={256}
          max={200000}
          step={100}
        />
      </SettingSection>

      <SettingSection
        title={t("Research")}
        description={t(
          "Deep research pipeline. Iteration count is controlled per request via the depth selector (quick / standard / deep / manual) in the chat input, not here.",
        )}
      >
        <InlineNumberSettingRow
          label={t("Temperature")}
          value={settings.research.temperature}
          onCommit={(n) => commitResearch({ temperature: n })}
          min={0}
          max={2}
          step={0.05}
          isFloat
        />
        <InlineNumberSettingRow
          label={t("Max tokens")}
          value={settings.research.max_tokens}
          onCommit={(n) => commitResearch({ max_tokens: n })}
          min={256}
          max={200000}
          step={100}
        />
        <InlineNumberSettingRow
          label={t("Tool timeout (s)")}
          help={t("Per-tool wall-clock timeout for the researching phase.")}
          value={settings.research.researching.tool_timeout}
          onCommit={(n) => commitResearching({ tool_timeout: n })}
          min={1}
          max={600}
        />
        <InlineNumberSettingRow
          label={t("Tool max retries")}
          value={settings.research.researching.tool_max_retries}
          onCommit={(n) => commitResearching({ tool_max_retries: n })}
          min={0}
          max={10}
        />
        <InlineNumberSettingRow
          label={t("Paper search years limit")}
          help={t("How far back paper search will scan.")}
          value={settings.research.researching.paper_search_years_limit}
          onCommit={(n) => commitResearching({ paper_search_years_limit: n })}
          min={1}
          max={50}
        />
      </SettingSection>

    </div>
  );
}
