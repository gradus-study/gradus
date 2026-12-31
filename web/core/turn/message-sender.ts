// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** Sending what the student writes: a new message, another wording of an old one, or one that never
 *  reached the server. Until it has, the browser keeps a copy. */
import { randomUuid } from "../random-uuid";
import { AttachmentsRefusedError, type MessageAttachment } from "./attachments";
import type { ConversationReader } from "./conversation-reader";
import type { Conversations } from "./conversation-reducer";
import type {
  MessageItem,
  MessageRequestSnapshot,
  SendMessage,
  SessionEntry,
} from "./conversation-state";
import {
  clearFailedSubmission,
  clearFailedSubmissionChain,
  moveFailedSubmissions,
  readFailedSubmissions,
  storeFailedSubmission,
  type FailedSubmissionRecord,
} from "./failed-submissions";
import { newestSeenBelow } from "./message-branches";
import {
  ConversationChangedError,
  SubmissionRecoveryError,
  type SubmissionReplacementReceipt,
} from "./session-message";
import type { TurnConnections } from "./turn-connections";
import type { TurnQueue } from "./turn-queue";
import type { TurnReport } from "./turn-report";
import {
  composeTurnRequest,
  editTargetOf,
  filesOf,
  isTracked,
  outgoingMessage,
  type OutgoingMessage,
  type TurnRequest,
} from "./turn-request";
import { askInTime } from "./time-limit";
import type { ToolChoice } from "./turn-settings";
import type { TurnRequests } from "./turn-requests";
import {
  draftFailedSubmissionKey,
  isRepeatable,
  returnedMessage,
  withCurrentGenerationSettings,
  type ReturnedMessage,
} from "./unsent-message";
import { runsInOtherVersion } from "./versions";

export interface MessageSenderServer {
  /** Put a new message in the place of an unsent one that the server may or may not have. */
  replaceSubmission(
    submissionId: string,
    request: Record<string, unknown>,
    signal?: AbortSignal,
    recovery?: { intent: "retry"; predecessorId?: string },
  ): Promise<SubmissionReplacementReceipt>;
  supportsSubmissionReplacement(signal?: AbortSignal): Promise<boolean>;
  /** Upload the files that older pages kept inside the message. */
  uploadInlineFiles(files: MessageAttachment[]): Promise<MessageAttachment[]>;
}

export interface MessageSenderOptions {
  conversations: Conversations;
  connections: TurnConnections;
  reader: ConversationReader;
  queue: TurnQueue;
  requests: TurnRequests;
  server: MessageSenderServer;
  toolChoice?: ToolChoice;
  report: TurnReport;
  /** The composer takes this message back. */
  giveBack(message: ReturnedMessage): void;
  newDraftKey(): string;
  /** False when the page is gone; an error before it has begun. */
  isRunning(): boolean;
  /** Changes when the account does, or when the page is gone: what was asked before is void. */
  generation(): number;
  language(): string;
}

export interface MessageSender {
  /** Send in the open conversation, with its settings as they are now. The conversation counts as
   *  busy from this call on. Resolves with whether the message was handed over. */
  send(...message: Parameters<SendMessage>): Promise<boolean>;
  /** The same for a failed question; `previousAnswer` comes back when the server refuses it. */
  sendAgain(message: OutgoingMessage, previousAnswer?: MessageItem): Promise<boolean>;
  /** The same for a message that waited. The composer does not have it any more, so it goes back
   *  there when its files cannot be uploaded. */
  sendWaiting(...message: Parameters<SendMessage>): Promise<boolean>;
  /** Ask a question again in other words, as another version of it. False: nothing was sent. */
  edit(messageId: number, text: string): Promise<boolean>;
  retryUnsent(messageId: number): Promise<boolean>;
  /** Drop an unsent message and the browser's copy of it. False: it is still there. */
  discardUnsent(messageId: number): boolean;
}

const snapshotIn = (record: FailedSubmissionRecord | undefined) =>
  record?.requestSnapshot as MessageRequestSnapshot | undefined;
