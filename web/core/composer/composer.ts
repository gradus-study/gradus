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
import type { DraftContent, Drafts } from "./drafts";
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
}

/** The conversation as its composer sees it. */
export interface ComposerPlace {
  status: Readable<Status>;
  isCurrent(): boolean;
  /** Follow `outcome`, also when the conversation is not open any more. */
  subscribe(listener: () => void): () => void;
  /** Of a new conversation: the id it has got, `lost` when it will get none, or neither yet. */
  outcome(): { id: string } | "lost" | null;
  /** Like `Conversation.ask`, but what was not taken stays with the composer. */
  say(text: string, files: MessageAttachment[]): Promise<{ text: boolean; files: boolean }>;
  tookReturned(): void;
}

export interface OpenedComposer {
  /** For the interface. From now on it takes in what comes back from the conversation. */
  use(): Composer;
  /** Another conversation is open. */
  leave(): void;
}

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
    /** What the last message brought, as it was in the box. */
    let lastFiles: DraftAttachment[] = [];

    function draw(): ComposerState {
      const { text, selection, attachments } = content.get();
      const items = attachments.map(itemOf);
      const { phase } = place.status.get();
      // The tutor's question is answered in words, whatever the files are at.
      const hasEnough = phase === "waitingForStudent" ? text.trim()
        : (text.trim() || items.length) && !items.some(({ state }) => state.is === "failed");
      const canSend = sending === null && place.isCurrent() && !NOWHERE.has(phase) &&
        Boolean(hasEnough);
      return { text, selection, items, sending, canSend, isKept: draft.isKept.get() };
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

    /** What came back from the conversation. */
    function takeReturned(): void {
      const { returned } = place.status.get();
      if (!isUsed || !returned || !place.isCurrent()) return;
      place.tookReturned();
      const { text, files, refused } = returned;
      const attachments = files.flatMap((file) => {
        const known = lastFiles.find(({ stored }) => stored && stored.id === file.id);
        const pending = known ? null : fromMessageAttachment(file);
        return known ?? (pending ? toDraftAttachment(pending) : []);
      });
      const missing = (refused ?? []).map((filename): DraftAttachment =>
        ({ filename, uploadKey: randomUuid(), failed: { code: "missing" } }));
      draft.putBack({ text, selection: null, attachments: [...attachments, ...missing] });
      if (refused) onProblem({ code: "filesRefused", missing: refused });
    }

    const find = (itemId: string) =>
      content.get().attachments.find((item) => idOf(item) === itemId);
    const replace = (itemId: string, ...by: DraftAttachment[]) => draft.change({
      attachments: content.get().attachments.flatMap((item) => idOf(item) === itemId ? by : [item]),
    });

    async function prepare(key: string, file: File): Promise<void> {
      const { prepared: [prepared], unreadable } =
        await prepareAttachmentFiles([file], () => Boolean(find(key)));
      const limits = await loadAttachmentLimits();
      const placeholder = find(key);
      // Taken away meanwhile, or the account has changed.
      if (!placeholder) return;
      const others = content.get().attachments.flatMap((item) =>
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
      lastFiles = taken.attachments;
      const files = taken.attachments.flatMap((item) => fromDraftAttachment(item) ?? []);
      let isTaken = { text: false, files: false };
      try {
        isTaken = await place.say(taken.text, files.map(toOutgoingAttachment));
      } finally {
        if (!isTaken.text) draft.putBack(taken);
        else {
          if (!isTaken.files && files.length) draft.putBack({ ...taken, text: "", selection: null });
          draft.arrived(taken);
        }
        settle();
      }
      return isTaken.text;
    }

    /** A new conversation has got its id, or never will. */
    function settle(): void {
      const outcome = place.outcome();
      if (!outcome) return draft.begun();
      if (outcome === "lost") return draft.giveUp();
      stopOutcome();
      draft.named(outcome.id);
    }
    const stopOutcome = sessionId === null ? place.subscribe(settle) : () => {};

    const stops = [
      content.subscribe(look), draft.isKept.subscribe(look), subscribeToUploads(look),
      place.status.subscribe(() => {
        takeReturned();
        look();
      }),
    ];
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
    };
    return {
      use() {
        if (!isUsed) {
          isUsed = true;
          takeReturned();
        }
        return composer;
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
