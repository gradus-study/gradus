// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** Reading what the server saved of a conversation into the state a page holds. */
import { normalizeMarkdownForDisplay } from "../answer/markdown-display";
import { presentationMode } from "../answer/presentation/types";
import { storedAnsweredBy } from "./answered-by";
import type { MessageAttachment } from "./attachments";
import { normalizeBookReferences } from "./book-references";
import type {
  DraftNotice,
  MessageItem,
  MessageRequestSnapshot,
  QuestionNotebookReferencePayload,
} from "./conversation-state";
import { normalizeMessageContent } from "./message-content";
import type { LLMSelection } from "./protocol";
import type { SessionMessage } from "./session-message";
import { normalizeWorkspaceMode } from "./workspace-mode";
import { capabilityConfig } from "./start-turn-command";

const DRAFT_NOTICE_KINDS = new Set<DraftNotice["kind"]>([
  "draft_edit_summary",
  "draft_abandoned",
  "draft_restored",
]);

export function readDraftNotice(message: SessionMessage): DraftNotice | undefined {
  if (message.role !== "system") return undefined;
  const metadata = message.metadata;
  const kind = metadata?.notice;
  if (typeof kind !== "string" || !DRAFT_NOTICE_KINDS.has(kind as DraftNotice["kind"])) {
    return undefined;
  }
  return {
    kind: kind as DraftNotice["kind"],
    pathId: typeof metadata?.path_id === "string" ? metadata.path_id : "",
    version: typeof metadata?.version === "number" ? metadata.version : 0,
    restoredFrom: typeof metadata?.restored_from === "number" ? metadata.restored_from : 0,
  };
}

export function hydrateMessageAttachments(
  attachments: SessionMessage["attachments"],
): MessageAttachment[] {
  return Array.isArray(attachments)
    ? attachments.map((item) => ({
        type: item.type,
        filename: item.filename,
        base64: item.base64,
        url: item.url,
        mime_type: item.mime_type,
        id: item.id,
        extracted_text: item.extracted_text,
        generated: item.generated,
        size_bytes: item.size_bytes,
        origin: item.origin,
        workspace_id: item.workspace_id,
        workspace_item_id: item.workspace_item_id,
        relative_path: item.relative_path,
        sha256: item.sha256,
        title: item.title,
        caption: item.caption,
      }))
    : [];
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

export function asStringArray(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter(
        (item): item is string => typeof item === "string" && item.length > 0,
      )
    : [];
}

export function asLLMSelection(value: unknown): LLMSelection | null {
  const record = asRecord(value);
  const profileId =
    typeof record?.profile_id === "string" ? record.profile_id.trim() : "";
  const modelId =
    typeof record?.model_id === "string" ? record.model_id.trim() : "";
  return profileId && modelId
    ? { profile_id: profileId, model_id: modelId }
    : null;
}

export function normalizeSelectedBranches(value: unknown): Record<string, number> {
  if (!value || typeof value !== "object" || Array.isArray(value)) return {};
  const result: Record<string, number> = {};
  for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
    const n = typeof v === "number" ? v : Number(v);
    if (Number.isInteger(n) && n > 0) result[k] = n;
  }
  return result;
}

function asQuestionReferences(
  value: unknown,
): QuestionNotebookReferencePayload {
  return Array.isArray(value)
    ? value
        .map((item) => (typeof item === "number" ? item : Number(item)))
        .filter((item) => Number.isInteger(item))
    : [];
}

