// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MessageCircle } from 'lucide-react'

import { initI18n } from '@/i18n/init'
import { invalidateClientCache } from '@/core/client-cache'
import { encodeReaderBookId } from '@/core/reading/book-id'
import type { SessionSummary } from '@/lib/session-api'
import { CommandPalette } from '@/components/sidebar/CommandPalette'
import { jsonResponse, stubFetch, type RecordedFetch } from '@/tests/helpers/boundary'

import { rawBook, rawCatalog } from './knowledge-fixtures'

initI18n('en')

const nav = vi.hoisted(() => ({ push: vi.fn() }))
const close = vi.hoisted(() => ({ onClose: vi.fn() }))

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: nav.push }),
  usePathname: () => '/learning',
}))

const categories = [{ id: 'learning', label: 'My learning', icon: MessageCircle, href: '/learning' }]
const BOOK_SEARCH_DELAY = 250
const LINEAR_DOCUMENT_ID = 'doc-linear-algebra'
const LINEAR = rawBook({
  title: 'Linear Algebra',
  authors: ['Gilbert Strang'],
  kb_name: 'Textbooks',
  path: 'books/linear.pdf',
  document_id: LINEAR_DOCUMENT_ID,
})

function session(id: string, title: string): SessionSummary {
  return {
    id,
    session_id: id,
    title,
    created_at: 1,
    updated_at: 1,
    message_count: 1,
    last_message: '',
  }
}

function renderPalette({ sessions = [] }: { sessions?: SessionSummary[] } = {}) {
  render(
    <CommandPalette
      open
      onClose={close.onClose}
      categories={categories}
      sessions={sessions}
      onNewChat={() => {}}
    />,
  )
}

async function flushMicrotasks() {
  for (let i = 0; i < 6; i += 1) {
    await Promise.resolve()
  }
}

async function type(value: string) {
  fireEvent.change(screen.getByRole('combobox'), { target: { value } })
  await act(async () => {
    await vi.advanceTimersByTimeAsync(260)
    await flushMicrotasks()
  })
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

/** Call the field's React handler without act, to stop before passive effects run. */
function changeOutsideAct(value: string) {
  const input = screen.getByRole('combobox')
  const propsKey = Object.keys(input).find(key => key.startsWith('__reactProps$'))
  if (!propsKey) throw new Error('React props not found on the search field')
  const props = (input as unknown as Record<string, { onChange: (event: { target: { value: string } }) => void }>)[propsKey]
  const environment = globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }
  const previous = environment.IS_REACT_ACT_ENVIRONMENT
  environment.IS_REACT_ACT_ENVIRONMENT = false
  try {
    props.onChange({ target: { value } })
  } finally {
    environment.IS_REACT_ACT_ENVIRONMENT = previous
  }
}

let catalogRequests: RecordedFetch[]
let catalogResponder: (request: RecordedFetch) => Response | Promise<Response>

