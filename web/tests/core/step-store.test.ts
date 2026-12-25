import assert from "node:assert/strict";
import test from "node:test";

import { createStepStore } from "../../core/turn/step-store";

const nothing = () => {};

test("changes of one step are read at once and told together", () => {
  const store = createStepStore(0, nothing);
  const told: number[] = [];
  store.subscribe(() => told.push(store.get()));

  store.step(() => {
    store.set(1);
    assert.equal(store.get(), 1);
    store.step(() => store.set(2));
    assert.deepEqual(told, []);
  });
  store.set(3);

  assert.deepEqual(told, [2, 3]);
});

test("the end of a step is told before its follow-up starts", () => {
  const log: string[] = [];
  const store = createStepStore("answering", () => {
    if (store.get() === "ended") store.set("next");
  });
  store.subscribe(() => log.push(store.get()));

  store.set("ended");

  assert.deepEqual(log, ["ended", "next"]);
});

test("the follow-up also runs after a step that changed nothing", () => {
  let runs = 0;
  const store = createStepStore(0, () => void (runs += 1));
  store.step(nothing);
  assert.equal(runs, 1);
});

test("a change made by a listener is told before the follow-up", () => {
  const seen: number[] = [];
  const store = createStepStore(0, () => void seen.push(store.get()));
  store.subscribe(() => {
    if (store.get() === 1) store.set(2);
  });
  store.set(1);
  assert.deepEqual(seen, [2]);
});

test("a step that fails still tells what it changed", () => {
  const store = createStepStore(0, nothing);
  const told: number[] = [];
  store.subscribe(() => told.push(store.get()));
  assert.throws(() =>
    store.step(() => {
      store.set(1);
      throw new Error("stopped");
    }),
  );
  store.set(2);
  assert.deepEqual(told, [1, 2]);
});
