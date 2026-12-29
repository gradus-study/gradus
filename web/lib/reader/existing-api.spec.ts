// MIT-licensed project file (not derived from DeepTutor sources).
import { describe, expect, it, vi } from 'vitest'

import {
  encodeReaderBookId,
  ExistingApiReaderDataSource,
  ReaderReflowBusyError,
  type CatalogBookRecord,
} from '@/lib/reader'

const RECORD: CatalogBookRecord = {
  kbName: '合成资料库',
  documentKey: 'unit/book.pdf',
  documentId: 'doc-book-1',
  title: '合成课本',
  authors: [],
  language: 'zh',
  pageCount: 3,
}

function source(
  loader: (first: number, count: number, signal?: AbortSignal) => Promise<unknown>
): ExistingApiReaderDataSource {
  return new ExistingApiReaderDataSource(
    async () => RECORD,
    undefined,
    async (_ref, first, count, signal) => loader(first, count, signal)
  )
}

const BOOK = encodeReaderBookId(RECORD.kbName, RECORD.documentKey)

describe('ExistingApiReaderDataSource reflow pages', () => {
  it('answers with the page image without asking for the reflow', async () => {
    const load = vi.fn(async () => ({}))
    const page = await source(load).getPage(BOOK, '2')

    expect(load).not.toHaveBeenCalled()
    expect(page.reflowPending).toBe(true)
    expect(page.imageUrl).toContain('/source-page?')
    expect(page.imageUrl).toContain('page=2')
  })

  it('settles a run of pages from one request and keeps their image URLs', async () => {
    const blocks = [{ id: 'p1-b0', html: '<p>合成正文</p>' }]
    const load = vi.fn(async () => ({
      pages: [
        { page: 2, quality: 'ok', blocks },
        { page: 3, quality: 'low', blocks },
        { page: 4, quality: 'missing', blocks: [] },
      ],
    }))
    const { signal } = new AbortController()
    const pages = await source(load).getReflowPages(BOOK, ['2', '3', '4'], signal)

    expect(load).toHaveBeenCalledExactlyOnceWith(2, 3, signal)
    expect([...pages.values()].map(page => [page.id, page.quality, page.blocks.length])).toEqual([
      ['2', 'ok', 1],
      ['3', 'low', 1],
      ['4', 'missing', 0],
    ])
    for (const page of pages.values()) {
      expect(page.reflowPending).toBeUndefined()
      expect(page.imageUrl).toContain(`page=${page.id}`)
    }
  })

  it('leaves out pages the answer does not settle', async () => {
    const load = async () => ({
      pages: [
        { page: 2, quality: 'ok', blocks: [] },
        { page: 9, quality: 'missing', blocks: [] },
        { page: 3, quality: 'missing', blocks: [] },
      ],
    })
    const pages = await source(load).getReflowPages(BOOK, ['2', '3'])
    expect([...pages.keys()]).toEqual(['3'])
  })

  it.each([
    ['a network failure', async () => Promise.reject(new Error('offline')), 'offline'],
    [
      'an unusable payload',
      async () => ({ page: 3, quality: 'ok', blocks: [] }),
      'Reflow pages have an unusable payload',
    ],
  ])('rejects on %s instead of calling the page missing', async (_name, loader, expectedError) => {
    await expect(source(loader).getReflowPages(BOOK, ['3'])).rejects.toThrow(expectedError)
  })

  it('asks again after a busy access check, and gives up after the third time', async () => {
    vi.useFakeTimers()
    try {
      const fetchMock = vi.fn(async () => new Response('{}', { status: 503 }))
      vi.stubGlobal('fetch', fetchMock)
      const api = new ExistingApiReaderDataSource(async () => RECORD)
      const refused = expect(api.getReflowPages(BOOK, ['1'])).rejects.toThrow(
        ReaderReflowBusyError
      )
      await vi.advanceTimersByTimeAsync(2_100)
      await refused
      expect(fetchMock).toHaveBeenCalledTimes(3)

      fetchMock.mockResolvedValueOnce(new Response('{}', { status: 503 }))
      fetchMock.mockResolvedValueOnce(
        Response.json({ pages: [{ page: 1, quality: 'missing', blocks: [] }] })
      )
      const answered = api.getReflowPages(BOOK, ['1'])
      await vi.advanceTimersByTimeAsync(1_100)
      expect((await answered).get('1')?.quality).toBe('missing')
    } finally {
      vi.unstubAllGlobals()
      vi.useRealTimers()
    }
  })
})
