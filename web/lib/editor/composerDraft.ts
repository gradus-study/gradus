// MIT-licensed project file (not derived from DeepTutor sources).

import { recoveryPrincipal } from "@/core/account/recovery-principal";

import { clampEditorSelection, type EditorSelection } from "./editorSelection";

/**
 * Composer drafts, kept in `localStorage` per account and conversation. While
 * the account is unknown nothing is read or written.
 *
 * This is editor state, not a message: the document is stored verbatim, and a
 * restore writes it back into the editor exactly as it was. The key carries a
 * version so a future shape change can ignore old entries instead of guessing
 * at them.
 *
 * Every storage call is guarded. Private-mode browsers and storage policies
 * can make `localStorage` throw on read *and* on write; a composer that cannot
 * persist a draft must still compose and send.
 */

export const COMPOSER_DRAFT_STORAGE_VERSION = 2;
const STORAGE_PREFIX = `gradus:composer-draft:v${COMPOSER_DRAFT_STORAGE_VERSION}`;
/** Version 1 did not say whose text it was, so it can be given to nobody. */
const UNOWNED_PREFIX = "gradus:composer-draft:v1:";

/** The longest body the composer accepts; drafts above it are not persisted. */
export const COMPOSER_DRAFT_MAX_LENGTH = 32000;

export interface ComposerDraft {
  text: string;
  selection: EditorSelection | null;
  updatedAt: number;
}

export function composerDraftStorageKey(
  sessionId: string | null | undefined,
  account = recoveryPrincipal(),
): string | null {
  return account && `${STORAGE_PREFIX}:${account}:${sessionId?.trim() || "new"}`;
}

function defaultStorage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

function readSelection(value: unknown): EditorSelection | null {
  if (!value || typeof value !== "object") return null;
  const record = value as Record<string, unknown>;
  if (typeof record.anchor !== "number" || typeof record.head !== "number") {
    return null;
  }
  return { anchor: record.anchor, head: record.head };
}

export class ComposerDraftStore {
  constructor(private readonly storage: () => Storage | null = defaultStorage) {}

  /** Delete what older pages stored without an account. */
  dropUnowned(): void {
    try {
      const storage = this.storage();
      if (!storage) return;
      Array.from({ length: storage.length }, (_, index) => storage.key(index))
        .filter((key) => key?.startsWith(UNOWNED_PREFIX))
        .forEach((key) => storage.removeItem(key!));
    } catch {
      // Same contract as `write`.
    }
  }

  /** A stored draft, already clamped to `text`; null when there is none. */
  read(sessionId: string | null | undefined, account = recoveryPrincipal()): ComposerDraft | null {
    try {
      const key = composerDraftStorageKey(sessionId, account);
      const raw = key && this.storage()?.getItem(key);
      if (!raw) return null;
      const parsed: unknown = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object") return null;
      const record = parsed as Record<string, unknown>;
      if (typeof record.text !== "string") return null;
      const text = record.text.slice(0, COMPOSER_DRAFT_MAX_LENGTH);
      return {
        text,
        selection: clampEditorSelection(readSelection(record.selection), text.length),
        updatedAt:
          typeof record.updatedAt === "number" && Number.isFinite(record.updatedAt)
            ? record.updatedAt
            : 0,
      };
    } catch {
      return null;
    }
  }

  write(
    sessionId: string | null | undefined,
    draft: { text: string; selection: EditorSelection | null },
    account = recoveryPrincipal(),
  ): void {
    try {
      const storage = this.storage();
      const key = composerDraftStorageKey(sessionId, account);
      if (!storage || !key) return;
      const text = draft.text.slice(0, COMPOSER_DRAFT_MAX_LENGTH);
      if (!text) {
        storage.removeItem(key);
        return;
      }
      const record: ComposerDraft = {
        text,
        selection: draft.selection
          ? clampEditorSelection(draft.selection, text.length)
          : null,
        updatedAt: Date.now(),
      };
      storage.setItem(key, JSON.stringify(record));
    } catch {
      // Storage is a convenience. Typing and sending keep working without it.
    }
  }

  clear(sessionId: string | null | undefined, account = recoveryPrincipal()): void {
    try {
      const key = composerDraftStorageKey(sessionId, account);
      if (key) this.storage()?.removeItem(key);
    } catch {
      // Same contract as `write`.
    }
  }
}

/**
 * The text of a stored draft together with what the composer holds. The input keeps its own copy of
 * the text per conversation, so both may be the same words: equal, one of them a little further, or
 * the last part of a draft that was moved here and joined to another by an empty line. Anything else
 * was written anew, also when the same words occur somewhere in the draft.
 */
export function mergeDraftText(stored: string | undefined, current: string): string {
  if (!stored || current.startsWith(stored)) return current;
  if (stored.startsWith(current) || stored.endsWith(`\n\n${current}`)) return stored;
  return `${stored}\n${current}`;
}
