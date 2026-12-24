// MIT-licensed project file (not derived from DeepTutor sources).

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { createRef } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { initI18n } from '@/i18n/init'
import {
  ReaderPageCache,
  type ReaderDataSource,
  type ReaderPage,
  type ReaderViewMode,
} from '@/lib/reader'

import { ReaderPageView } from './ReaderPageView'
import { useReaderPages } from './useReaderPages'

initI18n('en')

const FAILED = 'Couldn’t load this page’s reflowed text. Showing the original page.'
const MISSING = 'This page has no reflowed text yet. Showing the original page.'

const IMAGE_PAGE: ReaderPage = {
  id: '1',
  bookId: 'synthetic',
  title: '',
  chapterId: '',
  chapterTitle: '',
  index: 0,
  quality: 'missing',
  blocks: [],
  imageUrl: '/synthetic.png',
  reflowPending: true,
}
const { reflowPending: _pending, ...MISSING_PAGE } = IMAGE_PAGE
const OK_PAGE: ReaderPage = {
  ...MISSING_PAGE,
  quality: 'ok',
  blocks: [{ id: 'p0-b0', html: '<p>reflowed text</p>' }],
}

/** Knows its image at once; the test settles every reflow request itself. */
class DeferredReflowSource implements ReaderDataSource {
  readonly requests: Array<{
    signal: AbortSignal
    resolve: (page: ReaderPage) => void
    reject: (error: unknown) => void
  }> = []

  getBook = () => Promise.reject(new Error('unused'))
  getToc = () => Promise.reject(new Error('unused'))
  getPage = () => Promise.resolve(IMAGE_PAGE)

  getReflowPages = (_bookId: string, _pageIds: readonly string[], signal?: AbortSignal) =>
    new Promise<ReadonlyMap<string, ReaderPage>>((resolve, reject) => {
      signal!.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
      this.requests.push({
        signal: signal!,
        resolve: page => resolve(new Map([[page.id, page]])),
        reject,
      })
    })
}

const ROOT = createRef<HTMLElement>()

function Page({
  source,
  mode = 'reflow',
  lazy = false,
}: {
  source: ReaderDataSource
  mode?: ReaderViewMode
  lazy?: boolean
}) {
  const { entries, loadPage, loadReflow } = useReaderPages(source, 'synthetic')
  return (
    <ReaderPageView
      pageRef={IMAGE_PAGE}
      entry={entries.get('1')}
      mode={mode}
      pageNumber={1}
      pageCount={1}
      lazy={lazy}
      rootRef={ROOT}
      onNear={loadPage}
      loadReflow={loadReflow}
      onOpenImage={() => {}}
    />
  )
}

/** Lets the test say when the page is within reach of the viewport. */
function stubNearness() {
  const margins: string[] = []
  let report: (isIntersecting: boolean) => void = () => {}
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      constructor(
        callback: (entries: Array<{ isIntersecting: boolean }>) => void,
        options: { rootMargin: string }
      ) {
        margins.push(options.rootMargin)
        report = isIntersecting => callback([{ isIntersecting }])
      }
      observe() {}
      disconnect() {}
    }
  )
  return { margins, report: (isIntersecting: boolean) => report(isIntersecting) }
}

describe('loading the scrolling text column', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('waits for the text without showing the page image', async () => {
    const near = stubNearness()
    const source = new DeferredReflowSource()
    render(<Page source={source} lazy />)
    await act(async () => near.report(true))
    await waitFor(() => expect(source.requests).toHaveLength(1))
    expect(screen.queryByRole('img')).toBeNull()
    expect(screen.getByRole('status')).toHaveTextContent('Loading')

    await act(async () => source.requests[0].resolve(OK_PAGE))
    expect(screen.getByText('reflowed text')).toBeInTheDocument()
    expect(screen.queryByRole('img')).toBeNull()
    // Text is requested further ahead than an image would be.
    expect(near.margins[0]).toBe('2500px 0px')
  })

  it.each([
    ['has no text', MISSING_PAGE, MISSING],
    [
      'has unreliable text',
      { ...OK_PAGE, quality: 'low' as const },
      'This page’s reflow is low quality. Showing the original page.',
    ],
  ])('shows the page image when the page %s', async (_name, page, notice) => {
    const near = stubNearness()
    const source = new DeferredReflowSource()
    render(<Page source={source} lazy />)
    await act(async () => near.report(true))
    await waitFor(() => expect(source.requests).toHaveLength(1))
    await act(async () => source.requests[0].resolve(page))
    // An image is fetched from a nearer distance, so the page is observed anew.
    expect(near.margins.at(-1)).toBe('900px 0px')
    expect(screen.queryByRole('img')).toBeNull()
    await act(async () => near.report(true))
    expect(screen.getByRole('img')).toBeInTheDocument()
    expect(screen.getByText(notice)).toBeInTheDocument()
  })

  it('shows the page image when the request fails', async () => {
    const near = stubNearness()
    const source = new DeferredReflowSource()
    render(<Page source={source} lazy />)
    await act(async () => near.report(true))
    await waitFor(() => expect(source.requests).toHaveLength(1))
    await act(async () => source.requests[0].reject(new Error('offline')))
    expect(screen.getByRole('img')).toBeInTheDocument()
    expect(screen.getByText(FAILED)).toBeInTheDocument()
  })

  it('does not leave the learner with an empty page while the server is slow', async () => {
    vi.useFakeTimers()
    const near = stubNearness()
    const source = new DeferredReflowSource()
    render(<Page source={source} lazy />)
    await act(async () => near.report(true))
    await act(async () => vi.advanceTimersByTimeAsync(1400))
    expect(screen.queryByRole('img')).toBeNull()
    await act(async () => vi.advanceTimersByTimeAsync(200))
    expect(screen.getByRole('img')).toBeInTheDocument()
    expect(screen.queryByText(FAILED)).toBeNull()

    await act(async () => source.requests[0].resolve(OK_PAGE))
    expect(screen.getByText('reflowed text')).toBeInTheDocument()
    expect(screen.queryByRole('img')).toBeNull()
  })

  it('takes an unfinished image out again when the page passed by', async () => {
    const near = stubNearness()
    const source = new DeferredReflowSource()
    render(<Page source={source} lazy />)
    await act(async () => near.report(true))
    await waitFor(() => expect(source.requests).toHaveLength(1))
    await act(async () => source.requests[0].resolve(MISSING_PAGE))
    await act(async () => near.report(false))
    expect(screen.queryByRole('img')).toBeNull()

    await act(async () => near.report(true))
    fireEvent.load(screen.getByRole('img'))
    await act(async () => near.report(false))
    expect(screen.getByRole('img')).toBeInTheDocument()
  })
})

