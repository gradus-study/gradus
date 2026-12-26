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
 *
 * What was taken out to be sent is stored on its own until it has arrived, and so is what was
 * written under a first question that has no id yet while a second new conversation is open. The
 * page that put it there brings it back by itself; when that page is gone, the next one does.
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
  /** Empty it but for the files to `keep`, for a message on its way. A reload brings back what was
   *  taken until `arrived`. */
  take(keep?: DraftAttachment[]): DraftContent;
  /** Something else keeps what was taken from now on. */
  arrived(taken: DraftContent): void;
  /** What was taken was not accepted: it goes in front of what has been written since. */
  putBack(content: DraftContent): void;
  /** A first question was asked in the new conversation: the next `open` begins another. */
  begun(): void;
  /** The new conversation has got its id; to be told before it is opened by that. */
  named(sessionId: string): void;
  /** The new conversation will get no id and nobody can go back to it: what is still written there
   *  goes to the next new one with an empty box. */
  giveUp(): void;
}

export interface Drafts {
  /** The draft of a conversation, the same object each time. Null for the new conversation, which
   *  is another one after `take` or `begun`. Wait for `checkAccount()`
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
/** Longer than a message can take until it is on screen or back in the box. At worst it waits for
 *  each of these to give up: an answer to the tutor (12 s to connect, 30 s to be confirmed), reading
 *  whether that one was taken (30 s), a change of the learning mode (two requests of 30 s), another
 *  version to stop (15 s) and reading the versions of a question (30 s). That is about 3 minutes. */
const ON_ITS_WAY_MS = 5 * 60 * 1000;

const storageKey = (name: string): StorageKey<StoredDraft | null> => dynamicStorageKey({
  scope: "local", version: 1, fallback: null,
  validate: (value: unknown): value is StoredDraft | null => {
    const draft = value as Partial<StoredDraft> | null;
    return draft === null || (typeof draft === "object" && typeof draft.text === "string" &&
      Array.isArray(draft.attachments) && typeof draft.changes === "object" &&
      draft.changes !== null);
  },
}, `drafts.${name}`);

/** Kept aside for the draft it came from. */
interface Aside { content: DraftContent; tab: string; at: number }
const asideKey = (name: string): StorageKey<Aside | null> => dynamicStorageKey({
  scope: "local", version: 1, fallback: null,
  validate: (value: unknown): value is Aside | null => {
    const { content, tab, at } = (value ?? {}) as Partial<Aside>;
    return value === null || (typeof content?.text === "string" &&
      Array.isArray(content.attachments) && typeof tab === "string" && typeof at === "number");
  },
}, `drafts-aside.${name}`);

/** The same after a reload, which another tab is not. */
function thisTab(): string {
  const before = browserStorage.readRaw("session", "gradus:tab");
  const tab = before ?? randomUuid();
  if (!before) browserStorage.writeRaw("session", "gradus:tab", tab);
  return tab;
}

const contains = (all: Changes, some: Changes) =>
  Object.entries(some).every(([page, count]) => (all[page] ?? 0) >= count);

/** With the place on the server of every file that has arrived. */
const withArrived = (attachments: DraftAttachment[]) =>
  attachments.map((item) => item.failed
    ? item : toDraftAttachment({ ...item, type: item.type ?? "file" }));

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
  /** Bring back what no page looks after any more. */
  recover(): void;
  noteUpload(key: string): void;
  catchUp(): void;
  end(): void;
}

