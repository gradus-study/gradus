// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { Loader2, Plug, Plus } from "lucide-react";
import { useTranslation } from "react-i18next";

import { OutlineLink } from "@/components/settings/OutlineButton";
import { Toggle } from "@/components/settings/Toggle";
import { SettingsPageHeader } from "@/components/settings/shared";
import { SPACE_MCP_SURFACE } from "@/components/mcp/surface";
import { useMcpServers } from "@/hooks/useMcpServers";

export default function ExtensionsSettingsSection() {
  const { t } = useTranslation();
  const mcp = useMcpServers(SPACE_MCP_SURFACE);
  const mcpNames = mcp.serverNames;
  const mcpLoading = mcp.servers === null && !mcp.loadError;

  return (
    <div data-settings-page="ext">
      <SettingsPageHeader title={t("Settings tab extensions")} />

      <section aria-labelledby="user-settings-mcp">
        <div className="mb-2 flex items-center justify-between gap-4">
          <h2
            id="user-settings-mcp"
            className="text-sm font-semibold text-[var(--foreground)]"
          >
            {t("MCP services")}
          </h2>
          {/* /api/space/mcp is auth-gated, not admin-gated: every account may
              add its own remote MCP servers, so the add link stays for
              students too. */}
          <OutlineLink href="/space/mcp" icon={<Plus size={13} aria-hidden />}>
            {t("Add MCP service")}
          </OutlineLink>
        </div>
        {mcp.loadError && (
          <p role="alert" className="py-3 text-sm text-[var(--destructive)]">
            {t("Failed to load MCP servers")}: {mcp.loadError}
          </p>
        )}
        {mcp.saveError && (
          <p role="alert" className="py-3 text-sm text-[var(--destructive)]">
            {t("Failed to save")}: {mcp.saveError}
          </p>
        )}
        {mcpLoading ? (
          <div
            role="status"
            className="flex items-center gap-2 py-4 text-sm text-[var(--muted-foreground)]"
          >
            <Loader2 size={16} className="animate-spin" aria-hidden />
            {t("Loading...")}
          </div>
        ) : mcpNames.length === 0 ? (
          <p className="py-4 text-sm text-[var(--muted-foreground)]">
            {t("No MCP services connected.")}
          </p>
        ) : (
          mcpNames.map((name) => {
            const server = mcp.servers?.[name];
            return (
              <div
                key={name}
                className="flex min-w-0 items-center gap-3 border-b border-[color-mix(in_srgb,var(--border)_55%,transparent)] py-3"
              >
                <Plug
                  size={17}
                  strokeWidth={1.7}
                  className="shrink-0 text-[var(--muted-foreground)]"
                  aria-hidden
                />
                <span className="min-w-0 flex-1 truncate text-sm font-medium text-[var(--foreground)]">
                  {name}
                </span>
                <Toggle
                  checked={Boolean(server?.enabled)}
                  disabled={mcp.saving || !server}
                  label={t("Enable {{name}}", { name })}
                  onChange={() => void mcp.toggleEnabled(name)}
                />
              </div>
            );
          })
        )}
      </section>
    </div>
  );
}
