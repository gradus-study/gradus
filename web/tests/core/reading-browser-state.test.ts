// MIT-licensed project file (not derived from DeepTutor sources).
// What the reader keeps in the browser for each account: position, settings, recent books, pages.
import assert from 'node:assert/strict'
import { afterEach, beforeEach, test } from 'node:test'

import { updateRecoveryPrincipal } from '../../core/account/recovery-principal'
import { ReaderPageCache, readerPageCacheFor } from '../../core/reading/page-cache'
import {
  LocalReaderFontSizeStore,
  LocalReaderLayoutStore,
  LocalReaderModeStore,
  LocalReaderPositionStore,
  readerUserId,
} from '../../core/reading/preferences'
import { ReflowQueue } from '../../core/reading/reflow-queue'
import {
  forgetRead,
  onRecentBooksChange,
  recentBooks,
  rememberRead,
} from '../../core/reading/recent'
import type { ReaderDataSource, ReaderPage } from '../../core/reading/types'

function memoryStorage() {
  const values = new Map<string, string>()
  return {
    get length() {
      return values.size
    },
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => {
      values.set(key, value)
    },
    removeItem: (key: string) => {
      values.delete(key)
    },
    key: (index: number) => [...values.keys()][index] ?? null,
  }
}

const page = (id: string, html = `<p>${id}</p>`): ReaderPage => ({
  id,
  bookId: 'book',
  title: '',
  chapterId: '',
  chapterTitle: '',
  index: Number(id) - 1,
  quality: 'ok',
  blocks: [{ id: `block-${id}`, html }],
  imageUrl: `/page/${id}.png`,
})

let oldWindow: typeof globalThis.window | undefined
beforeEach(() => {
  oldWindow = globalThis.window
  globalThis.window = Object.assign(new EventTarget(), {
    localStorage: memoryStorage(),
    sessionStorage: memoryStorage(),
    location: new URL('http://localhost/'),
  }) as unknown as typeof globalThis.window
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: 'reader-a' })
})
afterEach(() => {
  if (oldWindow) globalThis.window = oldWindow
  else Reflect.deleteProperty(globalThis, 'window')
})

test('reader settings are scoped by account and book, and invalid saved values use defaults', () => {
  const mode = new LocalReaderModeStore()
  const layout = new LocalReaderLayoutStore()
  const position = new LocalReaderPositionStore()
  const font = new LocalReaderFontSizeStore()

  assert.equal(readerUserId(), 'reader-a')
  assert.deepEqual(
    [
      mode.load('reader-a', 'b'),
      layout.load('reader-a', 'b'),
      position.load('reader-a', 'b'),
      font.load('reader-a'),
    ],
    ['reflow', 'scroll', null, 100]
  )
  mode.save('reader-a', 'b', 'original')
  layout.save('reader-a', 'b', 'paged')
  position.save('reader-a', 'b', '  12  ')
  position.save('reader-a', 'b', '  ')
  font.save('reader-a', 150)
  assert.deepEqual(
    [
      mode.load('reader-a', 'b'),
      layout.load('reader-a', 'b'),
      position.load('reader-a', 'b'),
      font.load('reader-a'),
    ],
    ['original', 'paged', '12', 150]
  )
  assert.deepEqual(
    [
      mode.load('reader-b', 'b'),
      layout.load('reader-a', 'other'),
      position.load('reader-b', 'b'),
      font.load('reader-b'),
    ],
    ['reflow', 'scroll', null, 100]
  )

  const local = window.localStorage
  local.setItem('gradus.reader.fontSize.reader-a', '999')
  assert.equal(font.load('reader-a'), 100)
})

test('recent books are account-local, newest-first, deduplicated, and capped', () => {
  let events = 0
  const stop = onRecentBooksChange(() => {
    events += 1
  })
  rememberRead('one', '先读')
  rememberRead('two', '后读')
  rememberRead('one', '更新标题')
  assert.deepEqual(recentBooks(), [
    { id: 'one', title: '更新标题' },
    { id: 'two', title: '后读' },
  ])
  for (let index = 0; index < 22; index += 1) rememberRead(`b${index}`, `书 ${index}`)
  assert.equal(recentBooks().length, 20)
  forgetRead('missing')
  assert.equal(recentBooks().length, 20)
  forgetRead('b21')
  assert.equal(recentBooks()[0].id, 'b20')
  assert.equal(events, 26)
  stop()

  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: 'reader-b' })
  assert.deepEqual(recentBooks(), [])
  rememberRead('one', '另一账号')
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: 'reader-a' })
  assert.equal(recentBooks()[0].title, '书 20')
})

