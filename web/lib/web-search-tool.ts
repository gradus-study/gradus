// MIT-licensed project file (not derived from DeepTutor sources).
import { fetchList } from "@/core/http/try-again";
import { studentToolsOf, WEB_SEARCH_TOOL } from "@/core/turn/web-search";

import { apiUrl } from "@/core/http/client";

export { applyWebSearchSwitch, WEB_SEARCH_TOOL } from "@/core/turn/web-search";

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

export function webSearchToolOf(payload: unknown): WebSearchTool {
  const { enabled, canSearchWeb } = studentToolsOf(payload);
  return { available: canSearchWeb, enabled: enabled.includes(WEB_SEARCH_TOOL) };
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
