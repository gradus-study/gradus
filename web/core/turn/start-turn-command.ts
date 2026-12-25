// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/controllers/buildStartTurnInput.ts.
import type { StartTurnCommand } from "@/contracts/generated/turn-protocol";
import { buildStartTurn } from "@/contracts/parse/turn-command";
import { ApiError } from "../http/errors";

import type {
  LegacySendMessageArguments,
  StartTurnInput,
} from "./start-turn";

const RUNTIME_ONLY_CONFIG_KEYS = new Set([
  "_persist_user_message",
  "_regenerate",
  "_regenerated_from_message_id",
  "_superseded_turn_id",
  "auto_route",
  "followup_question_context",
  "selection_tutor_context",
  "subagent_consult_budget",
  "answer_by",
  "consult_partner_id",
  "partner_discussion_group_id",
  "partner_group_references",
]);

function invalid(message: string): never {
  throw new ApiError({
    code: "invalid_turn_input",
    message,
    retryable: false,
    scope: "turn",
  });
}

function capabilityConfig(input: StartTurnInput): Record<string, unknown> {
  const config = input.capabilityConfig ?? {};
  const allowed = input.allowedCapabilityConfigKeys
    ? new Set(input.allowedCapabilityConfigKeys)
    : null;
  for (const key of Object.keys(config)) {
    if (key === "note_document_id" || key === "note_generation") {
      invalid(`Retired note field ${key} is not supported`);
    }
    if (RUNTIME_ONLY_CONFIG_KEYS.has(key)) {
      invalid(`Runtime field ${key} must use its typed turn property`);
    }
    if (allowed && !allowed.has(key)) {
      invalid(
        `Unsupported ${input.capability ?? "chat"} configuration field: ${key}`,
      );
    }
  }
  return { ...config };
}

export function buildStartTurnInput(input: StartTurnInput): StartTurnCommand {
  if (!input.content.trim() && !input.attachments?.length) {
    invalid("Turn content must not be empty");
  }
  if (input.subagentConsultBudget != null && input.subagentConsultBudget < 0) {
    invalid("Subagent consult budget must be non-negative");
  }
  if (input.answerBy && !/^subagent:\S.*$/.test(input.answerBy)) {
    invalid("Answerer must name a connected subagent");
  }
  return buildStartTurn({
    ...(input.workspaceId !== undefined ? { workspace_id: input.workspaceId } : {}),
    content: input.content,
    ...(input.clientSubmissionId ? { client_submission_id: input.clientSubmissionId } : {}),
    capability: input.capability === undefined ? "chat" : input.capability,
    session_id: input.sessionId ?? null,
    tools: input.tools ?? null,
    knowledge_bases: input.knowledgeBases ?? [],
    language: input.language ?? null,
    config: capabilityConfig(input),
    attachments: input.attachments ?? [],
    history_references: input.historyReferences ?? [],
    question_notebook_references: input.questionNotebookReferences ?? [],
    book_references: input.bookReferences ?? [],
    memory_references: [],
    skills: input.skills ?? [],
    mcp: input.mcp ?? [],
    persona: input.persona ?? null,
    llm_selection: input.llmSelection ?? null,
    workspace_mode: input.workspaceMode ?? null,
    mastery_path_id: input.masteryPathId ?? null,
    mastery_session_mode: input.masterySessionMode ?? null,
    // Always sent, string or null: this is the wire contract (see
    // CreateTarget in turn-protocol.ts) — the kind of artifact this turn
    // authors towards, or explicitly none.
    create_target: input.createTarget ?? null,
    mastery_path_lease_managed: input.masteryPathLeaseManaged ?? false,
    mastery_answer: input.masteryAnswer ?? null,
    mastery_skip: input.masterySkip ?? null,
    ...(input.parentMessageId !== undefined
      ? { parent_message_id: input.parentMessageId }
      : {}),
    ...(input.editedMessageId !== undefined
      ? { edited_message_id: input.editedMessageId }
      : {}),
    ...(input.newestSeenMessageId !== undefined
      ? { newest_seen_message_id: input.newestSeenMessageId }
      : {}),
    persist_user_message: input.persistUserMessage ?? true,
    regenerate: input.regenerate ?? false,
    regenerated_from_message_id: input.regeneratedFromMessageId ?? null,
    superseded_turn_id: input.supersededTurnId ?? null,
    followup_question_context: input.followupQuestionContext ?? null,
    selection_tutor_context: input.selectionTutorContext ?? null,
    subagent_consult_budget: input.subagentConsultBudget ?? null,
    ...(input.answerBy ? { answer_by: input.answerBy } : {}),
    auto_route: input.autoRoute ?? null,
    ...(input.capabilityOnce ? { capability_once: true } : {}),
  });
}

/** Temporary positional adapter for callers migrated in Task 14. */
export function legacySendMessageInput(
  legacy: LegacySendMessageArguments,
  defaults: Omit<
    StartTurnInput,
    keyof LegacySendMessageArguments | "capabilityConfig"
  >,
): StartTurnInput {
  return {
    ...defaults,
    content: legacy.content,
    attachments: legacy.attachments,
    capabilityConfig: legacy.config,
    historyReferences: legacy.historyReferences,
    questionNotebookReferences: legacy.questionNotebookReferences,
    persona: legacy.persona,
  };
}
