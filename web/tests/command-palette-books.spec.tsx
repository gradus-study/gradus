// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MessageCircle } from 'lucide-react'

import { encodeReaderBookId } from '@/lib/reader/book-id'
import type { SessionSummary } from '@/lib/session-api'

import { rawBook, rawCatalog } from './knowledge-fixtures'

const nav = vi.hoisted(() => ({ push: vi.fn() }))
const catalog = vi.hoisted(() => ({ list: vi.fn() }))
const close = vi.hoisted(() => ({ onClose: vi.fn() }))

vi.mock('next/navigation', () => ({ useRouter: () => ({ push: nav.push }) }))
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'en' } }),
}))
vi.mock('@/features/capabilities/useCapabilityCatalog', () => ({ useCapabilityFilter: () => null }))
vi.mock('@/hooks/useLearningIndex', () => ({ useLearningIndex: () => ({ sources: {} }) }))
vi.mock('@/lib/learning-dashboard', () => ({ allLearningActivity: () => [] }))
vi.mock('@/features/ui-layout/tm/knowledge/catalog-api', () => ({
  KnowledgeCatalogClient: { list: catalog.list },
  UnknownLibraryError: class UnknownLibraryError extends Error {},
}))

const { CommandPalette } = await import('@/components/sidebar/CommandPalette')

