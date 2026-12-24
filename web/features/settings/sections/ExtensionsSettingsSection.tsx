// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useState } from "react";
import { Bot, Loader2, Plug, Plus } from "lucide-react";
import { useTranslation } from "react-i18next";

import { OutlineLink } from "@/components/settings/OutlineButton";
import { Toggle } from "@/components/settings/Toggle";
import { SettingsPageHeader } from "@/components/settings/shared";
import { SPACE_MCP_SURFACE } from "@/components/mcp/surface";
import { agentKindLabel } from "@/components/agents/agent-icons";
import { useMcpServers } from "@/hooks/useMcpServers";
import {
  listSubagentConnections,
  type SubagentConnection,
} from "@/lib/subagents-api";

export default function ExtensionsSettingsSection() {
  const { t } = useTranslation();
  const mcp = useMcpServers(SPACE_MCP_SURFACE);
  const [agents, setAgents] = useState<SubagentConnection[]>([]);
  const [agentsLoading, setAgentsLoading] = useState(true);
  const [agentsError, setAgentsError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    void listSubagentConnections()
      .then((rows) => {
        if (!cancelled) setAgents(rows);
      })
      .catch(() => {
        if (!cancelled) {
          setAgents([]);
          setAgentsError(true);
        }
      })
      .finally(() => {
        if (!cancelled) setAgentsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const mcpNames = mcp.serverNames;
  const mcpLoading = mcp.servers === null && !mcp.loadError;

  return (
    <div data-settings-page="ext">
      <SettingsPageHeader title={t("Settings tab extensions")} />

      <section aria-labelledby="user-settings-agents" className="mb-9">
        <h2
          id="user-settings-agents"
          className="mb-2 text-sm font-semibold text-[var(--foreground)]"
        >
          {t("Agents")}
        </h2>
        {agentsLoading ? (
          <div
            role="status"
            className="flex items-center gap-2 py-4 text-sm text-[var(--muted-foreground)]"
          >
            <Loader2 size={16} className="animate-spin" aria-hidden />
            {t("Loading...")}
          </div>
        ) : agentsError ? (
          <p role="alert" className="py-3 text-sm text-[var(--destructive)]">
            {t("Failed to load")}
          </p>
        ) : agents.length === 0 ? (
          <p className="py-4 text-sm text-[var(--muted-foreground)]">
            {t("No connected agents.")}
          </p>
        ) : (
          agents.map((agent) => (
            <div
              key={agent.name}
              className="flex min-w-0 items-center gap-3 border-b border-[color-mix(in_srgb,var(--border)_55%,transparent)] py-3"
            >
              <Bot
                size={17}
                strokeWidth={1.7}
                className="shrink-0 text-[var(--muted-foreground)]"
                aria-hidden
              />
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium text-[var(--foreground)]">
                  {agent.name}
                </div>
                <p className="mt-0.5 truncate text-xs text-[var(--muted-foreground)]">
                  {agentKindLabel(agent.agent_kind)}
                </p>
              </div>
              <OutlineLink href="/agents">
                {t("Manage")}
              </OutlineLink>
            </div>
          ))
        )}
      </section>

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
