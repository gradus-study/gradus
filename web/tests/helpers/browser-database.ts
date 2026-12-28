// MIT-licensed project file (not derived from DeepTutor sources).
import { setImmediate as nextTurn } from "node:timers/promises";

const pending = new Set<Promise<void>>();
let activity = 0;

function beginOperation() {
  activity++;
  let finish!: () => void;
  const operation = new Promise<void>((resolve) => (finish = resolve));
  pending.add(operation);
  return () => {
    pending.delete(operation);
    finish();
  };
}

/** Drain requests and transactions, including those queued by their callers. */
export async function waitForBrowserDatabase(): Promise<void> {
  for (;;) {
    const before = activity;
    await Promise.all([...pending]);
    // A whole microtask checkpoint lets auth, serialized draft operations and
    // unmount saves reach the fake even when no request has opened yet.
    await nextTurn();
    if (pending.size === 0 && before === activity) return;
  }
}

/**
 * What the browser does with one transaction: go ahead (nothing), refuse it
 * (an error, as a full disk or a blocked database does), or wait first
 * (a promise, settling to either).
 */
export type TransactionOutcome = Error | Promise<Error | void> | void;

export interface BrowserDatabaseOptions {
  /** Asked once per transaction, in the order the page opens them. */
  transaction?: (mode: IDBTransactionMode) => TransactionOutcome;
  /** Every committed put (the value) or delete (null), oldest first. */
  writes?: Array<{ key: string; value: unknown }>;
}

/**
 * As much of IndexedDB, which jsdom does not have, as the stored drafts use.
 * A transaction sees its own writes and commits them only when it completes;
 * a refused one leaves the records as they were.
 */
export function installBrowserDatabase(
  options: BrowserDatabaseOptions = {},
): Map<string, unknown> {
  const records = new Map<string, unknown>();
  const answer = (value: () => unknown, answered: () => void) => {
    const finish = beginOperation();
    const request: { result?: unknown; onsuccess?: () => void } = {};
    queueMicrotask(() => {
      try {
        request.result = structuredClone(value());
        request.onsuccess?.();
      } finally {
        finish();
        answered();
      }
    });
    return request;
  };
  const database = {
    close() {},
    createObjectStore() {},
    transaction(_name: string, mode: IDBTransactionMode = "readonly") {
      const complete = beginOperation();
      let requests = 0;
      const ask = (value: () => unknown) => {
        requests++;
        return answer(value, () => {
          requests--;
        });
      };
      const staged = new Map(records);
      const changed: Array<{ key: string; value: unknown }> = [];
      const store = {
        get: (key: string) => ask(() => staged.get(key)),
        getAllKeys: () => ask(() => [...staged.keys()]),
        put: (value: unknown, key: string) => {
          staged.set(key, structuredClone(value));
          changed.push({ key, value: structuredClone(value) });
        },
        delete: (key: string) => {
          staged.delete(key);
          changed.push({ key, value: null });
        },
      };
      const transaction: {
        error: Error | null;
        oncomplete?: () => void;
        onerror?: () => void;
        objectStore: () => typeof store;
      } = { error: null, objectStore: () => store };
      const finish = (outcome: Error | void) => {
        try {
          if (outcome instanceof Error) {
            transaction.error = outcome;
            transaction.onerror?.();
            return;
          }
          for (const { key, value } of changed) {
            if (value === null) records.delete(key);
            else records.set(key, value);
          }
          options.writes?.push(...changed);
          transaction.oncomplete?.();
        } finally {
          complete();
        }
      };
      const outcome = options.transaction?.(mode);
      // The work runs before the transaction can complete, as in a browser.
      const finishWhenAnswered = () => {
        if (requests > 0) {
          queueMicrotask(finishWhenAnswered);
          return;
        }
        if (outcome instanceof Promise) void outcome.then(finish, finish);
        else finish(outcome);
      };
      queueMicrotask(finishWhenAnswered);
      return transaction;
    },
  };
  Object.defineProperty(globalThis, "indexedDB", {
    configurable: true,
    value: {
      open() {
        const finish = beginOperation();
        const request: { result?: unknown; onsuccess?: () => void } = {};
        queueMicrotask(() => {
          try {
            request.result = database;
            request.onsuccess?.();
          } finally {
            finish();
          }
        });
        return request;
      },
    },
  });
  return records;
}
