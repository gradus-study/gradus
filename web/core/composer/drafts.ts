// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * What the student has written and not sent: one draft for each conversation, and one for the new
 * conversation that has no id yet.
 *
 * Every change is stored at once, so a reload needs no goodbye. The page keeps its own copy as
 * well, for a browser that stores nothing.
 *
 * With the same conversation in two tabs, a tab shows what the other one writes as long as that
 * continues what it has itself. When both have changed the text without knowing of each other,
 * each keeps its own on screen and the last change is what is stored.
 */
import {
  onPageAccountLeft, onRecoveryPrincipalChange, pageAccount, recoveryPrincipal,
} from "../account/recovery-principal";
import { randomUuid } from "../random-uuid";
import {
  browserStorage, dynamicStorageKey, parseStorageValue, physicalStorageKey, type StorageKey,
} from "../storage";
import { createStore, type Readable } from "../store";
import { activeWorkspaceId } from "../workspace";
import { type DraftAttachment, toDraftAttachment } from "./pending-files";
import { onUploadStored } from "./uploads";

export interface DraftContent {
  text: string;
  /** Stored with the next change of the words or files. */
  selection: { anchor: number; head: number } | null;
  /** Also those that this page cannot use: `fromDraftAttachment` tells. */
  attachments: DraftAttachment[];
}

/** After another account has taken over, it is empty and does nothing any more. */
export interface Draft {
  content: Readable<DraftContent>;
  /** False when a reload would not find what is shown here. */
  isKept: Readable<boolean>;
  change(part: Partial<DraftContent>): void;
  /** Empty it, for a message on its way. */
  take(): DraftContent;
  /** The message was not accepted: it goes in front of what has been written since. */
  putBack(content: DraftContent): void;
  /** The new conversation has got its id; to be told before it is opened by that. */
  named(sessionId: string): void;
}

export interface Drafts {
  /** The draft of a conversation, the same object each time. Null for the new conversation; once a
   *  message was taken from that one, the next call begins another. Wait for `checkAccount()`
   *  first, and open again once the account has changed: a draft that is opened while nobody is
   *  known is never stored. */
  open(sessionId: string | null): Draft;
  /** Begin to work, before anything is opened. Returns what ends it. */
  begin(): () => void;
}

/** How many changes of each page a draft contains, by the page's id. */
type Changes = Record<string, number>;
type StoredDraft = DraftContent & { changes: Changes };

const EMPTY: DraftContent = { text: "", selection: null, attachments: [] };
const isEmpty = ({ text, attachments }: DraftContent) => !text && !attachments.length;
const DAY_MS = 24 * 60 * 60 * 1000;

const storageKey = (name: string): StorageKey<StoredDraft | null> => dynamicStorageKey({
  scope: "local", version: 1, fallback: null,
  validate: (value: unknown): value is StoredDraft | null => {
    const draft = value as Partial<StoredDraft> | null;
    return draft === null || (typeof draft === "object" && typeof draft.text === "string" &&
      Array.isArray(draft.attachments) && typeof draft.changes === "object" &&
      draft.changes !== null);
  },
}, `drafts.${name}`);

const contains = (all: Changes, some: Changes) =>
  Object.entries(some).every(([page, count]) => (all[page] ?? 0) >= count);

/** With the place on the server of every file that has arrived. */
const withArrived = (attachments: DraftAttachment[]) =>
  attachments.map((item) => toDraftAttachment({ ...item, type: item.type ?? "file" }));

function joined(first: DraftContent, then: DraftContent): DraftContent {
  const start = first.text && then.text ? `${first.text}\n\n` : first.text;
  const { selection } = then;
  return {
    text: start + then.text,
    selection: selection && {
      anchor: selection.anchor + start.length, head: selection.head + start.length,
    },
    attachments: [...first.attachments, ...then.attachments],
  };
}

/** Emptied drafts stay a while, for the other tabs. */
function removeEmptied(): void {
  for (const [name, raw] of browserStorage.listRaw("local", physicalStorageKey(storageKey("")))) {
    const parsed = parseStorageValue(storageKey(""), raw);
    if (!parsed.ok || !parsed.value || !isEmpty(parsed.value)) continue;
    const { writtenAt } = JSON.parse(raw) as { writtenAt: number };
    if (Date.now() - writtenAt > DAY_MS) browserStorage.removeRaw("local", name);
  }
}

interface HeldDraft extends Draft {
  hasBegun(): boolean;
  /** Its place in the storage is another one's now. */
  giveUpPlace(): void;
  noteUpload(key: string): void;
  catchUp(): void;
  end(): void;
}