test('page cache shares loads per source and book, retains snapshots, and forgets changed pages', async () => {
  let calls = 0
  let answer = page('1', '<p>version one</p>')
  const source: ReaderDataSource = {
    getBook: async id => ({ id, title: id }),
    getToc: async bookId => ({ bookId, pages: [] }),
    getPage: async () => {
      calls += 1
      return answer
    },
  }
  const cache = readerPageCacheFor(source, 'book')
  assert.equal(cache, readerPageCacheFor(source, 'book'))
  assert.notEqual(cache, readerPageCacheFor(source, 'another-book'))
  const [first, joined] = await Promise.all([cache.load('1'), cache.load('1')])
  assert.equal(first, joined)
  assert.equal(calls, 1)
  assert.equal(cache.snapshot().get('1')?.blocks[0].html, '<p>version one</p>')

  answer = page('1', '<p>version two</p>')
  cache.forget('1')
  assert.equal((await cache.load('1')).blocks[0].html, '<p>version two</p>')
  assert.equal(calls, 2)
  assert.equal(new ReaderPageCache(source, 'book').get('1'), undefined)
})

test('a late original page cannot replace its settled reflow page', async () => {
  let resolveOriginal: ((value: ReaderPage) => void) | undefined
  const source: ReaderDataSource = {
    getBook: async id => ({ id, title: id }),
    getToc: async bookId => ({ bookId, pages: [] }),
    getPage: () => new Promise(resolve => {
      resolveOriginal = resolve
    }),
    getReflowPages: async (_bookId, pageIds) =>
      new Map(pageIds.map(id => [id, { ...page(id), reflowPending: false }])),
  }
  const cache = new ReaderPageCache(source, 'book')
  const original = cache.load('1')
  await Promise.resolve()

  const settled = await cache.loadReflow('1', new AbortController().signal)
  resolveOriginal?.({ ...page('1'), imageUrl: '/late-original.png' })
  assert.equal((await original).reflowPending, false)
  assert.equal(cache.get('1'), settled)
  assert.equal(cache.get('1')?.imageUrl, '/page/1.png')
})

test('a failed page load can be retried when the student opens that page again', async () => {
  let calls = 0
  const source: ReaderDataSource = {
    getBook: async id => ({ id, title: id }),
    getToc: async bookId => ({ bookId, pages: [] }),
    getPage: async () => {
      calls += 1
      if (calls === 1) throw new Error('offline')
      return page('1', '<p>loaded after retry</p>')
    },
  }
  const cache = new ReaderPageCache(source, 'book')

  await assert.rejects(cache.load('1'), { message: 'offline' })
  assert.equal((await cache.load('1')).blocks[0].html, '<p>loaded after retry</p>')
  assert.equal(calls, 2)
})

test('reflow queue cancels a batch after its last waiting page leaves', async () => {
  let batchSignal: AbortSignal | undefined
  let answer: ((pages: ReadonlyMap<string, ReaderPage>) => void) | undefined
  let stored = 0
  const queue = new ReflowQueue({
    fetchPages: (_ids, signal) => {
      batchSignal = signal
      return new Promise(resolve => {
        answer = resolve
      })
    },
    isSettled: () => false,
    store: () => {
      stored += 1
    },
  })
  const controller = new AbortController()
  const waiting = queue.request('1', controller.signal)
  await new Promise(resolve => setTimeout(resolve, 60))
  assert.ok(batchSignal, 'the request started after the short gather window')
  controller.abort()
  await assert.rejects(waiting, { name: 'AbortError' })
  await new Promise(resolve => setTimeout(resolve, 60))
  assert.equal(batchSignal.aborted, true)
  answer?.(new Map([['1', page('1')]]))
  await new Promise(resolve => setTimeout(resolve, 0))
  assert.equal(stored, 0)
})
