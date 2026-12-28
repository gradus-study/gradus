// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** What a message asks of the server, worked out from the message and the conversation as it was
 *  when the student sent it. Nothing here waits for anything or changes anything. */
import type { StartTurnCommand } from "@/contracts/generated/turn-protocol";
import {
  filesOfOtherMessages,
  messageFiles,
  wireAttachments,
  type MessageAttachment,
} from "./attachments";
import {
  emptyResourceSelection,
  type HistoryReferencePayload,
  type MessageRequestSnapshot,
  type QuestionNotebookReferencePayload,
  type SendMessage,
  type SendMessageOptions,
  type SessionEntry,
} from "./conversation-state";
import { buildVisiblePath, nearestSavedId, tipMessageId } from "./message-branches";
import { buildStartTurnInput } from "./start-turn-command";
import { masteryCapabilityForMode } from "./mastery-capability";
import { isRepeatable } from "./unsent-message";
import { MASTERY_WORKSPACE_MODE } from "./workspace-mode";

export interface OutgoingMessage {
  content: string;
  attachments?: MessageAttachment[];
  config?: Record<string, unknown>;
  historyReferences?: HistoryReferencePayload;
  options: SendMessageOptions;
  questionNotebookReferences?: QuestionNotebookReferencePayload;
  persona?: string;
}

export function outgoingMessage(
  ...[content, attachments, config, historyReferences, options, questionNotebookReferences, persona]:
    Parameters<SendMessage>
): OutgoingMessage {
  return {
    content, attachments, config, historyReferences, options: options ?? {},
    questionNotebookReferences, persona,
  };
}

/** The files a message is sent with. One that is sent again keeps its own. */
export function filesOf({ attachments, options }: OutgoingMessage): MessageAttachment[] | undefined {
  const replayed = options.requestSnapshotOverride;
  const chosen = replayed ? replayed.attachments : attachments;
  return chosen && messageFiles(chosen);
}

/** Whether the browser keeps the message until the server has it. */
export function isTracked(message: OutgoingMessage, files: MessageAttachment[] | undefined): boolean {
  const { displayUserMessage, masteryAnswer, masterySkip } = message.options;
  return displayUserMessage !== false && !masteryAnswer && !masterySkip &&
    (message.content.trim() !== "" || Boolean(files?.length));
}

/** The saved message that an edit replaces, or that the unsent edit sent here again was to. */
export function editTargetOf(
  { options }: OutgoingMessage,
  session: SessionEntry,
  submissionId: string | undefined,
): { editedMessageId?: number; resentRequest?: StartTurnCommand; editTarget: unknown } {
  const replayed = options.requestSnapshotOverride;
  const original = replayed?.submissionRequest;
  const replaces = options.replacesSubmissionId ?? replayed?.replacesSubmissionId;
  const isResent = !replaces && submissionId !== undefined &&
    original?.client_submission_id === submissionId && isRepeatable(original);
  // Rewording an edit that never arrived still replaces the same message, unless that message has
  // been deleted since.
  const unsentTarget = replaces ? original?.edited_message_id : undefined;
  const editedMessageId = options.editedMessageId ?? (
    typeof unsentTarget === "number" && session.messages.some(({ id }) => id === unsentTarget)
      ? unsentTarget : undefined);
  return {
    editedMessageId,
    resentRequest: isResent ? original as unknown as StartTurnCommand : undefined,
    editTarget: options.editedMessageId ??
      (isResent ? original?.edited_message_id : editedMessageId),
  };
}

/** What the core has worked out itself. Without it the interface has put into the conversation what
 *  its mode asks for: the tools, the tutor, and that learning mode has no model of its own. */
export interface OwnSettings {
  /** See `MessageRequestSnapshot.enabledTools`. */
  tools: string[] | null;
}

/** The settings a message is sent with: those it was first sent with when it is sent again,
 *  otherwise the conversation's. */