function hydrateRequestSnapshot(
  message: SessionMessage,
  content: string,
  attachments: MessageAttachment[],
): MessageRequestSnapshot | undefined {
  const metadata = asRecord(message.metadata);
  const stored = asRecord(
    metadata?.request_snapshot ?? metadata?.requestSnapshot,
  );
  if (!stored) return undefined;
  const knownFields = new Set([
    "content", "capability", "workspaceMode", "workspace_mode", "enabledTools",
    "knowledgeBases", "language", "attachments", "config", "historyReferences",
    "questionNotebookReferences", "persona", "bookReferences", "llmSelection",
    "masteryPathId", "mastery_path_id", "capabilityOnce", "capabilityRoute",
    "createTarget", "masterySessionMode", "workspaceId", "skills", "mcp", "autoRoute",
    "masteryAnswer", "masterySkip",
  ]);
  for (const key of Object.keys(stored)) {
    if (!knownFields.has(key)) throw new TypeError(`Unsupported request snapshot field: ${key}`);
  }

  const snapshot: MessageRequestSnapshot = {
    content: typeof stored.content === "string" ? stored.content : content,
    capability:
      typeof stored.capability === "string"
        ? stored.capability
        : message.capability || "",
    workspaceMode: normalizeWorkspaceMode(
      stored.workspaceMode ?? stored.workspace_mode,
      stored.capability ?? message.capability,
    ),
    enabledTools: asStringArray(stored.enabledTools),
    knowledgeBases: asStringArray(stored.knowledgeBases),
    language: typeof stored.language === "string" ? stored.language : "en",
    ...(attachments.length ? { attachments } : {}),
  };

  const config: Record<string, unknown> = { ...(asRecord(stored.config) ?? {}) };
  for (const key of ["note_document_id", "note_generation"]) delete config[key];
  capabilityConfig({
    capability: snapshot.capability,
    capabilityConfig: config,
  });
  const historyReferences = asStringArray(stored.historyReferences);
  if (historyReferences.some((reference) => reference.startsWith("partner:"))) {
    throw new TypeError("Unsupported history reference: partner-prefixed references are retired");
  }
  const questionNotebookReferences = asQuestionReferences(
    stored.questionNotebookReferences,
  );
  const persona =
    typeof stored.persona === "string" && stored.persona.length > 0
      ? stored.persona
      : "";
  const bookReferences = normalizeBookReferences(stored.bookReferences);
  const llmSelection = asLLMSelection(stored.llmSelection);
  const masteryPathId =
    typeof (stored.masteryPathId ?? stored.mastery_path_id) === "string"
      ? String(stored.masteryPathId ?? stored.mastery_path_id).trim()
      : "";

  if (config && Object.keys(config).length) snapshot.config = config;
  if (historyReferences.length) snapshot.historyReferences = historyReferences;
  if (questionNotebookReferences.length) {
    snapshot.questionNotebookReferences = questionNotebookReferences;
  }
  if (bookReferences.length) snapshot.bookReferences = bookReferences;
  if (persona) snapshot.persona = persona;
  if (llmSelection) snapshot.llmSelection = llmSelection;
  if (masteryPathId) snapshot.masteryPathId = masteryPathId;
  if (stored.capabilityOnce === true) snapshot.capabilityOnce = true;
  return snapshot;
}

export function hydrateMessages(messages: SessionMessage[]): MessageItem[] {
  return messages
    // System rows are backend grounding (quiz follow-up context etc.) and normally never
    // render; draft notices are the exception.
    .filter((message) => message.role !== "system" || readDraftNotice(message) !== undefined)
    // A row with no text, no attachments and no events has nothing to
    // render — it comes out as an empty bubble. Worse, it still counts as
    // a message, so a conversation holding only such a row shows neither
    // a transcript nor the surface's own empty state: the chat page lost
    // its opening suggestions.
    // A turn interrupted before its first token leaves exactly this
    // behind. A streaming assistant message is not affected: it is built
    // locally as events arrive, never hydrated from the server.
    .filter(
      (message) =>
        readDraftNotice(message) !== undefined ||
        normalizeMessageContent(message.content as unknown).trim() !== "" ||
        (message.attachments?.length ?? 0) > 0 ||
        (Array.isArray(message.events) && message.events.length > 0),
    )
    .map((message) => {
      const raw = normalizeMessageContent(message.content as unknown);
      const draftNotice = readDraftNotice(message);
      const answeredBy = storedAnsweredBy(message.metadata);
      const attachments = hydrateMessageAttachments(message.attachments);
      const storedRequest = asRecord(
        message.metadata?.request_snapshot ?? message.metadata?.requestSnapshot,
      );
      const oldAnswer = asRecord(storedRequest?.masteryAnswer);
      const answers = Object.fromEntries(
        Object.entries(asRecord(oldAnswer?.answers) ?? {})
          .filter((entry): entry is [string, string] => typeof entry[1] === "string"),
      );
      const historicalMasteryAnswer =
        message.role === "user" &&
        typeof oldAnswer?.question_id === "string" &&
        typeof oldAnswer.text === "string"
          ? { questionId: oldAnswer.question_id, text: oldAnswer.text, answers }
          : undefined;
      const requestSnapshot = hydrateRequestSnapshot(
        message,
        raw,
        attachments,
      );
      return {
        id: message.id,
        role: message.role,
        content:
          draftNotice
            ? raw
            : message.role === "assistant" &&
              presentationMode(message.capability, answeredBy) !== "tm.presentation.v2"
            ? normalizeMarkdownForDisplay(raw)
            : raw,
        capability: message.capability || "",
        ...(answeredBy ? { answeredBy } : {}),
        events: Array.isArray(message.events) ? message.events : [],
        attachments,
        trace: message.trace,
        parentMessageId:
          message.parent_message_id === undefined
            ? null
            : message.parent_message_id,
        ...(draftNotice ? { draftNotice } : {}),
        ...(requestSnapshot ? { requestSnapshot } : {}),
        ...(historicalMasteryAnswer ? { historicalMasteryAnswer } : {}),
        ...(typeof message.metadata?.client_submission_id === "string"
          ? { failedSubmissionId: message.metadata.client_submission_id } : {}),
        ...(message.role === "user" && message.metadata?.orphaned_failed_turn
          ? { orphanedFailedTurn: message.metadata.orphaned_failed_turn }
          : {}),
      };
    });
}