/** Where the browser keeps the unsent messages of a conversation. */
const copiesOf = (session: SessionEntry) => session.sessionId ?? draftFailedSubmissionKey();
/** Whether this copy is a later wording of the message that was first sent as `rootId`. */
const rewords = (rootId: string) => (record: FailedSubmissionRecord) => {
  const snapshot = snapshotIn(record);
  return (snapshot?.replacementRootSubmissionId ?? snapshot?.replacesSubmissionId) === rootId;
};
/** A parent the server knows, for a message that has to be sent as it was. */
const savedParent = ({ parentMessageId }: MessageItem) =>
  parentMessageId != null && parentMessageId > 0 ? parentMessageId : null;

export function createMessageSender(options: MessageSenderOptions): MessageSender {
  const {
    conversations, connections, reader, queue, requests, report, giveBack, generation,
  } = options;
  const server: MessageSenderServer = {
    uploadInlineFiles: options.server.uploadInlineFiles,
    // One that was taken without an answer is recognised when it comes again.
    replaceSubmission: (id, request, _signal, recovery) =>
      askInTime((signal) => options.server.replaceSubmission(id, request, signal, recovery)),
    supportsSubmissionReplacement: () =>
      askInTime((signal) => options.server.supportsSubmissionReplacement(signal))
        .catch(() => false),
  };
  const { dispatch, step } = conversations;
  /** The retries that are not finished, by account and unsent message. */
  const retries = new Map<string, Promise<boolean>>();

  /** The row of an unsent message as it is now: opening the conversation again gives it another id. */
  const unsentRow = (key: string, submissionId: string | undefined) => submissionId === undefined
    ? undefined
    : conversations.get().sessions[key]?.messages.find((message) =>
      message.failedSubmission && message.failedSubmissionId === submissionId);
  const discardRow = (key: string, submissionId: string | undefined) => {
    const row = unsentRow(key, submissionId);
    if (row?.id === undefined || submissionId === undefined) return;
    dispatch({ type: "DISCARD_FAILED_SUBMISSION", key, messageId: row.id, submissionId });
  };

  /** Nothing came of sending a question again. */
  const putBack = (key: string, previousAnswer: MessageItem | undefined) => {
    // A refusal has put it back already, or the conversation has moved on.
    if (requests.previousAnswers.get(key) !== previousAnswer) return;
    requests.previousAnswers.delete(key);
    // A question marked as unsent says so itself, and an answer below would hide that.
    const tail = conversations.get().sessions[key]?.messages.at(-1);
    if (!previousAnswer || tail?.failedSubmission) return;
    dispatch({ type: "RESTORE_ASSISTANT", key, message: previousAnswer });
  };

  async function deliver(
    key: string,
    session: SessionEntry,
    message: OutgoingMessage,
    previousAnswer: MessageItem | undefined,
    hasWaited: boolean,
  ): Promise<boolean> {
    const asked = generation();
    const isVoid = () => asked !== generation();
    const language = options.language();
    const { content, options: how } = message;
    const replayed = how.requestSnapshotOverride;
    let files = filesOf(message);
    if (files?.some((item) => item.base64)) {
      try {
        files = await server.uploadInlineFiles(files);
      } catch {
        if (isVoid()) return false;
        report.onProblem({ code: "filesNotUploaded" });
        if (hasWaited) giveBack({ sessionKey: key, content, attachments: files, missing: [] });
        return false;
      }
      if (isVoid()) return false;
    }
    // One that is sent again has its own.
    const own = options.toolChoice && {
      tools: replayed?.enabledTools !== undefined
        ? replayed.enabledTools : options.toolChoice.toolsFor(session),
    };
    options.toolChoice?.refresh();
    const tracked = isTracked(message, files);
    const submissionId = how.retrySubmissionId ?? (tracked ? randomUuid() : undefined);
    const replaces = how.replacesSubmissionId ?? replayed?.replacesSubmissionId;
    if (replaces && !(await server.supportsSubmissionReplacement())) return false;
    if (isVoid()) return false;
    const { editTarget } = editTargetOf(message, session, submissionId);
    let newestSeenMessageId = how.newestSeenMessageId;
    if (newestSeenMessageId === undefined && (typeof editTarget === "number" || replaces)) {
      const { messages, seen } = await reader.readSeen(session);
      if (isVoid()) return false;
      const edited = messages.find(({ id }) => id === editTarget);
      newestSeenMessageId = typeof editTarget !== "number"
        ? Math.max(0, ...seen)
        : edited ? newestSeenBelow(messages, seen, edited.parentMessageId) : editTarget;
    }
    const request = composeTurnRequest({
      message, session, language, files, submissionId, newestSeenMessageId, own,
    });
    const begin = (snapshot: MessageRequestSnapshot, isPending = true) => requests.begin(key, {
      capability: request.capability,
      question: how.displayUserMessage === false ? undefined : {
        content,
        attachments: files,
        requestSnapshot: snapshot,
        parentMessageId: request.parentMessageId,
        failedSubmissionId: submissionId,
      },
      submission: submissionId && isPending ? {
        storageKey: copiesOf(session),
        submissionId,
        visibleSubmissionIds: [
          // The browser's copy of the one this replaces is gone by then.
          ...session.messages.flatMap(({ failedSubmissionId: id }) =>
            id && id !== replaces ? id : []),
          submissionId,
        ],
      } : undefined,
      previousAnswer,
    });

    if (replaces && submissionId) {
      return deliverReplacement({
        key, session, message, request, submissionId, replaces, newestSeenMessageId, isVoid, begin,
      });
    }
    begin(request.snapshot);
    if (submissionId) {
      // Before it goes out, so that it also outlives this page.
      const saved = storeFailedSubmission(copiesOf(session), {
        content, capability: request.capability, requestSnapshot: request.snapshot, submissionId,
      }) !== null;
      dispatch({ type: "SET_SUBMISSION_PERSISTENCE", key, submissionId, saved });
      if (!saved) report.onProblem({ code: "unsentNotSaved", sent: true });
    }
    return connections.send(key, request.command);
  }

  /** An unsent message may have reached the server after all. So the server is asked over HTTP to
   *  take the new one in its place, and starts the turn itself. */
  async function deliverReplacement({
    key, session, message, request, submissionId, replaces, newestSeenMessageId, isVoid, begin,
  }: {
    key: string;
    session: SessionEntry;
    message: OutgoingMessage;
    request: TurnRequest;
    submissionId: string;
    replaces: string;
    newestSeenMessageId: number | undefined;
    isVoid(): boolean;
    begin(snapshot: MessageRequestSnapshot, isPending?: boolean): void;
  }): Promise<boolean> {
    const { content, options: how } = message;
    const replayed = how.requestSnapshotOverride;
    const storageKey = copiesOf(session);
    const files = request.files ?? [];
    const replacedRow = session.messages.find(({ id }) => id === how.replacedMessageId)
      ?.failedSubmissionId;
    const keep = (requestSnapshot: MessageRequestSnapshot) => storeFailedSubmission(storageKey, {
      content, capability: request.capability, requestSnapshot, submissionId,
    });
    // Asking again repeats the request, apart from how far this page has seen, which is not part
    // of the message.
    const repeated = replayed?.replacementRequest;
    const command: Record<string, unknown> = isRepeatable(repeated)
      ? { ...repeated, newest_seen_message_id: newestSeenMessageId }
      : { ...request.command };
    const rootId = how.replacementRootSubmissionId ??
      replayed?.replacementRootSubmissionId ?? replaces;
    const snapshot: MessageRequestSnapshot = {
      ...request.snapshot,
      replacesSubmissionId: replaces,
      replacementRootSubmissionId: rootId,
      replacementRequest: { ...command },
      replacementIntent: how.replacementIntent ?? replayed?.replacementIntent,
      replacementPredecessorId: how.replacementPredecessorId ?? replayed?.replacementPredecessorId,
    };
    // The copy comes first: when the answer to the request is lost, only the copy can repeat it.
    if (!keep(snapshot)) return false;
    const copy = readFailedSubmissions(storageKey)
      .find((record) => record.submissionId === submissionId);
    if (!copy || copy.retryRequiresReview ||
        JSON.stringify(copy.requestSnapshot) !== JSON.stringify(snapshot)) {
      report.onProblem({ code: "unsentNotSaved", sent: false });
      return false;
    }
    // Only once the server has answered is it certain that no earlier wording will run.
    const forgetReplaced = () => {
      if (snapshot.replacementIntent === "retry") {
        // Sibling edits can share a root without belonging to this recovery.
        // Keep their text even when the server has accepted this wording.
        clearFailedSubmissionChain(storageKey, replaces);
        if (rootId !== submissionId) clearFailedSubmissionChain(storageKey, rootId);
        return;
      }
      const wordings = readFailedSubmissions(storageKey, true).filter(rewords(rootId))
        .flatMap((record) => record.submissionId || []);
      for (const id of new Set([rootId, replaces, ...wordings])) {
        // The copy of this one stays until the server is seen to have it.
        if (id !== submissionId) clearFailedSubmission(storageKey, id);
      }
    };
    try {
      const receipt = await server.replaceSubmission(
        replaces, { ...command }, undefined,
        snapshot.replacementIntent === "retry" ? {
          intent: "retry", predecessorId: snapshot.replacementPredecessorId,
        } : undefined,
      );
      if (isVoid()) return true;
      forgetReplaced();
      if (snapshot.replacementIntent === "retry" &&
          (receipt.status === "adopted" || receipt.submission_id !== submissionId)) {
        // This is the saved original, not the optimistic successor. In particular,
        // do not invent a second question under the successor's identity.
        clearFailedSubmissionChain(storageKey, submissionId);
        discardRow(key, replacedRow);
        if (!session.sessionId) {
          const ids = session.messages.flatMap(({ failedSubmissionId: id }) =>
            id && id !== replacedRow && id !== rootId && id !== replaces ? [id] : []);
          if (moveFailedSubmissions(storageKey, receipt.session_id, ids).length < ids.length) {
            report.onProblem({ code: "unsentNotMoved" });
          }
          dispatch({ type: "BIND_SERVER_SESSION", key, sessionId: receipt.session_id });
          connections.move(key, receipt.session_id);
        }
        // A background read cannot select this conversation over one opened
        // while HTTP was pending. Only its real active turn needs following.
        await reader.read(receipt.session_id, { revalidate: true });
        return true;
      }
      step(() => {
        discardRow(key, replacedRow);
        begin(snapshot);
      });
      // The turn runs already; starting it here too would ask twice.
      connections.open(key)?.client.send({
        type: "subscribe_turn", turn_id: receipt.turn.id, after_seq: 0,
      });
      return true;
    } catch (error) {
      if (isVoid()) return true;
      if (snapshot.replacementIntent === "retry" &&
          (error instanceof SubmissionRecoveryError || error instanceof AttachmentsRefusedError)) {
        if (error instanceof AttachmentsRefusedError || error.reason === "review") {
          storeFailedSubmission(storageKey, {
            content, capability: request.capability, requestSnapshot: snapshot,
            submissionId, retryRequiresReview: true,
          });
          dispatch({ type: "REVIEW_FAILED_SUBMISSION", key, submissionId: replacedRow ?? replaces });
          report.onProblem({ code: "submissionRecoveryReview" });
        } else {
          report.onProblem({ code: "submissionRecoveryPending" });
        }
        return false;
      }
      const isRefusal = error instanceof AttachmentsRefusedError;
      const isOpen = key === conversations.get().selectedKey;
      if (isRefusal && isOpen) {
        clearFailedSubmission(storageKey, submissionId);
        forgetReplaced();
        step(() => {
          discardRow(key, replacedRow);
          giveBack(returnedMessage(
            key, content, { ...snapshot, submissionRequest: { ...command } }, files, error.refused,
          ));
        });
        return true;
      }
      const changed = error instanceof ConversationChangedError && session.sessionId;
      if (snapshot.replacementIntent === "retry" || (!isRefusal && !changed)) return false;
      // The server has dropped the original and did not take the new wording. From here on that is
      // an ordinary unsent message with its own id.
      const {
        replacesSubmissionId: _replaced, replacementRootSubmissionId: _root,
        replacementRequest: _request, ...unsent
      } = snapshot;
      const unsentSnapshot = { ...unsent, submissionRequest: { ...command } };
      if (!keep(unsentSnapshot)) return false;
      forgetReplaced();
      discardRow(key, replacedRow);
      if (isRefusal) {
        step(() => {
          begin(unsentSnapshot, false);
          dispatch({ type: "STREAM_END", key, status: "failed", submissionFailed: true });
        });
        const { missing } = returnedMessage(key, content, unsentSnapshot, files, error.refused);
        report.onProblem({ code: "filesRefused", missing });
        return true;
      }
      report.onProblem({ code: "refused", message: (error as Error).message });
      await reader.read(changed as string, { revalidate: true, transcriptOnly: true })
        .catch(() => undefined);
      return true;
    }
  }

  function sendAgain(
    message: OutgoingMessage, previousAnswer?: MessageItem, hasWaited = false,
  ): Promise<boolean> {
    if (!options.isRunning()) return Promise.resolve(false);
    if (!conversations.get().selectedKey) {
      dispatch({ type: "NEW_SESSION", key: options.newDraftKey() });
    }
    const { selectedKey, sessions } = conversations.get();
    const key = selectedKey!;
    if (previousAnswer) requests.previousAnswers.set(key, previousAnswer);
    return queue.holdDuring(async () => {
      const sent = await deliver(key, sessions[key], message, previousAnswer, hasWaited);
      if (!sent) putBack(key, previousAnswer);
      return sent;
    });
  }
  const send: MessageSender["send"] = (...message) => sendAgain(outgoingMessage(...message));
  const sendWaiting: MessageSender["sendWaiting"] = (...message) =>
    sendAgain(outgoingMessage(...message), undefined, true);

  /** To ask after waiting: `send` uses the conversation that is open then, and the student may have
   *  gone to another one, or have asked something else here. */
  function canStillSend(key: string, asked: number): boolean {
    const { selectedKey, sessions } = conversations.get();
    return asked === generation() && selectedKey === key && sessions[key]?.isStreaming === false;
  }

  /** What the student sees at this moment, with the unsent message in it. */
  function findUnsent(messageId: number, isBusy = (session: SessionEntry) => session.isStreaming) {
    const { selectedKey: key, sessions } = conversations.get();
    const session = key ? sessions[key] : undefined;
    const message = session?.messages.find(({ id }) => id === messageId);
    if (!key || !session || isBusy(session) || message?.role !== "user" ||
        !message.failedSubmission || !message.failedSubmissionId) return undefined;
    const { failedSubmissionId, requestSnapshot } = message;
    const rootId = requestSnapshot?.replacementRootSubmissionId ?? failedSubmissionId;
    return { key, session, message, failedSubmissionId, requestSnapshot, rootId };
  }

  async function edit(messageId: number, text: string): Promise<boolean> {
    const asked = generation();
    const content = text.trim();
    const { selectedKey: key, sessions } = conversations.get();
    const session = key ? sessions[key] : undefined;
    if (!content || !key || !session || session.isStreaming) return false;
    const unsent = findUnsent(messageId);
    if (unsent?.requestSnapshot && !unsent.message.failedSubmissionNeedsReview) {
      const { message, failedSubmissionId, requestSnapshot, rootId } = unsent;
      // Settle the saved wording first. Rewording an uncertain migrated request
      // cannot be allowed to drop its predecessor or turn a retry into an edit.
      if (requestSnapshot.upgradedSubmission || requestSnapshot.replacementIntent === "retry") {
        return false;
      }
      if (!(await server.supportsSubmissionReplacement()) || !canStillSend(key, asked)) return false;
      const pending = readFailedSubmissions(copiesOf(session)).find(rewords(rootId));
      const prior = snapshotIn(pending);
      const isSame = pending?.content === content && isRepeatable(prior?.replacementRequest);
      if (pending && !isSame) {
        if (!prior?.replacesSubmissionId || !prior.replacementRequest) return false;
        // The wording before this one may still arrive, or never have been sent. Settle it first:
        // replacing only its id would leave the delayed request free to run.
        // One of an older page is refused whenever it arrives.
        if (isRepeatable(prior.replacementRequest)) try {
          await server.replaceSubmission(
            prior.replacesSubmissionId, prior.replacementRequest, undefined,
            prior.replacementIntent === "retry" ? {
              intent: "retry", predecessorId: prior.replacementPredecessorId,
            } : undefined,
          );
          if (!canStillSend(key, asked)) return false;
        } catch (error) {
          // A refusal settles it as well: it will not run.
          if (!(error instanceof ConversationChangedError ||
            error instanceof AttachmentsRefusedError)) return false;
          if (!canStillSend(key, asked)) return false;
        }
      }
      const snapshot = { ...(isSame ? prior! : requestSnapshot), content };
      if (!isSame) {
        delete snapshot.replacementRequest;
        delete snapshot.replacesSubmissionId;
      }
      return send(content, undefined, undefined, undefined, {
        requestSnapshotOverride: snapshot,
        replacementIntent: prior?.replacementIntent ?? requestSnapshot.replacementIntent,
        replacementPredecessorId: prior?.replacementPredecessorId ??
          requestSnapshot.replacementPredecessorId,
        retrySubmissionId: isSame ? pending!.submissionId : undefined,
        replacesSubmissionId: isSame
          ? prior!.replacesSubmissionId : pending?.submissionId ?? failedSubmissionId,
        replacementRootSubmissionId: rootId,
        replacedMessageId: unsentRow(key, failedSubmissionId)?.id,
        parentMessageId: savedParent(message),
      });
    }
    const local = session.messages.find(({ id, role }) => id === messageId && role === "user");
    const { messages, seen, savedIds } = await reader.readSeen(session);
    const savedId = messageId > 0 ? messageId : savedIds.get(messageId);
    const original = messages.find(({ id, role }) => id === savedId && role === "user") ??
      (messageId > 0 ? local : undefined);
    if (original?.id === undefined || !canStillSend(key, asked)) return false;
    const snapshot = local?.requestSnapshot ?? original.requestSnapshot;
    return send(content, original.attachments, undefined, undefined, {
      parentMessageId: original.parentMessageId ?? null,
      editedMessageId: original.id,
      editedSubmissionId: local?.failedSubmissionId,
      newestSeenMessageId: newestSeenBelow(messages, seen, original.parentMessageId),
      // A new turn with today's model and language, which replaces no unsent message.
      requestSnapshotOverride: snapshot && withCurrentGenerationSettings(
        { ...snapshot, content, replacesSubmissionId: undefined, replacementRequest: undefined },
        session, options.language(),
      ),
    });
  }

  async function retryUnsent(messageId: number): Promise<boolean> {
    const unsent = findUnsent(messageId);
    if (!unsent?.requestSnapshot || unsent.message.failedSubmissionNeedsReview) return false;
    // The row forgets that it is being retried when the student looks at another conversation.
    const retry = JSON.stringify([generation(), unsent.failedSubmissionId]);
    const running = retries.get(retry) ??
      sendUnsent(unsent, unsent.requestSnapshot).finally(() => retries.delete(retry));
    retries.set(retry, running);
    return running;
  }

  async function sendUnsent(
    unsent: NonNullable<ReturnType<typeof findUnsent>>, requestSnapshot: MessageRequestSnapshot,
  ): Promise<boolean> {
    const asked = generation();
    const { key, session, message, failedSubmissionId, rootId } = unsent;
    if (requestSnapshot.upgradedSubmission) {
      const { upgradedSubmission: upgraded, ...snapshot } = requestSnapshot;
      const id = upgraded.request.client_submission_id;
      if (typeof id !== "string") return false;
      return send(message.content, undefined, undefined, undefined, {
        requestSnapshotOverride: {
          ...snapshot, replacementRequest: upgraded.request,
          submissionRequest: upgraded.request,
        },
        retrySubmissionId: id,
        replacesSubmissionId: failedSubmissionId,
        replacementIntent: "retry",
        replacementPredecessorId: upgraded.predecessorId,
        replacementRootSubmissionId: rootId,
        replacedMessageId: message.id,
      });
    }
    if (requestSnapshot.replacementIntent === "retry" && requestSnapshot.replacesSubmissionId) {
      // Keep the visible copy until recovery is settled, including after a refresh.
      return send(message.content, undefined, undefined, undefined, {
        requestSnapshotOverride: requestSnapshot,
        retrySubmissionId: failedSubmissionId,
        replacesSubmissionId: requestSnapshot.replacesSubmissionId,
        replacedMessageId: message.id,
      });
    }
    if (requestSnapshot.replacesSubmissionId) {
      if (!(await server.supportsSubmissionReplacement()) || !canStillSend(key, asked)) return false;
    }
    const pending = readFailedSubmissions(copiesOf(session)).find(rewords(rootId));
    if (pending && pending.submissionId !== failedSubmissionId) {
      const row = unsentRow(key, failedSubmissionId);
      return row?.id === undefined ? false : edit(row.id, pending.content);
    }
    const again = {
      requestSnapshotOverride: requestSnapshot, parentMessageId: savedParent(message),
    };
    // These can only go out as a new message, once the server is told to drop the old one:
    // an edit of a message that has been deleted, which can never be taken any more,
    const target = requestSnapshot.submissionRequest?.edited_message_id;
    const isTargetGone = typeof target === "number" && !requestSnapshot.replacementRequest &&
      !session.messages.some(({ id }) => id === target);
    // and one kept without its request or with that of an older page, which cannot be repeated.
    if (isTargetGone || (!isRepeatable(requestSnapshot.submissionRequest) &&
        !isRepeatable(requestSnapshot.replacementRequest))) {
      return send(message.content, undefined, undefined, undefined, {
        ...again,
        replacesSubmissionId: failedSubmissionId,
        replacementIntent: "retry",
        replacementRootSubmissionId: rootId,
        replacedMessageId: unsentRow(key, failedSubmissionId)?.id,
      });
    }
    // This very message moves to the end, under its own id.
    // One step: the row holds back a waiting message until it is gone, and `send` does so from
    // its start.
    return step(() => {
      discardRow(key, failedSubmissionId);
      return send(message.content, undefined, undefined, undefined, {
        ...again, retrySubmissionId: failedSubmissionId,
      });
    });
  }

  function discardUnsent(messageId: number): boolean {
    const unsent = messageId < 0
      ? findUnsent(messageId, (session) => session.isStreaming && !runsInOtherVersion(session))
      : undefined;
    if (!unsent) return false;
    const { key, session, message, failedSubmissionId, rootId } = unsent;
    const storageKey = copiesOf(session);
    for (const { submissionId } of readFailedSubmissions(storageKey, true).filter(rewords(rootId))) {
      if (submissionId && !clearFailedSubmission(storageKey, submissionId)) return false;
    }
    if (rootId !== failedSubmissionId && !clearFailedSubmission(storageKey, rootId)) return false;
    if (!clearFailedSubmission(storageKey, failedSubmissionId) &&
        !message.failedSubmissionNotSaved) return false;
    discardRow(key, failedSubmissionId);
    return true;
  }

  return { send, sendAgain, sendWaiting, edit, retryUnsent, discardUnsent };
}
