// MIT-licensed project file (not derived from DeepTutor sources).

/** As much of IndexedDB, which jsdom does not have, as the stored drafts use. */
export function installBrowserDatabase(): Map<string, unknown> {
  const records = new Map<string, unknown>();
  const answer = (value: () => unknown) => {
    const request: { result?: unknown; onsuccess?: () => void } = {};
    queueMicrotask(() => {
      request.result = structuredClone(value());
      request.onsuccess?.();
    });
    return request;
  };
  const store = {
    get: (key: string) => answer(() => records.get(key)),
    getAllKeys: () => answer(() => [...records.keys()]),
    put: (value: unknown, key: string) => void records.set(key, structuredClone(value)),
    delete: (key: string) => void records.delete(key),
  };
  const database = {
    close() {},
    createObjectStore() {},
    transaction() {
      const transaction: { oncomplete?: () => void; objectStore: () => typeof store } = {
        objectStore: () => store,
      };
      setTimeout(() => transaction.oncomplete?.(), 1);
      return transaction;
    },
  };
  Object.defineProperty(globalThis, "indexedDB", {
    configurable: true,
    value: {
      open() {
        const request: { result?: unknown; onsuccess?: () => void } = {};
        queueMicrotask(() => {
          request.result = database;
          request.onsuccess?.();
        });
        return request;
      },
    },
  });
  return records;
}