export function createDrafts(): Drafts {
  const page = randomUuid();
  const held = new Map<string, HeldDraft>();
  /** Also those that have lost their place there. */
  const everyone = new Set<HeldDraft>();
  let isSignedOut = false;
  /** Counted for the page and never reset, so that no two changes look the same. */
  let changeCount = 0;

  /** Null while nobody is known; what is written then is not stored. */
  const owner = () => isSignedOut ? null : recoveryPrincipal() ?? pageAccount();
  const nameOf = (account: string | null, sessionId: string | null) =>
    [account ?? "", sessionId === null ? "new" : "in", sessionId ?? activeWorkspaceId()]
      .map(encodeURIComponent).join(":");

  function hold(account: string | null, sessionId: string | null): HeldDraft {
    let name = nameOf(account, sessionId);
    let place: StorageKey<StoredDraft | null> | null = null;
    let changes: Changes = {};
    let unsubscribe = () => {};
    let isNew = sessionId === null;
    let hasBegun = false;
    let isOver = false;
    const content = createStore(EMPTY);
    const isKept = createStore(true);

    const read = () => place && browserStorage.read(place);
    /** Another page has stored something that this one did not know of. */
    const isOvertaken = () => !contains(changes, read()?.changes ?? {});

    function receive(theirs: StoredDraft | null): void {
      if (isOver || !contains(theirs?.changes ?? {}, { [page]: changes[page] ?? 0 })) {
        // This page has words that they do not.
        if (!isEmpty(content.get())) isKept.set(false);
        return;
      }
      changes = theirs?.changes ?? {};
      const { text, selection, attachments } = theirs ?? EMPTY;
      content.set({ text, selection, attachments });
      isKept.set(true);
    }

    function clearPlace(from: StorageKey<StoredDraft | null>): void {
      // What was written elsewhere is not this page's to take away.
      if (isOvertaken()) return;
      // Another page that has written here has to see that its words are in what was cleared.
      const isKnownElsewhere = Object.keys(changes).some((other) => other !== page);
      if (isKnownElsewhere && browserStorage.write(from, { ...EMPTY, changes })) return;
      browserStorage.remove(from);
      changes = {};
    }

    function store(): void {
      const now = content.get();
      if (!place) return isKept.set(isEmpty(now));
      if (!isEmpty(now)) {
        return isKept.set(browserStorage.write(place, { ...now, changes }));
      }
      isKept.set(true);
      clearPlace(place);
    }

    function set(next: DraftContent): void {
      changes = { ...changes, [page]: changeCount += 1 };
      content.set({ ...next, attachments: withArrived(next.attachments) });
      store();
    }

    function settle(): void {
      held.set(name, draft);
      if (account === null) return;
      place = storageKey(name);
      unsubscribe = browserStorage.subscribe(place, receive);
    }

    function giveUpPlace(): void {
      unsubscribe();
      if (held.get(name) === draft) held.delete(name);
      if (place) clearPlace(place);
      place = null;
      changes = {};
      store();
    }

    const draft: HeldDraft = {
      content,
      isKept,
      change(part) {
        if (isOver) return;
        const before = content.get();
        const next = { ...before, ...part };
        if (next.text === before.text && next.attachments === before.attachments) {
          content.set(next);
        } else {
          set(next);
        }
      },
      take() {
        const taken = content.get();
        hasBegun = true;
        if (!isOver) set(EMPTY);
        return taken;
      },
      putBack(back) {
        if (isOver) return;
        hasBegun = false;
        set(joined(back, content.get()));
      },
      named(id) {
        if (isOver || !isNew) return;
        isNew = false;
        giveUpPlace();
        name = nameOf(account, id);
        settle();
        const there = read();
        if (there) changes = { ...there.changes, ...changes };
        if (there || !isEmpty(content.get())) set(joined(there ?? EMPTY, content.get()));
      },
      hasBegun: () => hasBegun,
      giveUpPlace,
      noteUpload(key) {
        const now = content.get();
        if (!now.attachments.some(({ uploadKey }) => uploadKey === key)) return;
        if (isOvertaken()) content.set({ ...now, attachments: withArrived(now.attachments) });
        else set(now);
      },
      catchUp: () => receive(read()),
      end() {
        isOver = true;
        unsubscribe();
        content.set(EMPTY);
        isKept.set(true);
      },
    };
    settle();
    receive(read());
    return draft;
  }

  function endAll(): void {
    const all = [...everyone];
    everyone.clear();
    held.clear();
    all.forEach((draft) => draft.end());
  }

  return {
    open(sessionId) {
      const account = owner();
      const before = held.get(nameOf(account, sessionId));
      if (before && !(sessionId === null && before.hasBegun())) return before;
      before?.giveUpPlace();
      const draft = hold(account, sessionId);
      everyone.add(draft);
      return draft;
    },
    begin() {
      removeEmptied();
      // A page that the browser had put aside was told of nothing.
      const catchUp = () => everyone.forEach((draft) => draft.catchUp());
      window.addEventListener("pageshow", catchUp);
      const stops = [
        onUploadStored((key) => everyone.forEach((draft) => draft.noteUpload(key))),
        onPageAccountLeft(() => {
          isSignedOut = true;
          endAll();
        }),
        onRecoveryPrincipalChange(() => {
          if (recoveryPrincipal()) isSignedOut = false;
        }),
        () => window.removeEventListener("pageshow", catchUp),
        endAll,
      ];
      return () => stops.forEach((stop) => stop());
    },
  };
}
