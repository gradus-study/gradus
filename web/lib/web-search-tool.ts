// MIT-licensed project file (not derived from DeepTutor sources).
import { fetchList } from "@/core/http/try-again";

import { apiUrl } from "./api";

/**
 * Whether the composer's web search switch can do anything for this account
 * (`GET /api/tools`): the tool must be granted to the user (the list drops
 * toggleable tools outside the admin grant) and its search service must be
 * configured. `enabled` is the user's saved default from Settings.
 */
export interface WebSearchTool {
  available: boolean;
  enabled: boolean;
}

export const WEB_SEARCH_TOOL = "web_search";

interface ToolRow {
  name?: unknown;
  toggleable?: unknown;
  available?: unknown;
}

export function webSearchToolOf(payload: unknown): WebSearchTool {
  const data = (payload && typeof payload === "object" ? payload : {}) as {
    tools?: unknown;
    enabled_optional_tools?: unknown;
  };
  const tools = Array.isArray(data.tools) ? (data.tools as ToolRow[]) : [];
  const row = tools.find((tool) => tool?.name === WEB_SEARCH_TOOL);
  const enabledList = Array.isArray(data.enabled_optional_tools) ? data.enabled_optional_tools : [];
  return {
    available: Boolean(row && row.toggleable === true && row.available !== false),
    enabled: enabledList.includes(WEB_SEARCH_TOOL),
  };
}

let cached: Promise<WebSearchTool> | null = null;

export function fetchWebSearchTool(options?: { force?: boolean }): Promise<WebSearchTool> {
  if (options?.force || cached === null) {
    cached = fetchList(apiUrl("/api/tools"))
      .then(async (response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        return webSearchToolOf(await response.json());
      })
      .catch((error: unknown) => {
        cached = null;
        throw error;
      });
  }
  return cached;
}

/**
 * The turn's tool list with the composer's switch applied: on adds web search
 * when the mode allows it, off removes it. `null` leaves the list as Settings
 * made it.
 */
export function applyWebSearchSwitch(
  tools: readonly string[],
  on: boolean | null,
  allowed: readonly string[],
): string[] {
  if (on === null) return [...tools];
  const rest = tools.filter((tool) => tool !== WEB_SEARCH_TOOL);
  return on && allowed.includes(WEB_SEARCH_TOOL) ? [...rest, WEB_SEARCH_TOOL] : rest;
}
