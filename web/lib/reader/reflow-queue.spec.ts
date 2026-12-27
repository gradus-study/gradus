// MIT-licensed project file (not derived from DeepTutor sources).

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { REFLOW_BATCH_PAGES, ReflowQueue, type ReaderPage } from '@/lib/reader'

const page = (id: string): ReaderPage => ({
  id,
  bookId: 'synthetic',
  title: '',
  chapterId: '',
  chapterTitle: '',
  index: Number(id) - 1,
  quality: 'ok',
  blocks: [{ id: `p${id}`, html: '<p>text</p>' }],
  imageUrl: null,
})

function setup() {
  const settled = new Map<string, ReaderPage>()
  const requests: Array<{
    ids: readonly string[]
    signal: AbortSignal
    answer: (ids?: readonly string[]) => void
    fail: (error: unknown) => void
  }> = []
  const queue = new ReflowQueue({
    fetchPages: (ids, signal) =>
      new Promise((resolve, reject) => {
        requests.push({
          ids,
          signal,
          answer: (answered = ids) => resolve(new Map(answered.map(id => [id, page(id)]))),
          fail: reject,
        })
      }),
    isSettled: id => settled.has(id),
    store: item => settled.set(item.id, item),
  })
  const want = (id: number, signal = new AbortController().signal) => {
    const wish = queue.request(String(id), signal)
    wish.catch(() => {})
    return wish
  }
  return { settled, requests, want }
}

const run = (first: number, last: number) =>
  Array.from({ length: last - first + 1 }, (_, offset) => String(first + offset))
const tick = () => vi.advanceTimersByTimeAsync(50)

describe('ReflowQueue', () => {
  beforeEach(() => void vi.useFakeTimers())
  afterEach(() => void vi.useRealTimers())

  it('asks for neighbouring pages at once and reads on past them', async () => {
    const { requests, settled, want } = setup()
    const wishes = [want(10), want(11), want(12)]
    await tick()
    expect(requests.map(request => request.ids)).toEqual([run(10, 17)])

    requests[0].answer()
    expect((await Promise.all(wishes)).map(item => item.id)).toEqual(['10', '11', '12'])
    expect(settled.size).toBe(REFLOW_BATCH_PAGES)

    // The next unread page starts the next run; nothing is asked for twice.
    want(18)
    await tick()
    expect(requests[1].ids).toEqual(run(18, 25))
  })

  it('reads on backwards when the learner scrolls up', async () => {
    const { requests, want } = setup()
    want(100)
    await tick()
    requests[0].answer()
    want(99)
    await tick()
    expect(requests[1].ids).toEqual(run(92, 99))
  })

  it('never asks for pages that were scrolled past while the line was busy', async () => {
    const { requests, want } = setup()
    want(1)
    await tick()
    want(50)
    await tick()
    const passed = new AbortController()
    want(100, passed.signal)
    want(101, passed.signal)
    await tick()
    expect(requests).toHaveLength(2)

    passed.abort()
    want(200)
    requests[0].answer()
    await tick()
    expect(requests.map(request => request.ids[0])).toEqual(['1', '50', '200'])
  })

  it('cancels a request once nobody waits for any of its pages', async () => {
    const { requests, want } = setup()
    const first = new AbortController()
    const second = new AbortController()
    want(5, first.signal)
    const dropped = want(6, second.signal)
    await tick()
    first.abort()
    await tick()
    expect(requests[0].signal.aborted).toBe(false)
    second.abort()
    await expect(dropped).rejects.toMatchObject({ name: 'AbortError' })
    await tick()
    expect(requests[0].signal.aborted).toBe(true)
  })

  it('does not fetch a page if its only reader leaves during the gather window', async () => {
    const { requests, want } = setup()
    const reader = new AbortController()
    const waiting = want(12, reader.signal)
    reader.abort()

    await expect(waiting).rejects.toMatchObject({ name: 'AbortError' })
    await tick()
    expect(requests).toEqual([])
  })

  it('keeps the request when a page turn moves on to a page it brings', async () => {
    const { requests, want } = setup()
    const turned = new AbortController()
    want(5, turned.signal)
    await tick()
    turned.abort()
    const next = want(6)
    await tick()
    expect(requests).toHaveLength(1)
    expect(requests[0].signal.aborted).toBe(false)
    requests[0].answer()
    expect((await next).id).toBe('6')
  })

  it('fails only the pages an answer leaves out', async () => {
    const { requests, settled, want } = setup()
    const readable = want(1)
    const unreadable = want(2)
    await tick()
    requests[0].answer(['1', '3'])
    expect((await readable).id).toBe('1')
    await expect(unreadable).rejects.toThrow('Page 2')
    expect([...settled.keys()]).toEqual(['1', '3'])
  })

  it('reports a failed request to every page and goes on', async () => {
    const { requests, settled, want } = setup()
    const wishes = [want(1), want(2)]
    await tick()
    requests[0].fail(new Error('offline'))
    for (const wish of wishes) await expect(wish).rejects.toThrow('offline')
    expect(settled.size).toBe(0)
    want(1)
    await tick()
    expect(requests).toHaveLength(2)
  })
})
