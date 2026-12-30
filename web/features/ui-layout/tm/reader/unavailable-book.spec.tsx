// MIT-licensed project file (not derived from DeepTutor sources).

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { initI18n } from '@/i18n/init'
import { encodeReaderBookId, ExistingApiReaderDataSource, type ReaderViewMode } from '@/lib/reader'

import { readerTest } from '@/tests/helpers/reader'
import { ReaderScreen } from './ReaderScreen'

initI18n('en')

const DELETED = 'This material has been deleted.'
const GONE_OR_HIDDEN = 'This material has been deleted, or you do not have access to it.'

/** What the server answers per route; the raw file decides whether there is anything to read. */
let server: { rows: unknown[]; file: number; pages: number }
const requests: string[] = []

function answer(input: RequestInfo | URL): Response {
  const url = String(input)
  requests.push(url)
  if (url.includes('/kb-catalog/books')) {
    return Response.json({ items: server.rows, total: server.rows.length })
  }
  if (url.includes('/reflow-pages')) {
    if (server.pages !== 200) return new Response('{}', { status: server.pages })
    const query = new URL(url, 'http://x').searchParams
    const first = Number(query.get('first'))
    return Response.json({
      pages: Array.from({ length: Number(query.get('count')) }, (_, index) => ({
        page: first + index,
        quality: 'missing',
        blocks: [],
      })),
    })
  }
  if (url.includes('/documents/') && url.includes('/file')) return new Response('x', { status: server.file })
  if (/\/api\/knowledge-bases\/[^/?#]+(?:\?|$)/.test(url)) {
    return server.pages === 200 || server.pages === 422
      ? Response.json({ name: 'my-files' })
      : new Response('{}', { status: server.pages })
  }
  return new Response('{}', { status: 404 })
}

const ROW = {
  kb_name: 'my-files',
  document_id: 'doc-notes-1',
  path: 'notes.pdf',
  title: 'My notes',
  page_count: 12,
}

function open(mode: ReaderViewMode = 'reflow', compact = false) {
  return render(
    <ReaderScreen
      bookId={encodeReaderBookId('my-files', 'notes.pdf', 'doc-notes-1')}
      dataSource={new ExistingApiReaderDataSource()}
      initialPageId="7"
      userId="learner"
      compact={compact}
      modeStore={{ load: () => mode, save: () => undefined }}
      layoutStore={{ load: () => 'scroll', save: () => undefined }}
      positionStore={{ load: () => null, save: () => undefined }}
      fontSizeStore={{ load: () => 100, save: () => undefined }}
    />
  )
}

function phone() {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query.includes('max-width: 767px'),
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }))
}

beforeEach(() => {
  // An open library answers 422 for the pages of a file it does not have.
  server = { rows: [], file: 404, pages: 422 }
  requests.length = 0
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => answer(input))
  )
})
afterEach(() => vi.unstubAllGlobals())

describe('a book that is no longer there', () => {
  const surfaces = [
    ['desktop', () => {}, false],
    ['side panel', () => {}, true],
    ['phone', phone, false],
  ] as const
  for (const [name, setUp, compact] of surfaces) {
    for (const mode of ['reflow', 'original'] as const) {
      readerTest(`says so once, without pages (${name}, ${mode})`, async () => {
        setUp()
        open(mode, compact)
        expect(await screen.findByRole('alert')).toHaveTextContent(DELETED)
        expect(document.querySelectorAll('[data-reader-page-id]')).toHaveLength(0)
        expect(screen.getByLabelText('Page number')).not.toBeVisible()
        expect(document.body).not.toHaveTextContent('Failed to load')
        expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
      })
    }
  }

  for (const status of [404, 500]) {
    readerTest(`does not call it deleted when it may only be hidden (${status})`, async () => {
      server.pages = status
      open()
      expect(await screen.findByRole('alert')).toHaveTextContent(GONE_OR_HIDDEN)
    })
  }

  readerTest('says so without waiting for the catalogue', async () => {
    server = { rows: [], file: 404, pages: 200 }
    open()
    expect(await screen.findByRole('alert')).toHaveTextContent(DELETED)
  })

  readerTest('notices a file deleted since the book was last opened', async () => {
    server = { rows: [ROW], file: 206, pages: 200 }
    const source = new ExistingApiReaderDataSource()
    const id = encodeReaderBookId('my-files', 'notes.pdf', 'doc-notes-1')
    expect((await source.getBook(id)).unavailable).toBeUndefined()
    server = { rows: [ROW], file: 404, pages: 422 }
    expect((await source.getBook(id)).unavailable).toBe('deleted')
  })
})

describe('a book that is there but fails', () => {
  readerTest('keeps its pages when the server only had trouble', async () => {
    server = { rows: [ROW], file: 503, pages: 200 }
    open()
    await waitFor(() => expect(screen.getByLabelText('Page number')).toHaveValue('7'))
    expect(screen.queryByText(DELETED)).toBeNull()
    expect(requests.some(url => url.includes('/documents/doc-notes-1/file'))).toBe(true)
  })

  readerTest('opens when the server never says whether the file is there', async () => {
    server = { rows: [ROW], file: 200, pages: 200 }
    const answers = fetch
    const limit = new AbortController()
    let fileRequested!: () => void
    const requested = new Promise<void>(resolve => {
      fileRequested = resolve
    })
    vi.spyOn(AbortSignal, 'timeout').mockReturnValue(limit.signal)
    vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).includes('/documents/') && String(input).includes('/file')) {
        fileRequested()
        return new Promise((_, reject) => {
          if (init?.signal?.aborted) reject(new Error('aborted'))
          else init?.signal?.addEventListener('abort', () => reject(new Error('aborted')))
        })
      }
      return answers(input)
    })
    open()
    await requested
    limit.abort()
    await waitFor(() => expect(screen.getByLabelText('Page number')).toHaveValue('7'))
    vi.restoreAllMocks()
  })

  readerTest('offers to load a failed page image again', async () => {
    server = { rows: [ROW], file: 200, pages: 200 }
    open('original')
    const image = await screen.findByAltText('Page 7 of 12')
    fireEvent.error(image)
    expect(await screen.findByText('Failed to load image.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByAltText('Page 7 of 12')).toBeInTheDocument()
    expect(screen.queryByText('Failed to load image.')).toBeNull()
  })
})
