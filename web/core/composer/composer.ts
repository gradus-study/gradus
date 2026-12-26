// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The box in which the student writes the next message of a conversation.
 *
 * An interface shows `state` and passes on what the student does. Sending is one call: it waits for
 * the files, hands the message over, and empties the box or puts everything back.
 */
import type { MessageAttachment } from "../turn/attachments";
import type { Status } from "../turn/conversation-status";
import { quoteAttachment, quoteText } from "../turn/quote-attachments";
import { keepSame } from "../turn/keep-same";
import type { TurnReport } from "../turn/turn-report";
import { createStore, type Readable } from "../store";
import { randomUuid } from "../random-uuid";
import { asOrdinary, type DraftContent, type Drafts, type Edit } from "./drafts";
import { fileSizeLimit, loadAttachmentLimits, MESSAGE_LIMITS } from "./limits";
import {
  type AttachmentFailure, type AttachmentRejectionReason, discardPending, type DraftAttachment,
  fileToPendingAttachment, fromDraftAttachment, fromMessageAttachment, newFileTotals,
  pendingPreviewUrl, pendingUpload, prepareAttachmentFiles, selectAttachmentFiles,
  toDraftAttachment, toOutgoingAttachment,
} from "./pending-files";
import { retryUpload, subscribeToUploads, type UploadState } from "./uploads";

type UploadFailure = Extract<UploadState, { state: "failed" }>["failure"];

export interface ComposerItem {
  /** Stays the same while the file is uploaded. */
  id: string;
  kind: "file" | "quote";
  /** Of a quote, `text` is what to show. */
  name: string;
  text?: string;
  mimeType?: string;
  bytes?: number;
  /** One that failed stays until the student takes it away, and nothing is sent before that. */
  state:
    | { is: "preparing" }
    | { is: "uploading"; percent: number }
    | { is: "ready" }
    | {
      is: "failed"; code: AttachmentFailure | UploadFailure; canRetry: boolean;
      /** What it is too large or too many for: bytes, or photos. */
      limit?: number;
    };
  previewUrl?: string;
}

export interface ComposerState {
  text: string;
  /** Where the caret was, for a box that is shown again. */
  selection: DraftContent["selection"];
  items: ComposerItem[];
  /** `files`: waits for them, which `cancelSend` ends. `message`: is being handed over. */
  sending: "files" | "message" | null;
  /** The key of the question that this is a new wording of. It can go out while nothing is being
   *  answered and that question is on screen. */
  rewording: string | null;
  canSend: boolean;
  /** False when the browser cannot store it: a reload would lose it. */
  isKept: boolean;
}

/** Of a conversation that is not open any more it does nothing, apart from what has begun. */
export interface Composer {
  state: Readable<ComposerState>;
  write(text: string, selection?: DraftContent["selection"]): void;
  /** From a choice, a drop or a paste. Each is listed at once. */
  addFiles(files: File[]): void;
  quote(passage: string): void;
  remove(itemId: string): void;
  /** Upload a file again whose state says `canRetry`. */
  retry(itemId: string): void;
  /** True once the message was taken. Otherwise everything is in the box, or was not sent because
   *  the message before is still on its way. The tutor's question takes the words only. */
  send(): Promise<boolean>;
  cancelSend(): void;
  /** Put a saved question into the box, with its files and quotes. What is there now comes back
   *  once the wording is sent or dropped. False when another one is being reworded, or a message is
   *  being handed over. */
  reword(messageKey: string): boolean;
  stopRewording(): void;
}