function settingsOf(
  message: OutgoingMessage, session: SessionEntry, language: string, own: OwnSettings | undefined,
) {
  const { options } = message;
  const replayed = options.requestSnapshotOverride;
  const workspaceMode = (replayed ? replayed.workspaceMode : session.workspaceMode) ?? null;
  const isLearning = workspaceMode === MASTERY_WORKSPACE_MODE;
  const tutor = own && isLearning
    ? masteryCapabilityForMode(session.masterySessionMode) : session.activeCapability;
  return {
    capability: (replayed ? replayed.capability : options.capability ?? tutor) ?? null,
    capabilityOnce: replayed ? replayed.capabilityOnce === true : Boolean(options.capability),
    workspaceMode,
    tools: replayed?.enabledTools !== undefined
      ? replayed.enabledTools : own ? own.tools : session.enabledTools,
    knowledgeBases: isLearning ? [] : replayed?.knowledgeBases ?? session.knowledgeBases,
    llmSelection: own && isLearning
      ? null : (replayed ? replayed.llmSelection : session.llmSelection) ?? null,
    masteryPathId: (replayed ? replayed.masteryPathId : session.masteryPathId) ?? null,
    masterySessionMode:
      (replayed ? replayed.masterySessionMode : session.masterySessionMode) ?? null,
    language: replayed?.language ?? language,
    // "" means no persona. The message can name its own, as a question about a quiz does.
    persona: (replayed ? replayed.persona : message.persona ?? session.personaSelection) ?? "",
    resources: (replayed ? replayed.resourceSelection : session.resourceSelection) ??
      emptyResourceSelection(),
    createTarget: (replayed ? replayed.createTarget : session.createTarget) ?? null,
    config: replayed ? replayed.config : message.config,
    historyReferences: replayed ? replayed.historyReferences : message.historyReferences,
    questionNotebookReferences: replayed
      ? replayed.questionNotebookReferences : message.questionNotebookReferences,
  };
}

type Settings = ReturnType<typeof settingsOf>;

/** What is kept with the message to send it again the same way. */
function snapshotOf(
  { content, options }: OutgoingMessage,
  session: SessionEntry,
  settings: Settings,
  files: MessageAttachment[] | undefined,
): MessageRequestSnapshot {
  const edited = options.editedMessageId !== undefined
    ? { editedSubmissionId: options.editedSubmissionId } : {};
  if (options.requestSnapshotOverride) {
    // Book references survive only in messages stored before they were retired; a new turn
    // does not send them, so its snapshot does not carry them either.
    const { bookReferences: _retired, ...replayed } = options.requestSnapshotOverride;
    return { ...replayed, ...(files ? { attachments: files } : {}), ...edited };
  }
  const { historyReferences, questionNotebookReferences } = settings;
  // The bubble names who the message was handed to, as the one the server stores will.
  const config = session.answerBy && settings.config?.answer_by === undefined
    ? { ...settings.config, answer_by: session.answerBy }
    : settings.config;
  return {
    resourceSelection: { skills: [...settings.resources.skills], mcp: [...settings.resources.mcp] },
    content,
    capability: settings.capability,
    workspaceMode: settings.workspaceMode,
    workspaceId: session.workspaceId ?? null,
    enabledTools: settings.tools && [...settings.tools],
    knowledgeBases: [...settings.knowledgeBases],
    language: settings.language,
    ...(files?.length ? { attachments: files } : {}),
    ...(config && Object.keys(config).length > 0 ? { config } : {}),
    ...(historyReferences?.length ? { historyReferences: [...historyReferences] } : {}),
    ...(questionNotebookReferences?.length
      ? { questionNotebookReferences: [...questionNotebookReferences] } : {}),
    ...(settings.masteryPathId ? { masteryPathId: settings.masteryPathId } : {}),
    ...(settings.masterySessionMode ? { masterySessionMode: settings.masterySessionMode } : {}),
    ...(options.masteryAnswer ? { masteryAnswer: options.masteryAnswer } : {}),
    ...(options.masterySkip ? { masterySkip: options.masterySkip } : {}),
    ...(settings.persona ? { persona: settings.persona } : {}),
    ...(settings.createTarget ? { createTarget: settings.createTarget } : {}),
    ...(settings.llmSelection ? { llmSelection: settings.llmSelection } : {}),
    ...(settings.capabilityOnce ? { capabilityOnce: true } : {}),
    ...edited,
  };
}

export interface TurnRequest {
  capability: string | null;
  files?: MessageAttachment[];
  /** The message above it on screen. Can be one that only this page knows. */
  parentMessageId: number | null;
  command: StartTurnCommand;
  /** With `command` in it, so that it can be repeated exactly. */
  snapshot: MessageRequestSnapshot;
}

const recordOrNull = (value: unknown) =>
  value && typeof value === "object" ? value as Record<string, unknown> : null;

