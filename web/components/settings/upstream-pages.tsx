// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/components/settings/SettingsPageContent.tsx.
import dynamic from "next/dynamic";

/**
 * The upstream configuration page components, shared by the admin panel
 * (which renders them as its own pages) and the settings shell (which keeps
 * the supported settings pages). Moving the registry here
 * lets both shells reuse the same components without duplicating the lazy
 * imports.
 */
const loading = () => (
  <div
    className="min-h-48 animate-pulse rounded-xl bg-[var(--muted)]/30"
    aria-busy="true"
  />
);

const Usage = dynamic(() => import("@/features/settings/sections/UsageSettingsSection"), { loading });
const DataMigration = dynamic(() => import("@/features/settings/sections/DataMigrationSettingsSection"), { loading });
const DocumentParsing = dynamic(() => import("@/features/settings/sections/DocumentParsingSettingsSection"), { loading });
const Status = dynamic(() => import("./SettingsRuntimePage"), { loading });
const Network = dynamic(() => import("@/features/settings/sections/NetworkSettingsSection"), { loading });
const Workspace = dynamic(() => import("@/features/settings/sections/WorkspaceSettingsSection"), { loading });
const Connections = dynamic(() => import("@/features/settings/sections/models/ConnectionsSettingsSection"), { loading });
const Llm = dynamic(() => import("@/features/settings/sections/models/LlmSettingsSection"), { loading });
const Task = dynamic(() => import("@/features/settings/sections/models/TaskModelsSettingsSection"), { loading });
const Embedding = dynamic(() => import("@/features/settings/sections/models/EmbeddingSettingsSection"), { loading });
const Search = dynamic(() => import("@/features/settings/sections/models/SearchSettingsSection"), { loading });
const Tts = dynamic(() => import("@/features/settings/sections/models/TtsSettingsSection"), { loading });
const Stt = dynamic(() => import("@/features/settings/sections/models/SttSettingsSection"), { loading });
const Tools = dynamic(() => import("@/features/settings/sections/ToolsSettingsSection"), { loading });
const Capabilities = dynamic(() => import("@/features/settings/sections/CapabilitiesSettingsSection"), { loading });
const Attachments = dynamic(() => import("@/features/settings/sections/AttachmentsSettingsSection"), { loading });
const Voice = dynamic(() => import("@/features/settings/sections/models/VoiceSettingsSection"), { loading });
const Agent = dynamic(
  () => import("./SubagentSettingsEditor").then((module) => module.SubagentSettingsEditor),
  { loading },
);

export const UPSTREAM_PAGES: Record<string, React.ComponentType> = {
  "data-migration": DataMigration,
  "document-parsing": DocumentParsing,
  voice: Voice,
  status: Status,
  usage: Usage,
  network: Network,
  workspace: Workspace,
  connections: Connections,
  llm: Llm,
  "task-models": Task,
  embedding: Embedding,
  search: Search,
  tts: Tts,
  stt: Stt,
  tools: Tools,
  capabilities: Capabilities,
  attachments: Attachments,
};

export const AGENT_KINDS = {
  "agent-claude-code": "claude_code",
  "agent-codex": "codex",
  "agent-grok": "grok",
  "agent-antigravity": "antigravity",
  "agent-kimi": "kimi",
  "agent-opencode": "opencode",
  "agent-mimo": "mimo",
  "agent-hermes": "hermes",
  "agent-hermes-remote": "hermes_remote",
  "agent-openclaw": "openclaw",
  "agent-deepseek-harness": "deepseek_harness",
} as const;

export function UpstreamPage({ pageKey }: { pageKey: string }) {
  const Component = UPSTREAM_PAGES[pageKey];
  const kind = AGENT_KINDS[pageKey as keyof typeof AGENT_KINDS];
  if (Component) return <Component key={pageKey} />;
  if (kind) return <Agent key={pageKey} kind={kind} />;
  return null;
}