/** The conversation as its composer sees it. */
export interface ComposerPlace {
  status: Readable<Status>;
  isCurrent(): boolean;
  /** Follow `outcome`, also when the conversation is not open any more. */
  subscribe(listener: () => void): () => void;
  /** Of a new conversation: the id it has got, `lost` when it will get none, or neither yet. */
  outcome(): { id: string } | "lost" | null;
  /** Like `Conversation.ask`, but what was not taken stays with the composer. `waitingId`: it is
   *  only in the memory of this page as long as it `isWaiting`. */
  say(text: string, files: MessageAttachment[], edit?: Edit):
    Promise<{ text: boolean; files: boolean; waitingId?: string }>;
  /** Null once the conversation itself is gone from this page. */
  isWaiting(id: string): boolean | null;
  /** Take over `status.returned`. */
  tookReturned(): Edit | undefined;
  /** What a question on screen says; null when it is no saved one. */
  question(key: string): { edit: Edit; text: string; files: MessageAttachment[] } | null;
  /** `missing`: this page does not have that question, which another page may have. */
  find(edit: Edit): { key: string; is: "inView" | "elsewhere" | "missing" | "notLoaded" };
}

export interface OpenedComposer {
  /** For the interface. From now on it takes in what comes back from the conversation. */
  use(): Composer;
  /** A message that waited and was taken back. */
  putBack(message: { text: string; files: MessageAttachment[] }): void;
  /** The conversation is being read from the server. Call the result once all of it is there. */
  reading(): () => void;
  /** Another conversation is open. */
  leave(): void;
}

const NOTHING: DraftContent = { text: "", selection: null, attachments: [] };
const NOWHERE = new Set<Status["phase"]>(["loading", "unavailable", "accountChanged"]);

const idOf = ({ uploadKey, stored, sent, text, filename }: DraftAttachment) =>
  uploadKey ?? stored?.id ?? sent?.id ?? (text ? `quote:${text}` : `name:${filename}`);

const isUnderWay = ({ state: { is } }: ComposerItem) => is === "preparing" || is === "uploading";

const failureOf = (reason: AttachmentRejectionReason): AttachmentFailure =>
  reason === "quota" ? "message_too_large" : reason;

/** About as long as a timer can wait. */
const DAYS_MS = 24 * 24 * 60 * 60 * 1000;

