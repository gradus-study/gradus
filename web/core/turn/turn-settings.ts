// MIT-licensed project file (not derived from DeepTutor sources).
/** Which tools a question is sent with, for a page whose interface leaves that to the core. */
import type { SessionEntry } from "./conversation-state";
import { askInTime } from "./time-limit";
import { applyWebSearchSwitch, WEB_SEARCH_TOOL, type StudentTools } from "./web-search";
import { MASTERY_WORKSPACE_MODE } from "./workspace-mode";

export interface TurnSettingsServer {
  readStudentTools(signal?: AbortSignal): Promise<StudentTools>;
}

/** A question does not wait longer than this for them. */
const TOOLS_LIMIT_MS = 3_000;

/** Whether the next question can search the web. On in a new conversation; one read from the
 *  server goes on as its last question was sent, until the student changes it here. */
export const searchesWeb = ({ webSearch, enabledTools }: SessionEntry): boolean =>
  webSearch ?? enabledTools.includes(WEB_SEARCH_TOOL);

/** `null` stands for the student's own choice, which the server then looks up. An empty list is no
 *  tools at all, and learning mode has none to choose from. */
export function createToolChoice(server: TurnSettingsServer) {
  let known: StudentTools | undefined;
  return async (session: SessionEntry): Promise<string[] | null> => {
    if (session.workspaceMode === MASTERY_WORKSPACE_MODE) return [];
    known = await askInTime((signal) => server.readStudentTools(signal), TOOLS_LIMIT_MS)
      .catch(() => known);
    const isOn = searchesWeb(session);
    // Without the list only one of the two can be kept, and off is what the student asked for.
    if (!known) return isOn ? null : [];
    return applyWebSearchSwitch(
      known.enabled, known.canSearchWeb ? isOn : null, [WEB_SEARCH_TOOL]);
  };
}