export function createDrafts(): Drafts {
  const page = randomUuid();
  const held = new Map<string, HeldDraft>();
  /** Also those that have lost their place there. */
  const everyone = new Set<HeldDraft>();
  /** What this page looks after itself, by its place in the storage. */
  const aside = new Map<string, DraftContent>();
  const tab = thisTab();
  let isSignedOut = false;
  /** Counted for the page and never reset, so that no two changes look the same. */
  let changeCount = 0;

  /** Null while nobody is known; what is written then is not stored. */
  const owner = () => isSignedOut ? null : recoveryPrincipal() ?? pageAccount();
  const nameOf = (account: string | null, sessionId: string | null) =>
    [account ?? "", sessionId === null ? "new" : "in", sessionId ?? activeWorkspaceId()]
      .map(encodeURIComponent).join(":");

  /** Returns where it is. */
  function putAside(name: string, content: DraftContent, place = `${name}.${randomUuid()}`): string {
    aside.set(place, content);
    browserStorage.write(asideKey(place), { content, tab, at: Date.now() });
    return place;
  }
  function dropAside(place: string): void {
    aside.delete(place);
    browserStorage.remove(asideKey(place));
  }

  function hold(account: string | null, sessionId: string | null): HeldDraft {
    let name = nameOf(account, sessionId);
    let place: StorageKey<StoredDraft | null> | null = null;
    let changes: Changes = {};
    let unsubscribe = () => {};
    let isNew = sessionId === null;
    let hasBegun = false;
    let isOver = false;
    /** Where the words are while the draft has no place of its own. */
    let waitsAt: string | undefined;
    const content = createStore(EMPTY);
    const isKept = createStore(true);
    const places = new WeakMap<DraftContent, string>();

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
      if (!place) {
        if (waitsAt) dropAside(waitsAt);
        waitsAt = undefined;
        if (account !== null && !isEmpty(now)) waitsAt = putAside(name, now);
        return isKept.set(
          isEmpty(now) || Boolean(waitsAt && browserStorage.read(asideKey(waitsAt))));
      }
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
      take(keep = []) {
        const { attachments, ...words } = content.get();
        const taken = {
          ...words, attachments: attachments.filter((item) => !keep.includes(item)),
        };
        hasBegun = true;
        if (isOver) return taken;
        // First the copy: in between, it is there twice rather than not at all.
        const at = account === null ? undefined : putAside(name, taken);
        if (at) places.set(taken, at);
        set({ ...EMPTY, attachments: keep });
        // There may have been no room for both.
        if (at) putAside(name, taken, at);
        return taken;
      },
      arrived(taken) {
        const at = places.get(taken);
        if (at) dropAside(at);
      },
      putBack(back) {
        if (isOver) return;
        hasBegun = false;
        set(joined(back, content.get()));
        draft.arrived(back);
      },
      named(id) {
        if (isOver || !isNew) return;
        isNew = false;
        giveUpPlace();
        if (waitsAt) dropAside(waitsAt);
        waitsAt = undefined;
        name = nameOf(account, id);
        settle();
        const there = read();
        if (there) changes = { ...there.changes, ...changes };
        if (there || !isEmpty(content.get())) set(joined(there ?? EMPTY, content.get()));
      },
      giveUp() {
        if (isOver || !isNew) return;
        // The next new conversation goes on with this one.
        if (place) hasBegun = false;
        if (!waitsAt) return;
        aside.delete(waitsAt);
        waitsAt = undefined;
        content.set(EMPTY);
        const next = held.get(name);
        if (next && !next.hasBegun() && isEmpty(next.content.get())) next.recover();
      },
      begun: () => void (hasBegun = true),
      hasBegun: () => hasBegun,
      giveUpPlace,
      recover() {
        if (isOver || account === null) return;
        const start = physicalStorageKey(asideKey(`${name}.`));
        for (const [key] of browserStorage.listRaw("local", start)) {
          const at = `${name}.${key.slice(start.length)}`;
          const found = browserStorage.read(asideKey(at));
          if (!found || aside.has(at) ||
              (found.tab !== tab && Date.now() - found.at < ON_ITS_WAY_MS)) continue;
          set(joined(found.content, content.get()));
          dropAside(at);
        }
      },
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
    draft.recover();
    return draft;
  }

  function endAll(): void {
    const all = [...everyone];
    everyone.clear();
    held.clear();
    all.forEach((draft) => draft.end());
    // It stays in the storage, for when the account is back.
    aside.clear();
  }

  return {
    open(sessionId) {
      const account = owner();
      const before = held.get(nameOf(account, sessionId));
      if (before && !(sessionId === null && before.hasBegun())) {
        if (isEmpty(before.content.get())) before.recover();
        return before;
      }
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
