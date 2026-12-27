"use client";
// Modified by the Gradus project, 2026.

import { useCallback, useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import {
  InlineNumberSettingRow,
  InlineTextConfirmField,
} from "@/components/settings/InlineSettingField";
import {
  SettingRow,
  SettingSection,
  SettingsPageHeader,
  inputClass,
} from "@/components/settings/shared";
import { useSerializedObjectCommit } from "@/hooks/useSerializedObjectCommit";
import { apiFetch, apiUrl } from "@/core/http/client";
import {
  RuntimeHealthCard,
  TurnCoordinationSettings,
  useRuntimeStatus,
} from "@/features/runtime-status";

type NetworkSettings = {
  backend_port: number;
  frontend_port: number;
  public_api_base: string;
  cors_origins: string[];
};

type NetworkSettingsPayload = {
  settings: NetworkSettings;
  effective: {
    backend_url: string;
    frontend_url: string;
    browser_api_base: string;
    api_base_source: string;
    cors_mode: "explicit" | "permissive";
    cors_origins: string[];
    allow_remote_http_origins: boolean;
  };
  auth: {
    enabled: boolean;
    cookie_secure: boolean;
    cookie_samesite: string;
    cross_site_cookie_ready: boolean;
  };
  restart_required: boolean;
};

function splitOrigins(value: string): string[] {
  return value
    .split(/[,;\n]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function normalizeDraft(payload: NetworkSettingsPayload): NetworkSettings {
  return {
    backend_port: payload.settings.backend_port,
    frontend_port: payload.settings.frontend_port,
    public_api_base: payload.settings.public_api_base || "",
    cors_origins: payload.settings.cors_origins || [],
  };
}

function DetailTile({
  label,
  value,
  tone = "neutral",
}: {
  label: string;
  value: string;
  tone?: "neutral" | "ok" | "warn";
}) {
  const dot =
    tone === "ok"
      ? "bg-emerald-500"
      : tone === "warn"
        ? "bg-amber-500"
        : "bg-[var(--border)]";
  return (
    <div className="rounded-xl border border-[var(--border)]/60 bg-[var(--card)] px-4 py-3">
      <div className="flex items-center gap-2 text-[11px] font-medium text-[var(--muted-foreground)]">
        <span className={`h-1.5 w-1.5 rounded-full ${dot}`} />
        {label}
      </div>
      <div
        className="mt-2 truncate text-[13px] font-medium text-[var(--foreground)]"
        title={value}
      >
        {value || "-"}
      </div>
    </div>
  );
}

export default function NetworkSettingsPage() {
  const { t } = useTranslation();
  const runtime = useRuntimeStatus();
  const apiBasePlaceholder = "https://api.example.com";
  const corsPlaceholder = "https://learn.example.com\nhttp://10.0.0.5:3782";
  const [payload, setPayload] = useState<NetworkSettingsPayload | null>(null);
  const [settings, setSettings] = useState<NetworkSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const { setServerValue, commitWithLatest } =
    useSerializedObjectCommit<NetworkSettings>();

  useEffect(() => {
    let cancelled = false;
    async function load() {
      setLoading(true);
      setError(null);
      try {
        const response = await apiFetch(apiUrl("/api/settings/network"));
        const data = (await response.json().catch(() => ({}))) as
          NetworkSettingsPayload | { detail?: string };
        if (!response.ok) {
          throw new Error(
            "detail" in data && data.detail
              ? data.detail
              : t("Failed to load network settings."),
          );
        }
        if (cancelled) return;
        const next = data as NetworkSettingsPayload;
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

  const commitNetworkPatch = useCallback(
    async (patch: Partial<NetworkSettings>) => {
      await commitWithLatest(async (current) => {
        setError(null);
        const nextSettings: NetworkSettings = { ...current, ...patch };
        const response = await apiFetch(apiUrl("/api/settings/network"), {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(nextSettings),
        });
        const data = (await response.json().catch(() => ({}))) as
          NetworkSettingsPayload | { detail?: string };
        if (!response.ok) {
          throw new Error(
            "detail" in data && data.detail
              ? data.detail
              : t("Failed to save network settings."),
          );
        }
        const next = data as NetworkSettingsPayload;
        const normalized = normalizeDraft(next);
        setPayload(next);
        setSettings(normalized);
        return { saved: normalized };
      });
    },
    [commitWithLatest, t],
  );

  return (
    <div data-tour="tour-network">
      <SettingsPageHeader
        title={t("Network")}
        description={t(
          "Control the browser-facing API URL and CORS origins used by Docker, LAN, and reverse-proxy deployments.",
        )}
      />

      <p className="mb-7 text-[12px] text-[var(--muted-foreground)]">
        {t("Network changes take effect after restart.")}
      </p>

      <div className="mb-7">
        <RuntimeHealthCard
          snapshot={runtime}
          onRefresh={runtime.refresh}
          showDetails
        />
        {runtime.data ? (
          <TurnCoordinationSettings
            value={{
              backendWorkers: runtime.data.workerCount,
              coordinationMode: runtime.data.coordinationMode,
              developmentReload: false,
              leaseTtlSeconds: runtime.data.leaseTtlSeconds,
              recoveryIntervalSeconds: runtime.data.recoveryIntervalSeconds,
            }}
            redisConfigured={runtime.data.redisConfigured}
          />
        ) : null}
      </div>

      {loading && (
        <div className="flex items-center gap-2 text-[13px] text-[var(--muted-foreground)]">
          <Loader2 className="h-4 w-4 animate-spin" />
          {t("Loading network settings...")}
        </div>
      )}

      {!loading && error && (
        <div className="rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-[13px] text-red-600 dark:text-red-300">
          {error}
        </div>
      )}

      {!loading && payload && settings && (
        <>
          <div className="mb-7 grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4">
            <DetailTile
              label={t("Browser API")}
              value={payload.effective.browser_api_base}
              tone="ok"
            />
            <DetailTile
              label={t("CORS mode")}
              value={
                payload.effective.cors_mode === "permissive"
                  ? t("Permissive until auth is enabled")
                  : t("Explicit origins required")
              }
              tone={
                payload.effective.cors_mode === "permissive" ? "ok" : "warn"
              }
            />
            <DetailTile
              label={t("Auth cookie")}
              value={`${payload.auth.cookie_samesite}${
                payload.auth.cookie_secure ? " + Secure" : ""
              }`}
              tone={
                !payload.auth.enabled || payload.auth.cross_site_cookie_ready
                  ? "ok"
                  : "warn"
              }
            />
            <DetailTile
              label={t("Restart")}
              value={t("Required after save")}
              tone="warn"
            />
          </div>

          <SettingSection
            title={t("Runtime ports")}
            description={t(
              "These ports are read during startup. Docker port mappings must match the container-side values.",
            )}
          >
            <InlineNumberSettingRow
              label={t("Backend port")}
              help={t("FastAPI listens on this port.")}
              min={1}
              max={65535}
              value={settings.backend_port}
              onCommit={(n) => commitNetworkPatch({ backend_port: n })}
            />
            <InlineNumberSettingRow
              label={t("Frontend port")}
              help={t("Next.js serves the Web UI on this port.")}
              min={1}
              max={65535}
              value={settings.frontend_port}
              onCommit={(n) => commitNetworkPatch({ frontend_port: n })}
            />
          </SettingSection>

          <SettingSection
            title={t("Browser API base")}
            description={t(
              "Set this when the browser cannot reach the backend through localhost, such as remote Docker or a reverse proxy.",
            )}
          >
            <SettingRow
              title={t("Public API base")}
              description={t(
                "Leave blank for local Docker. Use the externally reachable backend URL, including any proxy path.",
              )}
              control={
                <InlineTextConfirmField
                  ariaLabel={t("Public API base")}
                  placeholder={apiBasePlaceholder}
                  className={`${inputClass} w-[360px] max-w-[48vw]`}
                  value={settings.public_api_base}
                  onCommit={(nextBase) =>
                    commitNetworkPatch({ public_api_base: nextBase })
                  }
                />
              }
            />
          </SettingSection>

          <SettingSection
            title={t("CORS origins")}
            description={t(
              "Only required for authenticated cross-origin deployments. Use frontend origins, not API URLs.",
            )}
          >
            <div className="py-4">
              <InlineTextConfirmField
                multiline
                ariaLabel={t("CORS origins")}
                placeholder={corsPlaceholder}
                className={`${inputClass} min-h-28 resize-y font-mono text-[12.5px] leading-relaxed`}
                value={(settings.cors_origins || []).join("\n")}
                onCommit={(nextText) =>
                  commitNetworkPatch({ cors_origins: splitOrigins(nextText) })
                }
              />
              <p className="mt-2 text-[11.5px] leading-relaxed text-[var(--muted-foreground)]">
                {t(
                  "Comma, semicolon, and newline separators are accepted. Bare host:port values are stored as http://host:port.",
                )}
              </p>
            </div>
          </SettingSection>

          {payload.auth.enabled && !payload.auth.cookie_secure && (
            <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-[12.5px] leading-relaxed text-amber-700 dark:text-amber-300">
              {t(
                "Auth is enabled but secure cookies are off. Cross-site HTTPS deployments should set auth.cookie_secure=true and restart so SameSite=None cookies work in modern browsers.",
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
