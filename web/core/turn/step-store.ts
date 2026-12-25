// MIT-licensed project file (not derived from DeepTutor sources).
import { createStore, type Store } from "../store";

/**
 * A store that changes in steps. One thing from outside is one step: what the student does, a
 * message from the server, a timer, an answer to a request.
 *
 * Inside a step every change can be read at once, but nobody is told until all of it is done, so
 * no half-done state is shown. Then the follow-up runs, which starts what the new state allows.
 */
export interface StepStore<T> extends Store<T> {
  /** Run `work` as one step, or as part of the step it is called in. What an async `work` does
   *  after its first `await` is no longer in the step. */
  step<R>(work: () => R): R;
}

/** `followUp` runs after each step, and again as long as it changes something. */
export function createStepStore<T>(initial: T, followUp: () => void): StepStore<T> {
  const shown = createStore(initial);
  let current = initial;
  let open = 0;
  let finishing = false;

  const finish = () => {
    // A listener or the follow-up made the change: the loop below picks it up.
    if (finishing) return;
    finishing = true;
    try {
      let before: T;
      do {
        while (!Object.is(shown.get(), current)) shown.set(current);
        before = current;
        open += 1;
        try {
          followUp();
        } finally {
          open -= 1;
        }
      } while (!Object.is(before, current));
    } finally {
      finishing = false;
    }
  };
  const step = <R>(work: () => R): R => {
    open += 1;
    try {
      return work();
    } finally {
      open -= 1;
      if (open === 0) finish();
    }
  };

  return {
    get: () => current,
    set: (value) => step(() => void (current = value)),
    subscribe: shown.subscribe,
    step,
  };
}
