// MIT-licensed project file (not derived from DeepTutor sources).
// What survives in browser storage when it is old, damaged, full or switched off.
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  defineStorageKey,
  dynamicStorageKey,
  physicalStorageKey,
  STORAGE_NAMESPACE,
} from '../../core/storage/keys'
import { encodeStorageValue, parseStorageValue } from '../../core/storage/schema'
import {
  createBrowserStorageStore,
  StorageStore,
  type StorageEventLike,
  type StorageEventTargetLike,
  type StorageLike,
} from '../../core/storage/store'

class MemoryStorage implements StorageLike {
  readonly values = new Map<string, string>()
  get length() {
    return this.values.size
  }
  getItem(key: string) {
    return this.values.get(key) ?? null
  }
  setItem(key: string, value: string) {
    this.values.set(key, value)
  }
  removeItem(key: string) {
    this.values.delete(key)
  }
  key(index: number) {
    return [...this.values.keys()][index] ?? null
  }
}

class Events implements StorageEventTargetLike {
  readonly listeners = new Set<(event: StorageEventLike) => void>()
  addEventListener(_type: 'storage', listener: (event: StorageEventLike) => void) {
    this.listeners.add(listener)
  }
  removeEventListener(_type: 'storage', listener: (event: StorageEventLike) => void) {
    this.listeners.delete(listener)
  }
  send(event: StorageEventLike) {
    for (const listener of this.listeners) listener(event)
  }
}

const key = defineStorageKey({
  name: 'reading.position',
  scope: 'local' as const,
  version: 2,
  fallback: 1,
  validate: (value: unknown): value is number =>
    typeof value === 'number' && Number.isSafeInteger(value) && value > 0,
  migrate: (value: unknown, version: number) =>
    version === 1 && typeof value === 'string' && /^\d+$/.test(value) ? Number(value) : null,
})

test('storage keys are immutable and retain namespace, scope, and dynamic identity', () => {
  assert.equal(STORAGE_NAMESPACE, 'deeptutor:v2:')
  assert.equal(physicalStorageKey(key), 'deeptutor:v2:local:reading.position')
  assert.equal(dynamicStorageKey(key, 'reader-a.book-1').name, 'reader-a.book-1')
  assert.ok(Object.isFrozen(key))
})

test('stored envelopes migrate old values and distinguish malformed, invalid, and unknown versions', () => {
  assert.deepEqual(parseStorageValue(key, '{"version":1,"value":"7","writtenAt":10}'), {
    ok: true,
    value: 7,
    migrated: true,
  })
  assert.deepEqual(parseStorageValue(key, encodeStorageValue(key, 9, 12)), {
    ok: true,
    value: 9,
    migrated: false,
  })
  assert.deepEqual(parseStorageValue(key, '{'), { ok: false, reason: 'corrupt' })
  assert.deepEqual(parseStorageValue(key, '{"version":2,"value":0}'), {
    ok: false,
    reason: 'invalid',
  })
  assert.deepEqual(parseStorageValue(key, '{"version":8,"value":9}'), {
    ok: false,
    reason: 'version',
  })
})

test('store reads migrate in place and safely handles disabled, malformed, and full storage', () => {
  const local = new MemoryStorage()
  const store = new StorageStore({ local })
  local.setItem(physicalStorageKey(key), '{"version":1,"value":"17","writtenAt":0}')
  assert.equal(store.read(key), 17)
  assert.equal(JSON.parse(local.getItem(physicalStorageKey(key))!).version, 2)
  assert.equal(store.write(key, 0), false)
  assert.equal(store.write(key, 18), true)
  assert.equal(store.remove(key), true)
  assert.equal(store.read(key), 1)
  local.setItem(physicalStorageKey(key), 'damaged')
  assert.equal(store.read(key), 1)

  const blocked = {
    get length() {
      throw new Error('storage disabled')
    },
    getItem() {
      throw new Error('storage disabled')
    },
    setItem() {
      throw Object.assign(new Error('full'), { name: 'QuotaExceededError' })
    },
    removeItem() {
      throw new Error('storage disabled')
    },
    key() {
      throw new Error('storage disabled')
    },
  } as unknown as StorageLike
  const unavailable = new StorageStore({ local: blocked })
  assert.equal(unavailable.read(key), 1)
  assert.equal(unavailable.write(key, 3), false)
  assert.equal(unavailable.remove(key), false)
  assert.deepEqual(unavailable.listRaw('local', ''), [])
  assert.equal(unavailable.writeRaw('local', 'raw', 'x'), false)
  assert.equal(unavailable.removeRaw('local', 'raw'), false)
  assert.equal(unavailable.clearNamespace('local'), 0)
})

test('raw namespace cleanup and storage subscriptions affect only the requested key and area', () => {
  const local = new MemoryStorage()
  const otherArea = new MemoryStorage()
  const events = new Events()
  const store = new StorageStore({ local }, events)
  const other = defineStorageKey({ ...key, name: 'reading.other' })
  store.write(key, 4)
  store.write(other, 5)
  local.setItem('unrelated', 'preserve')
  const values: number[] = []
  const stop = store.subscribe(key, value => values.push(value))
  events.send({
    key: physicalStorageKey(key),
    newValue: encodeStorageValue(key, 6),
    storageArea: otherArea,
  })
  events.send({
    key: physicalStorageKey(key),
    newValue: encodeStorageValue(key, 7),
    storageArea: local,
  })
  events.send({ key: physicalStorageKey(key), newValue: 'bad json', storageArea: local })
  events.send({ key: physicalStorageKey(key), newValue: null, storageArea: local })
  stop()
  assert.deepEqual(values, [7, 1])
  assert.equal(events.listeners.size, 0)
  assert.equal(store.clearNamespace('local', 'reading.position'), 1)
  assert.equal(store.read(other), 5)
  assert.equal(local.getItem('unrelated'), 'preserve')
  assert.deepEqual(store.listRaw('local', 'deeptutor:v2:local:'), [
    ['deeptutor:v2:local:reading.other', local.getItem('deeptutor:v2:local:reading.other')!],
  ])
})

test('browser store tolerates unavailable storage properties and server rendering', () => {
  const originalWindow = globalThis.window
  try {
    Reflect.deleteProperty(globalThis, 'window')
    assert.equal(createBrowserStorageStore().read(key), 1)
    const blockedWindow = new EventTarget()
    Object.defineProperties(blockedWindow, {
      localStorage: {
        get() {
          throw new Error('blocked')
        },
      },
      sessionStorage: {
        get() {
          throw new Error('blocked')
        },
      },
    })
    globalThis.window = blockedWindow as unknown as typeof globalThis.window
    assert.equal(createBrowserStorageStore().read(key), 1)
    assert.equal(createBrowserStorageStore().write(key, 3), false)
  } finally {
    if (originalWindow) globalThis.window = originalWindow
    else Reflect.deleteProperty(globalThis, 'window')
  }
})
