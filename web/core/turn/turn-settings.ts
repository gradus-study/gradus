// MIT-licensed project file (not derived from DeepTutor sources).
/** Which tools a question is sent with, for a page whose interface leaves that to the core. */
import type { SessionEntry } from "./conversation-state";
import { askInTime } from "./time-limit";
import { applyWebSearchSwitch, WEB_SEARCH_TOOL, type StudentTools } from "./web-search";
import { MASTERY_WORKSPACE_MODE } from "./workspace-mode";

export interface TurnSettingsServer {
  readStudentTools(signal?: AbortSignal): Promise<StudentTools>;
}

/** Whether the next question can search the web. On in a new conversation; one read from the
 *  server goes on as its last question was sent, until the student changes it here. */
export const searchesWeb = ({ webSearch, enabledTools }: SessionEntry): boolean =>
  webSearch ?? enabledTools.includes(WEB_SEARCH_TOOL);

export interface ToolChoice {
  /** `null` stands for the student's own choice, which the server then looks up; an empty list is
   *  no tools at all. Learning mode has no switch for web search, so there the choice always stands.
   *  Never waits: a question on its way has to be on screen and kept in the browser. */
  toolsFor(session: SessionEntry): string[] | null;
  /** Read again what the student has chosen, for the questions after that. */
  refresh(): void;
  /** The account has changed. */
  reset(): void;
}

export function createToolChoice(server: TurnSettingsServer): ToolChoice {
  let known: StudentTools | undefined;
  let asked = 0;
  /** The question whose answer is `known`; what earlier ones bring is out of date. */
  let answered = 0;
  return {
    toolsFor(session) {
      if (session.workspaceMode === MASTERY_WORKSPACE_MODE) return null;
      const isOn = searchesWeb(session);
      // Without the list only one of the two can be kept, and off is what the student asked for.
      if (!known) return isOn ? null : [];
      return applyWebSearchSwitch(
        known.enabled, known.canSearchWeb ? isOn : null, [WEB_SEARCH_TOOL]);
    },
    refresh() {
      const question = ++asked;
      askInTime((signal) => server.readStudentTools(signal)).then((tools) => {
        if (question <= answered) return;
        answered = question;
        known = tools;
      }, () => {});
    },
    reset() {
      answered = asked;
      known = undefined;
    },
  };
}