export function composeTurnRequest({
  message, session, language, files, submissionId, newestSeenMessageId, own,
}: {
  message: OutgoingMessage;
  session: SessionEntry;
  language: string;
  /** Uploaded by now. */
  files: MessageAttachment[] | undefined;
  submissionId: string | undefined;
  newestSeenMessageId: number | undefined;
  own?: OwnSettings;
}): TurnRequest {
  const { content, options } = message;
  const replayed = options.requestSnapshotOverride;
  const settings = settingsOf(message, session, language, own);
  const { editedMessageId, resentRequest } = editTargetOf(message, session, submissionId);
  // Below what is on screen, unless the caller names another place.
  const tipId = tipMessageId(buildVisiblePath(session.messages, session.selectedBranches).messages);
  const {
    _persist_user_message: persistInConfig,
    followup_question_context: followupQuestionContext,
    selection_tutor_context: selectionTutorContext,
    subagent_consult_budget: subagentConsultBudget,
    answer_by: answerBy,
    auto_route: autoRoute,
    ...capabilityConfig
  } = settings.config ?? {};

  let command = buildStartTurnInput({
    content,
    clientSubmissionId: submissionId,
    tools: settings.tools,
    capability: settings.capability,
    workspaceMode: settings.workspaceMode ?? "",
    knowledgeBases: settings.knowledgeBases,
    skills: settings.resources.skills,
    mcp: settings.resources.mcp,
    sessionId: session.sessionId,
    // The server knows where a saved conversation belongs; a new one says so once.
    ...(!session.sessionId
      ? { workspaceId: (replayed ? replayed.workspaceId : session.workspaceId) ?? null } : {}),
    persistUserMessage:
      options.persistUserMessage === false || persistInConfig === false ? false : undefined,
    followupQuestionContext: recordOrNull(followupQuestionContext),
    selectionTutorContext: recordOrNull(selectionTutorContext),
    // A message sent again goes to who answered it then; a new one to whoever this conversation is
    // handed to now.
    answerBy: typeof answerBy === "string" ? answerBy : replayed ? null : session.answerBy,
    subagentConsultBudget:
      typeof subagentConsultBudget === "number" ? subagentConsultBudget : null,
    autoRoute: typeof autoRoute === "boolean" ? autoRoute : null,
    capabilityOnce: settings.capabilityOnce,
    attachments: wireAttachments(files ?? [], filesOfOtherMessages(
      session.messages, [editedMessageId, options.replacedMessageId],
    )),
    language: settings.language,
    historyReferences: settings.historyReferences,
    questionNotebookReferences: settings.questionNotebookReferences,
    masteryPathId: settings.masteryPathId || null,
    masterySessionMode: settings.masterySessionMode || null,
    createTarget: settings.createTarget,
    masteryAnswer: options.masteryAnswer ?? replayed?.masteryAnswer ?? null,
    masterySkip: options.masterySkip ?? replayed?.masterySkip ?? null,
    // Also "": without the key the server would go on with the persona it has stored, so taking
    // one away would never arrive.
    persona: settings.persona,
    llmSelection: settings.llmSelection,
    capabilityConfig,
    // The server does not know an unsent message. Name the last saved one above it; without any,
    // the key stays out and the server puts the message after its latest.
    parentMessageId: options.parentMessageId !== undefined
      ? options.parentMessageId
      : nearestSavedId(session.messages, tipId) ?? undefined,
    editedMessageId,
    newestSeenMessageId,
  });
  if (own && session.sessionId) {
    // The server keeps the course path of a saved conversation, also when it is filed under another
    // course outside this page. An empty one here would count as another.
    delete command.mastery_path_id;
  }
  if (resentRequest) {
    // The server compares it with what it may have under this id, so everything stays as it was,
    // even what was left out. Only these two do not count.
    // Requests of older pages can have a field that the server refuses by now.
    const { reply_language_override: _removed, ...original } =
      resentRequest as StartTurnCommand & { reply_language_override?: unknown };
    command = {
      ...original,
      session_id: session.sessionId ?? original.session_id,
      ...(newestSeenMessageId !== undefined
        ? { newest_seen_message_id: newestSeenMessageId } : {}),
    } as StartTurnCommand;
  }
  return {
    capability: settings.capability,
    files,
    parentMessageId: options.parentMessageId !== undefined ? options.parentMessageId : tipId,
    command,
    snapshot: {
      ...snapshotOf(message, session, settings, files), submissionRequest: { ...command },
    },
  };
}
