// Modified by the Gradus project, 2026.
// MIT-licensed project file (not derived from DeepTutor sources).

export type GrantPayload = {
  version: number;
  user_id: string;
  models: {
    llm: Array<Record<string, unknown>>;
  };
  knowledge_bases: Array<Record<string, unknown>>;
  skills: Array<Record<string, unknown>>;
  /** null = default (all system tools), [] = none, array = whitelist. */
  enabled_tools: string[] | null;
  /** null = default (all MCP tools), [] = none, array = whitelist. */
  mcp_tools: string[] | null;
  /** null = follow deployment exec policy, false = always disabled. */
  exec_enabled: boolean | null;
};

/** A user's effective grant plus whether it comes from the system default. */
export type UserGrantView = {
  grant: GrantPayload;
  uses_default_grant: boolean;
};

/** The admin-maintained grant inherited by unassigned accounts. */
export type DefaultGrantView = {
  grant: GrantPayload;
  configured: boolean;
  error?: string | null;
};

export type ResetGrantView = UserGrantView & {
  removed: boolean;
};

export type ToolOption = { name: string; description?: string };

export type McpToolOption = {
  name: string;
  /** Provider grouping key; `server` is its pre-provider spelling. */
  provider_id?: string;
  server?: string;
  /** `"mcp"` for current providers; accepts legacy kinds for compatibility. */
  kind?: string;
  description?: string;
};

export type MultiUserResources = {
  models: {
    llm: Array<{
      profile_id: string;
      name: string;
      models?: Array<{ model_id: string; name: string; model?: string }>;
    }>;
  };
  knowledge_bases: Array<{
    resource_id: string;
    name: string;
    source: "admin";
  }>;
  skills: Array<{ name: string; description?: string; tags?: string[] }>;
  tools: ToolOption[];
  mcp_tools: McpToolOption[];
};