describe('loading a page reflow beside its image', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('shows a single page as its image first and replaces it when the reflow arrives', async () => {
    const source = new DeferredReflowSource()
    render(<Page source={source} />)

    expect((await screen.findByRole('img')).getAttribute('src')).toBe('/synthetic.png')
    await waitFor(() => expect(source.requests).toHaveLength(1))
    // Nothing is known about the reflow yet, so nothing is claimed about it.
    expect(screen.queryByText(MISSING)).toBeNull()

    await act(async () => source.requests[0].resolve(OK_PAGE))
    expect(screen.getByText('reflowed text')).toBeInTheDocument()
    expect(screen.queryByRole('img')).toBeNull()
  })

  it('does not ask for a reflow in original mode', async () => {
    const source = new DeferredReflowSource()
    const { rerender } = render(<Page source={source} mode="original" />)
    await screen.findByRole('img')
    await act(async () => {})
    expect(source.requests).toHaveLength(0)

    rerender(<Page source={source} mode="reflow" />)
    await waitFor(() => expect(source.requests).toHaveLength(1))
    rerender(<Page source={source} mode="original" />)
    await waitFor(() => expect(source.requests[0].signal.aborted).toBe(true))
    await act(async () => {})
  })

  it('cancels the request when the page is turned and asks again on return', async () => {
    const source = new DeferredReflowSource()
    const first = render(<Page source={source} />)
    await waitFor(() => expect(source.requests).toHaveLength(1))
    first.unmount()
    await waitFor(() => expect(source.requests[0].signal.aborted).toBe(true))
    await act(async () => {})

    render(<Page source={source} />)
    await waitFor(() => expect(source.requests).toHaveLength(2))
    await act(async () => source.requests[1].resolve(OK_PAGE))
    expect(screen.getByText('reflowed text')).toBeInTheDocument()
  })

  it('cancels the request when scrolling carries the page away', async () => {
    const { report } = stubNearness()
    const source = new DeferredReflowSource()
    render(<Page source={source} lazy />)
    await act(async () => {})
    expect(source.requests).toHaveLength(0)

    await act(async () => report(true))
    await waitFor(() => expect(source.requests).toHaveLength(1))
    await act(async () => report(false))
    await waitFor(() => expect(source.requests[0].signal.aborted).toBe(true))
    expect(screen.queryByText(FAILED)).toBeNull()

    await act(async () => report(true))
    await waitFor(() => expect(source.requests).toHaveLength(2))
  })

  it('drops an answer that arrives after its request was cancelled', async () => {
    const answers: Array<(pages: ReadonlyMap<string, ReaderPage>) => void> = []
    const source: ReaderDataSource = {
      getBook: () => Promise.reject(new Error('unused')),
      getToc: () => Promise.reject(new Error('unused')),
      getPage: () => Promise.resolve(IMAGE_PAGE),
      // Ignores its signal, like a response that was already being decoded.
      getReflowPages: () => new Promise(resolve => answers.push(resolve)),
    }
    const cache = new ReaderPageCache(source, 'synthetic')
    await cache.load('1')
    const left = new AbortController()
    const stale = cache.loadReflow('1', left.signal)
    stale.catch(() => {})
    await waitFor(() => expect(answers).toHaveLength(1))
    left.abort()
    await new Promise(resolve => setTimeout(resolve, 80))
    const current = cache.loadReflow('1', new AbortController().signal)
    await waitFor(() => expect(answers).toHaveLength(2))

    answers[1](new Map([['1', OK_PAGE]]))
    await current
    answers[0](new Map([['1', MISSING_PAGE]]))
    await expect(stale).rejects.toThrow('Aborted')
    expect(cache.get('1')).toBe(OK_PAGE)
  })

  it('does not remember a failed request, and does remember a missing reflow', async () => {
    const source = new DeferredReflowSource()
    const first = render(<Page source={source} />)
    await waitFor(() => expect(source.requests).toHaveLength(1))
    await act(async () => source.requests[0].reject(new Error('offline')))
    expect(screen.getByText(FAILED)).toBeInTheDocument()
    expect(screen.getByRole('img')).toBeInTheDocument()
    first.unmount()

    const second = render(<Page source={source} />)
    await waitFor(() => expect(source.requests).toHaveLength(2))
    await act(async () => source.requests[1].resolve(MISSING_PAGE))
    expect(screen.getByText(MISSING)).toBeInTheDocument()
    second.unmount()

    render(<Page source={source} />)
    expect(await screen.findByText(MISSING)).toBeInTheDocument()
    await act(async () => {})
    expect(source.requests).toHaveLength(2)
  })
})