const categories = [{ id: 'learning', label: 'My learning', icon: MessageCircle, href: '/learning' }]
const BOOK_SEARCH_DELAY = 250
const LINEAR = rawBook({
  title: 'Linear Algebra',
  authors: ['Gilbert Strang'],
  kb_name: 'Textbooks',
  document_key: 'books/linear.pdf',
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

async function type(value: string) {
  fireEvent.change(screen.getByRole('combobox'), { target: { value } })
  await act(async () => {
    await vi.advanceTimersByTimeAsync(260)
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

beforeEach(() => {
  vi.useFakeTimers()
  nav.push.mockReset()
  catalog.list.mockReset()
  close.onClose.mockReset()
  // jsdom has no layout; the palette keeps the active row in view.
  Element.prototype.scrollIntoView = () => {}
})

afterEach(() => {
  vi.useRealTimers()
})

it('finds a book by title and opens its reader route', async () => {
  catalog.list.mockResolvedValue(rawCatalog({ total: 1, items: [LINEAR] }))
  renderPalette()

  await type('linear')

  expect(catalog.list).toHaveBeenCalledTimes(1)
  const query = catalog.list.mock.calls[0][0]
  expect(query.params().get('q')).toBe('linear')
  expect(query.params().get('limit')).toBe('6')
  expect(screen.getByText('Books')).toBeInTheDocument()
  expect(screen.getByText('Linear Algebra')).toBeInTheDocument()
  expect(screen.getByText('Gilbert Strang · Textbooks')).toBeInTheDocument()

  fireEvent.click(screen.getByText('Linear Algebra'))

  expect(close.onClose).toHaveBeenCalledTimes(1)
  expect(nav.push).toHaveBeenCalledWith(
    `/learning/reader/${encodeReaderBookId('Textbooks', 'books/linear.pdf')}?dt_workspace=`,
  )
})

it('makes no catalogue request for an empty query or one ASCII letter, and accepts one CJK character', async () => {
  renderPalette()

  await act(async () => {
    await vi.advanceTimersByTimeAsync(1000)
  })
  expect(catalog.list).not.toHaveBeenCalled()

  await type('l')
  expect(catalog.list).not.toHaveBeenCalled()

  catalog.list.mockResolvedValue(rawCatalog({ total: 1, items: [LINEAR] }))
  await type('li')
  expect(catalog.list).toHaveBeenCalledTimes(1)

  await type('线')
  expect(catalog.list).toHaveBeenCalledTimes(2)
})

it('ignores a stale response when a newer query has already answered', async () => {
  const first = deferred<ReturnType<typeof rawCatalog>>()
  const second = deferred<ReturnType<typeof rawCatalog>>()
  catalog.list.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
  renderPalette()

  await type('li')
  await type('lin')
  expect(catalog.list).toHaveBeenCalledTimes(2)

  await act(async () => {
    second.resolve(rawCatalog({ total: 1, items: [LINEAR] }))
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(screen.getByText('Linear Algebra')).toBeInTheDocument()

  await act(async () => {
    first.resolve(
      rawCatalog({
        total: 1,
        items: [rawBook({ title: 'Stale result', document_key: 'books/stale.pdf', ocr: { state: 'done' } })],
      }),
    )
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(screen.queryByText('Stale result')).not.toBeInTheDocument()
  expect(screen.getByText('Linear Algebra')).toBeInTheDocument()
})

it('keeps the other groups when the catalogue request fails', async () => {
  catalog.list.mockRejectedValue(new Error('catalogue unavailable'))
  renderPalette()

  await type('learn')

  expect(catalog.list).toHaveBeenCalledTimes(1)
  expect(screen.getByText('My learning')).toBeInTheDocument()
  expect(screen.queryByText('Books')).not.toBeInTheDocument()
})

it('answers a repeated query from the cache without another request', async () => {
  catalog.list.mockResolvedValue(rawCatalog({ total: 1, items: [LINEAR] }))
  renderPalette()

  await type('linear')
  expect(catalog.list).toHaveBeenCalledTimes(1)

  await type('')
  await type('linear')

  expect(catalog.list).toHaveBeenCalledTimes(1)
  expect(screen.getByText('Linear Algebra')).toBeInTheDocument()
})

it('retires an older request as soon as a cache hit writes its rows', async () => {
  catalog.list.mockResolvedValue(rawCatalog({ total: 1, items: [LINEAR] }))
  renderPalette()

  await type('linear')
  expect(screen.getByText('Linear Algebra')).toBeInTheDocument()
  await type('')

  const stale = deferred<ReturnType<typeof rawCatalog>>()
  catalog.list.mockReturnValueOnce(stale.promise)
  await type('li')
  expect(catalog.list).toHaveBeenCalledTimes(2)

  // The cache hit and its invalidation happen inside this event. Resolve the
  // older request before the effect for the new query has had time to run.
  changeOutsideAct('linear')
  stale.resolve(
    rawCatalog({
      total: 1,
      items: [rawBook({ title: 'Stale result', document_key: 'books/stale.pdf' })],
    }),
  )
  await Promise.resolve()
  await Promise.resolve()
  await act(async () => {})

  expect(screen.queryByText('Stale result')).not.toBeInTheDocument()
  expect(screen.getByText('Linear Algebra')).toBeInTheDocument()
})

it('keeps the active row by identity when the Books group arrives above it', async () => {
  const books = deferred<ReturnType<typeof rawCatalog>>()
  catalog.list.mockReturnValue(books.promise)
  renderPalette({ sessions: [session('s1', 'Algebra one'), session('s2', 'Algebra two')] })

  fireEvent.change(screen.getByRole('combobox'), { target: { value: 'algebra' } })
  await act(async () => {
    await vi.advanceTimersByTimeAsync(BOOK_SEARCH_DELAY)
  })
  expect(catalog.list).toHaveBeenCalledTimes(1)

  // The conversations are already there; put the selection on the second one.
  const input = screen.getByRole('combobox')
  fireEvent.keyDown(input, { key: 'ArrowDown' })
  expect(screen.getByRole('option', { name: 'Algebra two' })).toHaveAttribute('aria-selected', 'true')

  await act(async () => {
    books.resolve(rawCatalog({ total: 1, items: [LINEAR] }))
  })
  expect(screen.getByText('Books')).toBeInTheDocument()

  expect(screen.getByRole('option', { name: 'Algebra two' })).toHaveAttribute('aria-selected', 'true')
  fireEvent.keyDown(input, { key: 'Enter' })
  expect(nav.push).toHaveBeenCalledWith('/chat/s2?dt_workspace=')
  expect(nav.push).not.toHaveBeenCalledWith(
    `/learning/reader/${encodeReaderBookId('Textbooks', 'books/linear.pdf')}?dt_workspace=`,
  )
})

it('searches books for an ordinary account', async () => {
  catalog.list.mockResolvedValue(rawCatalog({ total: 1, items: [LINEAR] }))
  renderPalette()

  await type('linear')

  expect(catalog.list).toHaveBeenCalledTimes(1)
  expect(screen.getByText('Books')).toBeInTheDocument()
  expect(screen.getByText('Linear Algebra')).toBeInTheDocument()
})

it('waits for the book request before saying there are no results', async () => {
  const books = deferred<ReturnType<typeof rawCatalog>>()
  catalog.list.mockReturnValue(books.promise)
  renderPalette()

  fireEvent.change(screen.getByRole('combobox'), { target: { value: 'linear' } })
  // Still inside the debounce: no answer yet, so no empty state either.
  expect(screen.queryByText('navigation.noResults')).not.toBeInTheDocument()

  await act(async () => {
    await vi.advanceTimersByTimeAsync(BOOK_SEARCH_DELAY)
  })
  expect(catalog.list).toHaveBeenCalledTimes(1)
  // The request is in flight and matches nothing else: keep the empty state back.
  expect(screen.queryByText('navigation.noResults')).not.toBeInTheDocument()

  await act(async () => {
    books.resolve(rawCatalog({ total: 0, items: [] }))
  })
  expect(screen.getByText('navigation.noResults')).toBeInTheDocument()
})

it('shows the empty state once a failed request has settled', async () => {
  catalog.list.mockRejectedValue(new Error('catalogue unavailable'))
  renderPalette()

  fireEvent.change(screen.getByRole('combobox'), { target: { value: 'linear' } })
  expect(screen.queryByText('navigation.noResults')).not.toBeInTheDocument()

  await act(async () => {
    await vi.advanceTimersByTimeAsync(BOOK_SEARCH_DELAY)
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(catalog.list).toHaveBeenCalledTimes(1)
  expect(screen.getByText('navigation.noResults')).toBeInTheDocument()
})
