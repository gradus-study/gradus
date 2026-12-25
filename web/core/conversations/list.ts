// MIT-licensed project file (not derived from DeepTutor sources).
/** The student's saved conversations. */
import type { SchemaSessionSummary } from "@/contracts/generated/api";
import { apiUrl } from "../http/client";
import { fetchList } from "../http/try-again";
import { expectJson } from "../turn/conversation-server";

export interface ConversationSummary {
  id: string;
  title: string;
}

/** The latest first. */
export async function listConversations(limit = 50): Promise<ConversationSummary[]> {
  const { sessions } = await expectJson<{ sessions: SchemaSessionSummary[] }>(
    await fetchList(apiUrl(`/api/sessions?limit=${limit}`), { cache: "no-store" }),
  );
  return sessions.map(({ id, title }) => ({ id, title }));
}