/** The composers of one page. */
export function createComposers(drafts: Drafts, onProblem: TurnReport["onProblem"]) {
  /** The files that are being redrawn or checked, and have no upload yet. */
  const preparing = new Set<string>();

  function stateOf(item: DraftAttachment): ComposerItem["state"] {
    if (item.failed) return { is: "failed", ...item.failed, canRetry: false };
    if (item.uploadKey && preparing.has(item.uploadKey)) return { is: "preparing" };
    const pending = fromDraftAttachment(item);
    // Its page was loaded again before it had arrived.
    if (!pending) return { is: "failed", code: "interrupted", canRetry: false };
    const upload = pendingUpload(pending);
    if (upload?.state === "uploading") return { is: "uploading", percent: upload.percent };
    if (upload?.state !== "failed") return { is: "ready" };
    return { is: "failed", code: upload.failure, canRetry: upload.retryable };
  }
  function itemOf(item: DraftAttachment): ComposerItem {
    const { filename: name, mimeType, size: bytes, text } = item;
    const pending = fromDraftAttachment(item);
    return {
      id: idOf(item), kind: text ? "quote" : "file", name, text, mimeType, bytes,
      state: stateOf(item),
      previewUrl: pending && !text ? pendingPreviewUrl(pending) : undefined,
    };
  }

  return function openComposer(place: ComposerPlace, sessionId: string | null): OpenedComposer {
    const draft = drafts.open(sessionId);
    const { content } = draft;
    let sending: ComposerState["sending"] = null;
    let isUsed = false;
    let stopWaiting: (() => void) | undefined;
    let expiry: ReturnType<typeof setTimeout> | undefined;
    /** What the messages brought, as it was in the box. */
    let sentFiles: DraftAttachment[] = [];
    /** What waits for the running answer, the latest first. */
    let waiting: { taken: DraftContent; forget(): void }[] = [];

    function draw(): ComposerState {
      const { text, selection, attachments, rewording } = content.get();
      const items = attachments.map(itemOf);
      const question = rewording && place.find(rewording.edit);
      const { phase } = place.status.get();
      // The tutor's question is answered in words, whatever the files are at.
      const hasEnough = phase === "waitingForStudent" ? text.trim()
        : (text.trim() || items.length) && !items.some(({ state }) => state.is === "failed");
      const canSend = sending === null && place.isCurrent() && !NOWHERE.has(phase) &&
        Boolean(hasEnough) && (!rewording || (phase === "idle" && question?.is === "inView"));
      return {
        text, selection, items, sending, canSend, isKept: draft.isKept.get(),
        rewording: question?.key ?? null,
      };
    }
    const state = createStore(draw());
    function look(): void {
      state.set(keepSame(state.get(), draw()));
      clearTimeout(expiry);
      const ends = content.get().attachments.flatMap(({ stored, inMessage }) =>
        stored?.expiresAt && !inMessage && stored.expiresAt * 1000 > Date.now()
          ? stored.expiresAt * 1000 : []);
      const left = Math.min(...ends) - Date.now();
      if (left < DAYS_MS) expiry = setTimeout(look, left);
    }
    const setSending = (now: ComposerState["sending"]) => {
      sending = now;
      look();
    };

    const missing = (filename: string): DraftAttachment =>
      ({ filename, uploadKey: randomUuid(), failed: { code: "missing" } });
    /** The files of a message as the box has them. */
    const inBox = (files: MessageAttachment[]) => files.map((file) => {
      const pending = fromMessageAttachment(file);
      return sentFiles.find(({ stored }) => stored && stored.id === file.id) ??
        (pending ? toDraftAttachment(pending) : missing(file.filename ?? ""));
    });
    /** What came back from the conversation. */
    function takeReturned(): void {
      const { returned } = place.status.get();
      if (!isUsed || !returned || !place.isCurrent()) return;
      const edit = place.tookReturned();
      const { text, files, refused } = returned;
      draft.putBack({
        text, selection: null, attachments: [...inBox(files), ...(refused ?? []).map(missing)],
        ...(edit ? { rewording: { edit, before: NOTHING } } : {}),
      });
      if (refused) onProblem({ code: "filesRefused", missing: refused });
    }

    const isIn = (itemId: string, { attachments }: DraftContent) =>
      attachments.some((item) => idOf(item) === itemId);
    /** The text that has this file: in the box, or put aside for a wording. */
    function textWith(itemId: string): DraftContent {
      const now = content.get();
      return now.rewording && !isIn(itemId, now) ? now.rewording.before : now;
    }
    const find = (itemId: string) =>
      textWith(itemId).attachments.find((item) => idOf(item) === itemId);
    function replace(itemId: string, ...by: DraftAttachment[]): void {
      const { rewording } = content.get();
      const text = textWith(itemId);
      const attachments = text.attachments.flatMap((item) => idOf(item) === itemId ? by : [item]);
      if (rewording?.before !== text) return draft.change({ attachments });
      draft.change({ rewording: { ...rewording, before: { ...text, attachments } } });
    }
    /** The question of the wording, once this page has had it. */
    let known: number | undefined;
    /** Without its question, a wording becomes ordinary words. Another tab can have asked that
     *  question just now, so it is gone only when it was here before, or when the server does not
     *  have it either. */
    function checkRewording(isRead = false): void {
      const now = content.get();
      if (!now.rewording || !place.isCurrent()) return;
      const { messageId } = now.rewording.edit;
      const { is } = place.find(now.rewording.edit);
      if (is === "inView" || is === "elsewhere") known = messageId;
      if (is !== "missing" || !(isRead || known === messageId)) return;
      draft.change({ rewording: undefined, ...asOrdinary(now) });
    }

    async function prepare(key: string, file: File): Promise<void> {
      const { prepared: [prepared], unreadable } =
        await prepareAttachmentFiles([file], () => Boolean(find(key)));
      const limits = await loadAttachmentLimits();
      const placeholder = find(key);
      // Taken away meanwhile, or the account has changed.
      if (!placeholder) return;
      const others = textWith(key).attachments.flatMap((item) =>
        item.uploadKey && preparing.has(item.uploadKey) ? [] : fromDraftAttachment(item) ?? []);
      const { accepted, rejected } =
        selectAttachmentFiles(prepared ? [prepared] : [], newFileTotals(others), limits);
      preparing.delete(key);
      if (accepted.length) {
        return replace(key, toDraftAttachment(fileToPendingAttachment(accepted[0], key)));
      }
      const { name, reason } = [...unreadable, ...rejected][0];
      const limit = {
        too_large: fileSizeLimit(name, limits), quota: MESSAGE_LIMITS.bytes,
        too_many_photos: MESSAGE_LIMITS.photos,
      }[reason as string];
      replace(key, { ...placeholder, failed: { code: failureOf(reason), ...(limit ? { limit } : {}) } });
    }

    /** False when a file failed, or something else came first. */
    function filesArrived(): Promise<boolean> {
      return new Promise((resolve) => {
        const check = () => {
          const { items } = state.get();
          const isAsked = place.status.get().phase === "waitingForStudent";
          if (isAsked || items.some((item) => item.state.is === "failed")) finish(false);
          else if (!items.some(isUnderWay)) finish(true);
        };
        const stop = state.subscribe(check);
        const stopStatus = place.status.subscribe(check);
        const finish = (haveArrived: boolean) => {
          stop();
          stopStatus();
          stopWaiting = undefined;
          resolve(haveArrived);
        };
        stopWaiting = () => finish(false);
        check();
      });
    }

    async function handOver(): Promise<boolean> {
      // Should the tutor's question be over, the words go as a message: with all files or none.
      const { attachments } = content.get();
      const taken = draft.take(
        attachments.some((item) => stateOf(item).is !== "ready") ? attachments : []);
      sentFiles = [...taken.attachments, ...sentFiles];
      const files = taken.attachments.flatMap((item) => fromDraftAttachment(item) ?? []);
      let isTaken: Awaited<ReturnType<ComposerPlace["say"]>> = { text: false, files: false };
      try {
        isTaken = await place.say(
          taken.text, files.map(toOutgoingAttachment), taken.rewording?.edit);
      } finally {
        if (!isTaken.text) draft.putBack(taken);
        else if (isTaken.waitingId) keepWhileWaiting(isTaken.waitingId, taken);
        else {
          if (!isTaken.files && files.length) draft.putBack({ ...taken, text: "", selection: null });
          draft.arrived(taken);
        }
        settle();
      }
      return isTaken.text;
    }

    /** Once it is not in the queue any more, the turn has read it, the browser has it as an unsent
     *  message, or it is in the box again. */
    function keepWhileWaiting(id: string, taken: DraftContent): void {
      const check = () => {
        const isWaiting = place.isWaiting(id);
        if (isWaiting) return;
        one.forget();
        if (isWaiting === false) draft.arrived(taken);
        else draft.letGo(taken);
      };
      const stop = place.subscribe(check);
      const one = { taken, forget() {
        stop();
        waiting = waiting.filter((other) => other !== one);
      } };
      waiting = [one, ...waiting];
      check();
    }

    /** A new conversation has got its id, or never will. */
    function settle(): void {
      const outcome = place.outcome();
      if (!outcome) return draft.begun();
      if (outcome === "lost") {
        // Nobody can go back to where they wait.
        if (!place.isCurrent()) waiting.forEach(({ taken, forget }) => {
          forget();
          draft.putBack(taken);
        });
        return draft.giveUp();
      }
      stopOutcome();
      draft.named(outcome.id);
    }
    const stopOutcome = sessionId === null ? place.subscribe(settle) : () => {};

    const stops = [
      content.subscribe(() => {
        checkRewording();
        look();
      }),
      draft.isKept.subscribe(look), subscribeToUploads(look),
      place.status.subscribe(() => {
        takeReturned();
        look();
      }),
      // Another version on screen changes nothing in the status.
      place.subscribe(() => {
        if (!content.get().rewording) return;
        checkRewording();
        look();
      }),
    ];
    checkRewording();
    look();

    const composer: Composer = {
      state,
      write(text, selection = null) {
        if (!place.isCurrent()) return;
        if (text !== content.get().text) stopWaiting?.();
        draft.change({ text, selection });
      },
      addFiles(files) {
        if (!place.isCurrent() || !files.length) return;
        const added = files.map((file) => ({ file, key: randomUuid() }));
        added.forEach(({ key }) => preparing.add(key));
        draft.change({ attachments: [...content.get().attachments, ...added.map(({ file, key }) => ({
          type: "file", filename: file.name, size: file.size, mimeType: file.type || undefined,
          uploadKey: key,
        }))] });
        // One at a time: redrawing several huge photos at once can exhaust a phone.
        void added.reduce((before, { key, file }) => before.then(() => prepare(key, file))
          .catch(() => {
            // It cannot be read; the item says that it broke off.
          }).finally(() => {
            preparing.delete(key);
            look();
          }), Promise.resolve());
      },
      quote(passage) {
        const quote = quoteAttachment(passage);
        if (!quote || !place.isCurrent()) return;
        const { attachments } = content.get();
        if (attachments.some((item) => item.text && quoteText(item) === quote.text)) return;
        draft.change({ attachments: [...attachments, toDraftAttachment(quote)] });
      },
      remove(itemId) {
        const item = place.isCurrent() ? find(itemId) : undefined;
        if (!item) return;
        const pending = fromDraftAttachment(item);
        replace(itemId);
        if (pending) discardPending(pending);
      },
      retry(itemId) {
        const item = place.isCurrent() ? find(itemId) : undefined;
        if (item?.uploadKey) retryUpload(item.uploadKey);
      },
      async send() {
        look();
        if (!state.get().canSend) return false;
        try {
          if (place.status.get().phase !== "waitingForStudent" &&
              state.get().items.some(isUnderWay)) {
            setSending("files");
            if (!await filesArrived() || !place.isCurrent()) return false;
          }
          setSending("message");
          return await handOver();
        } finally {
          setSending(null);
        }
      },
      cancelSend: () => stopWaiting?.(),
      reword(messageKey) {
        const question = place.isCurrent() && !sending ? place.question(messageKey) : null;
        if (!question) return false;
        const { rewording, ...before } = content.get();
        if (rewording) return rewording.edit.messageId === question.edit.messageId;
        const { edit, text, files } = question;
        draft.change({
          text, selection: null, attachments: inBox(files), rewording: { edit, before },
        });
        return true;
      },
      stopRewording() {
        const { rewording, attachments } = content.get();
        if (!rewording || !place.isCurrent()) return;
        stopWaiting?.();
        draft.change({ rewording: undefined, ...rewording.before });
        attachments.map(fromDraftAttachment).forEach((item) => item && discardPending(item));
      },
    };
    return {
      use() {
        if (!isUsed) {
          isUsed = true;
          takeReturned();
        }
        return composer;
      },
      putBack: ({ text, files }) =>
        draft.putBack({ text, selection: null, attachments: inBox(files) }),
      reading() {
        // One that comes later can be of a question that the server did not have then.
        const before = content.get().rewording?.edit.messageId;
        return () => checkRewording(
          before !== undefined && content.get().rewording?.edit.messageId === before);
      },
      leave() {
        stopWaiting?.();
        stops.forEach((stop) => stop());
        settle();
        look();
        clearTimeout(expiry);
      },
    };
  };
}
