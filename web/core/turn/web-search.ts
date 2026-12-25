// MIT-licensed project file (not derived from DeepTutor sources).
export const WEB_SEARCH_TOOL = "web_search";

/** What the student has chosen for all conversations. */
export interface StudentTools {
  enabled: string[];
  /** The account may use web search, and it is set up. */
  canSearchWeb: boolean;
}

interface ToolRow { name?: unknown; toggleable?: unknown; available?: unknown }

/** Reads the answer of `GET /api/tools`. */
export function studentToolsOf(payload: unknown): StudentTools {
  const data = (payload && typeof payload === "object" ? payload : {}) as {
    tools?: unknown; enabled_optional_tools?: unknown;
  };
  const rows = Array.isArray(data.tools) ? data.tools as ToolRow[] : [];
  const row = rows.find((tool) => tool?.name === WEB_SEARCH_TOOL);
  return {
    enabled: Array.isArray(data.enabled_optional_tools)
      ? data.enabled_optional_tools.filter((tool) => typeof tool === "string") : [],
    canSearchWeb: Boolean(row && row.toggleable === true && row.available !== false),
  };
}

/** A list of tools with the switch for web search applied: on adds it when the mode allows it, off
 *  removes it. `null` leaves the list as it is. */
export function applyWebSearchSwitch(
  tools: readonly string[],
  on: boolean | null,
  allowed: readonly string[],
): string[] {
  if (on === null) return [...tools];
  const rest = tools.filter((tool) => tool !== WEB_SEARCH_TOOL);
  return on && allowed.includes(WEB_SEARCH_TOOL) ? [...rest, WEB_SEARCH_TOOL] : rest;
}
