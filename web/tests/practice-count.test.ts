// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The remembered practice count: default five, 1–20, and a
 * separate preference for chapter practice and free practice.
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  PRACTICE_COUNT_DEFAULT,
  clampPracticeCount,
  readPracticeCount,
  savePracticeCount,
} from "@/lib/practice-count";
import { StorageStore, type StorageLike } from "@/shared/storage";

class MemoryStorage implements StorageLike {
  private values = new Map<string, string>();
  get length() {
    return this.values.size;
  }
  getItem(key: string) {
    return this.values.get(key) ?? null;
  }
  setItem(key: string, value: string) {
    this.values.set(key, String(value));
  }
  removeItem(key: string) {
    this.values.delete(key);
  }
  key(index: number) {
    return [...this.values.keys()][index] ?? null;
  }
}

function memoryStorage() {
  return new StorageStore({ local: new MemoryStorage() });
}

test("practice count defaults to five", () => {
  assert.equal(PRACTICE_COUNT_DEFAULT, 5);
  assert.equal(readPracticeCount("chapter", memoryStorage()), 5);
  assert.equal(readPracticeCount("free", memoryStorage()), 5);
});

test("practice count is remembered per surface", () => {
  const storage = memoryStorage();
  assert.equal(savePracticeCount("chapter", 12, storage), 12);
  assert.equal(readPracticeCount("chapter", storage), 12);
  // Chapter practice does not move the free-practice default.
  assert.equal(readPracticeCount("free", storage), 5);
  assert.equal(savePracticeCount("free", 8, storage), 8);
  assert.equal(readPracticeCount("chapter", storage), 12);
  assert.equal(readPracticeCount("free", storage), 8);
});

test("practice count stays within 1–20 and ignores junk", () => {
  assert.equal(clampPracticeCount(0), 1);
  assert.equal(clampPracticeCount(21), 20);
  assert.equal(clampPracticeCount(7.6), 8);
  assert.equal(clampPracticeCount("10"), 10);
  assert.equal(clampPracticeCount("many"), 5);
  assert.equal(clampPracticeCount(undefined), 5);
  const storage = memoryStorage();
  assert.equal(savePracticeCount("free", 999, storage), 20);
  assert.equal(readPracticeCount("free", storage), 20);
});

test("a blocked storage falls back to the default instead of throwing", () => {
  const blocked: StorageLike = {
    length: 0,
    getItem: () => {
      throw new Error("blocked");
    },
    setItem: () => {
      throw new Error("blocked");
    },
    removeItem: () => {
      throw new Error("blocked");
    },
    key: () => {
      throw new Error("blocked");
    },
  };
  const store = new StorageStore({ local: blocked });
  assert.equal(readPracticeCount("chapter", store), 5);
  assert.equal(savePracticeCount("chapter", 9, store), 9);
});