beforeEach(() => {
  vi.useFakeTimers()
  invalidateClientCache('')
  nav.push.mockReset()
  close.onClose.mockReset()
  window.history.replaceState({}, '', '/learning')
  catalogRequests = []
  catalogResponder = () => jsonResponse(rawCatalog({ total: 0, items: [] }))
  stubFetch((request) => {
    if (request.pathname === '/api/capabilities/registered') {
      return jsonResponse({ capabilities: [] })
    }
    if (request.pathname === '/api/dashboard/learning-index') {
      return jsonResponse({ sources: { mastery: [] }, failed: [] })
    }
    if (request.pathname === '/api/kb-catalog/books') {
      catalogRequests.push(request)
      return catalogResponder(request)
    }
    return undefined
  })
  // jsdom has no layout; the palette keeps the active row in view.
  Element.prototype.scrollIntoView = () => {}
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('finds a book by title and opens its reader route', async () => {
  catalogResponder = () => jsonResponse(rawCatalog({ total: 1, items: [LINEAR] }))
  renderPalette()

  await type('linear')

  expect(catalogRequests).toHaveLength(1)
  expect(catalogRequests[0].searchParams.get('q')).toBe('linear')
  expect(catalogRequests[0].searchParams.get('limit')).toBe('6')
  expect(screen.getByText('Books')).toBeInTheDocument()
  expect(screen.getByText('Linear Algebra')).toBeInTheDocument()
  expect(screen.getByText('Gilbert Strang · Textbooks')).toBeInTheDocument()

  fireEvent.click(screen.getByText('Linear Algebra'))

  expect(close.onClose).toHaveBeenCalledTimes(1)
  expect(nav.push).toHaveBeenCalledWith(
    `/learning/reader/${encodeReaderBookId('Textbooks', 'books/linear.pdf', LINEAR_DOCUMENT_ID)}`,
  )
})

it('makes no catalogue request for an empty query or one ASCII letter, and accepts one CJK character', async () => {
  renderPalette()

  await act(async () => {
    await vi.advanceTimersByTimeAsync(1000)
  })
  expect(catalogRequests).toHaveLength(0)

  await type('l')
  expect(catalogRequests).toHaveLength(0)

  catalogResponder = () => jsonResponse(rawCatalog({ total: 1, items: [LINEAR] }))
  await type('li')
  expect(catalogRequests).toHaveLength(1)

  await type('线')
  expect(catalogRequests).toHaveLength(2)
})

it('ignores a stale response when a newer query has already answered', async () => {
  const first = deferred<Response>()
  const second = deferred<Response>()
  let call = 0
  catalogResponder = () => (call++ === 0 ? first.promise : second.promise)
  renderPalette()

  await type('li')
  await type('lin')
  expect(catalogRequests).toHaveLength(2)

  await act(async () => {
    second.resolve(jsonResponse(rawCatalog({ total: 1, items: [LINEAR] })))
    await flushMicrotasks()
  })
  expect(screen.getByText('Linear Algebra')).toBeInTheDocument()

  await act(async () => {
    first.resolve(
      jsonResponse(
        rawCatalog({
          total: 1,
          items: [rawBook({ title: 'Stale result', path: 'books/stale.pdf', ocr: { state: 'done' } })],
        }),
      ),
    )
    await flushMicrotasks()
  })
  expect(screen.queryByText('Stale result')).not.toBeInTheDocument()
  expect(screen.getByText('Linear Algebra')).toBeInTheDocument()
})

it('keeps the other groups when the catalogue request fails', async () => {
  catalogResponder = () => jsonResponse({ detail: 'catalogue unavailable' }, 500)
  renderPalette()

  await type('learn')

  expect(catalogRequests).toHaveLength(1)
  expect(screen.getByText('My learning')).toBeInTheDocument()
  expect(screen.queryByText('Books')).not.toBeInTheDocument()
})

it('answers a repeated query from the cache without another request', async () => {
  catalogResponder = () => jsonResponse(rawCatalog({ total: 1, items: [LINEAR] }))
  renderPalette()

  await type('linear')
  expect(catalogRequests).toHaveLength(1)

  await type('')
  await type('linear')

  expect(catalogRequests).toHaveLength(1)
  expect(screen.getByText('Linear Algebra')).toBeInTheDocument()
})

it('retires an older request as soon as a cache hit writes its rows', async () => {
  catalogResponder = () => jsonResponse(rawCatalog({ total: 1, items: [LINEAR] }))
  renderPalette()

  await type('linear')
  expect(screen.getByText('Linear Algebra')).toBeInTheDocument()
  await type('')

  const stale = deferred<Response>()
  catalogResponder = () => stale.promise
  await type('li')
  expect(catalogRequests).toHaveLength(2)

  // The cache hit and its invalidation happen inside this event. Resolve the
  // older request before the effect for the new query has had time to run.
  changeOutsideAct('linear')
  stale.resolve(
    jsonResponse(
      rawCatalog({
        total: 1,
        items: [rawBook({ title: 'Stale result', path: 'books/stale.pdf' })],
      }),
    ),
  )
  await flushMicrotasks()
  await act(async () => {})

  expect(screen.queryByText('Stale result')).not.toBeInTheDocument()
  expect(screen.getByText('Linear Algebra')).toBeInTheDocument()
})

it('keeps the active row by identity when the Books group arrives above it', async () => {
  const books = deferred<Response>()
  catalogResponder = () => books.promise
  renderPalette({ sessions: [session('s1', 'Algebra one'), session('s2', 'Algebra two')] })

  fireEvent.change(screen.getByRole('combobox'), { target: { value: 'algebra' } })
  await act(async () => {
    await vi.advanceTimersByTimeAsync(BOOK_SEARCH_DELAY)
  })
  expect(catalogRequests).toHaveLength(1)

  // The conversations are already there; put the selection on the second one.
  const input = screen.getByRole('combobox')
  fireEvent.keyDown(input, { key: 'ArrowDown' })
  expect(screen.getByRole('option', { name: 'Algebra two' })).toHaveAttribute('aria-selected', 'true')

  await act(async () => {
    books.resolve(jsonResponse(rawCatalog({ total: 1, items: [LINEAR] })))
    await flushMicrotasks()
  })
  expect(screen.getByText('Books')).toBeInTheDocument()

  expect(screen.getByRole('option', { name: 'Algebra two' })).toHaveAttribute('aria-selected', 'true')
  fireEvent.keyDown(input, { key: 'Enter' })
  expect(nav.push).toHaveBeenCalledWith('/chat/s2')
  expect(nav.push).not.toHaveBeenCalledWith(
    `/learning/reader/${encodeReaderBookId('Textbooks', 'books/linear.pdf', LINEAR_DOCUMENT_ID)}`,
  )
})

it('searches books for an ordinary account', async () => {
  catalogResponder = () => jsonResponse(rawCatalog({ total: 1, items: [LINEAR] }))
  renderPalette()

  await type('linear')

  expect(catalogRequests).toHaveLength(1)
  expect(screen.getByText('Books')).toBeInTheDocument()
  expect(screen.getByText('Linear Algebra')).toBeInTheDocument()
})

it('waits for the book request before saying there are no results', async () => {
  const books = deferred<Response>()
  catalogResponder = () => books.promise
  renderPalette()

  fireEvent.change(screen.getByRole('combobox'), { target: { value: 'linear' } })
  // Still inside the debounce: no answer yet, so no empty state either.
  expect(screen.queryByText('No matching records')).not.toBeInTheDocument()

  await act(async () => {
    await vi.advanceTimersByTimeAsync(BOOK_SEARCH_DELAY)
  })
  expect(catalogRequests).toHaveLength(1)
  // The request is in flight and matches nothing else: keep the empty state back.
  expect(screen.queryByText('No matching records')).not.toBeInTheDocument()

  await act(async () => {
    books.resolve(jsonResponse(rawCatalog({ total: 0, items: [] })))
    await flushMicrotasks()
  })
  expect(screen.getByText('No matching records')).toBeInTheDocument()
})

it('shows the empty state once a failed request has settled', async () => {
  catalogResponder = () => jsonResponse({ detail: 'catalogue unavailable' }, 500)
  renderPalette()

  fireEvent.change(screen.getByRole('combobox'), { target: { value: 'linear' } })
  expect(screen.queryByText('No matching records')).not.toBeInTheDocument()

  await act(async () => {
    await vi.advanceTimersByTimeAsync(BOOK_SEARCH_DELAY)
    await flushMicrotasks()
  })
  expect(catalogRequests).toHaveLength(1)
  expect(screen.getByText('No matching records')).toBeInTheDocument()
})
