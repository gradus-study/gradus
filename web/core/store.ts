// MIT-licensed project file (not derived from DeepTutor sources).
/** A value that an interface can show and follow, whatever framework draws it. */
export interface Readable<T> {
  /** The current value; the same reference until it changes. */
  get(): T;
  /** Call `listener` after each change. The answer stops it; calling that again does nothing. */
  subscribe(listener: () => void): () => void;
}

/** A `Readable` with the setter that its owner keeps to itself. */
export interface Store<T> extends Readable<T> {
  /** Replace the value. Setting the value it already has tells nobody. */
  set(value: T): void;
}

/** The functions do not use `this`, so they can be handed over one by one. */
export function createStore<T>(initial: T): Store<T> {
  let current = initial;
  const listeners = new Set<() => void>();
  return {
    get: () => current,
    set(value) {
      if (Object.is(value, current)) return;
      current = value;
      for (const notify of [...listeners]) if (listeners.has(notify)) notify();
    },
    subscribe(listener) {
      // Its own entry, so that a listener passed in twice is also stopped one at a time.
      const notify = () => listener();
      listeners.add(notify);
      return () => {
        listeners.delete(notify);
      };
    },
  };
}
