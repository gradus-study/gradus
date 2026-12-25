import assert from "node:assert/strict";
import test from "node:test";

import { createStore } from "../../core/store";

test("a subscriber hears each change until it unsubscribes", () => {
  const { get, set, subscribe } = createStore(1);
  const seen: number[] = [];
  const stop = subscribe(() => seen.push(get()));
  assert.deepEqual(seen, []);

  set(2);
  set(3);
  stop();
  stop();
  set(4);

  assert.deepEqual(seen, [2, 3]);
  assert.equal(get(), 4);
});

test("setting the current value tells nobody", () => {
  const value = { page: 1 };
  const store = createStore(value);
  let calls = 0;
  store.subscribe(() => (calls += 1));
  store.set(value);
  assert.equal(calls, 0);
  store.set({ page: 1 });
  assert.equal(calls, 1);
});

test("one function subscribed twice is stopped one subscription at a time", () => {
  const store = createStore(0);
  let calls = 0;
  const listener = () => (calls += 1);
  const stopFirst = store.subscribe(listener);
  store.subscribe(listener);
  store.set(1);
  assert.equal(calls, 2);
  stopFirst();
  store.set(2);
  assert.equal(calls, 3);
});

test("a listener stopped by an earlier one is not called for that change", () => {
  const store = createStore(0);
  let late = 0;
  let stopLate = () => {};
  store.subscribe(() => stopLate());
  stopLate = store.subscribe(() => (late += 1));
  store.set(1);
  assert.equal(late, 0);
});
