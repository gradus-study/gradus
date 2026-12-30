// MIT-licensed project file (not derived from DeepTutor sources).
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import KnowledgePage from '@/components/knowledge/KnowledgePage'
import { invalidateKnowledgeCaches } from '@/features/knowledge/api/catalog'
import { initI18n } from '@/i18n/init'
import { invalidateAuthStatusCache } from '@/lib/auth'
import { jsonResponse, stubFetch } from '@/tests/helpers/boundary'

const nav = vi.hoisted(() => ({
  kbName: 'papers',
  replace: vi.fn(),
  push: vi.fn(),
}))

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: nav.replace, push: nav.push }),
  usePathname: () => `/knowledge-bases/${nav.kbName}`,
  useSearchParams: () => new URLSearchParams(''),
  useParams: () => ({ kbName: nav.kbName }),
}))

initI18n('en')

type Library = Record<string, unknown>

function library(overrides: Library = {}): Library {
  return {
    name: 'papers',
    is_default: false,
    status: 'ready',
    statistics: {
      rag_provider: 'library_search',
      raw_documents: 2,
      active_signature: 'sig-2',
      index_versions: [
        { version: 'version-2', signature: 'sig-2', ready: true },
        { version: '', legacy: true, ready: false },
      ],
    },
    ...overrides,
  }
}

function serve(kb: Library) {
  return stubFetch(req => {
    if (req.pathname === '/api/auth/status') {
      return jsonResponse({
        enabled: true,
        authenticated: true,
        role: 'user',
        user_id: 'u1',
      })
    }
    if (req.pathname === '/api/knowledge-bases/list') {
      return jsonResponse([kb])
    }
    if (req.pathname === '/api/knowledge-bases/rag-providers') {
      return jsonResponse({
        providers: [{ id: 'library_search', name: 'Text search', modes: [] }],
      })
    }
    if (req.pathname.endsWith('/files')) {
      return jsonResponse({ files: [] })
    }
    if (req.method === 'POST' && /\/(reindex|retry)$/.test(req.pathname)) {
      return jsonResponse({ task_id: 'task-1' })
    }
    if (req.method === 'DELETE' && req.pathname === '/api/knowledge-bases/papers') {
      return jsonResponse({ ok: true })
    }
    return undefined
  })
}

async function openSection(user: ReturnType<typeof userEvent.setup>, name: string) {
  await user.click(await screen.findByRole('button', { name }))
}

/** The task progress stream the page opens once a rebuild is accepted. */
class Stream {
  addEventListener = vi.fn()
  close = vi.fn()
}

class Socket {
  close = vi.fn()
}

beforeEach(() => {
  vi.stubGlobal('EventSource', Stream)
  vi.stubGlobal('WebSocket', Socket)
  invalidateAuthStatusCache()
  invalidateKnowledgeCaches()
  HTMLElement.prototype.scrollTo = vi.fn()
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  invalidateAuthStatusCache()
  invalidateKnowledgeCaches()
})

describe('rebuilding a knowledge base', () => {
  it('does not delete a library when the confirmation is declined', async () => {
    const calls = serve(library()).calls
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const user = userEvent.setup()
    render(<KnowledgePage />)

    await user.click(await screen.findByRole('button', { name: 'Settings' }))
    await user.click(await screen.findByRole('button', { name: /delete knowledge base/i }))

    expect(confirm).toHaveBeenCalledWith('Delete knowledge base "papers"?')
    expect(calls.some(call => call.method === 'DELETE')).toBe(false)
    confirm.mockRestore()
  })

  it('lists its index versions and re-indexes with a POST that carries no body', async () => {
    const calls = serve(
      library({
        statistics: {
          ...(library().statistics as Library),
          needs_reindex: true,
        },
      })
    ).calls
    const user = userEvent.setup()
    render(<KnowledgePage />)

    await openSection(user, 'Index versions')
    expect(await screen.findByRole('img', { name: 'Active version' })).toBeVisible()
    expect(screen.getByRole('img', { name: 'Legacy index format' })).toBeVisible()

    await user.click(screen.getByRole('button', { name: 'Re-index' }))

    await waitFor(() =>
      expect(
        calls.filter(call => call.pathname === '/api/knowledge-bases/papers/reindex')
      ).toHaveLength(1)
    )
    const [reindex] = calls.filter(call => call.pathname.endsWith('/reindex'))
    expect(reindex.method).toBe('POST')
    expect(reindex.body).toBeNull()
    expect(calls.some(call => call.pathname.endsWith('/retry'))).toBe(false)
  })

  it('retries a failed library from its index versions instead of rebuilding it', async () => {
    const calls = serve(library({ status: 'error' })).calls
    const user = userEvent.setup()
    render(<KnowledgePage />)

    await openSection(user, 'Index versions')
    const section = (
      await screen.findByText('Index versions', {
        selector: 'div',
      })
    ).closest('.space-y-4') as HTMLElement
    await user.click(within(section).getByRole('button', { name: 'Retry indexing' }))

    await waitFor(() =>
      expect(
        calls.filter(call => call.pathname === '/api/knowledge-bases/papers/retry')
      ).toHaveLength(1)
    )
    expect(calls.some(call => call.pathname.endsWith('/reindex'))).toBe(false)
  })
})

describe('adding documents to a library that cannot take them', () => {
  it('says a library in the old index format must be re-indexed first', async () => {
    serve(
      library({
        statistics: {
          ...(library().statistics as Library),
          needs_reindex: true,
        },
      })
    )
    const user = userEvent.setup()
    render(<KnowledgePage />)

    await openSection(user, 'Add documents')
    expect(
      await screen.findByText(
        'This knowledge base is in legacy index format and needs reindex before upload.'
      )
    ).toBeVisible()
  })

  it('says a library that is still being built cannot take uploads yet', async () => {
    serve(library({ status: 'initializing' }))
    const user = userEvent.setup()
    render(<KnowledgePage />)

    await openSection(user, 'Add documents')
    expect(
      await screen.findByText(
        'This knowledge base is currently initializing and cannot accept uploads yet.'
      )
    ).toBeVisible()
  })

  it('offers to retry a failed library and sends the retry', async () => {
    const calls = serve(library({ status: 'error' })).calls
    const user = userEvent.setup()
    render(<KnowledgePage />)

    await openSection(user, 'Add documents')
    const dropHint = await screen.findByText(
      'Choosing a folder here is a one-time import. For a folder that stays in sync, use Linked folders.'
    )
    const section = dropHint.closest('.space-y-4, .space-y-5, .space-y-6') as HTMLElement
    await user.click(within(section).getByRole('button', { name: 'Retry indexing' }))

    await waitFor(() =>
      expect(
        calls.filter(call => call.pathname === '/api/knowledge-bases/papers/retry')
      ).toHaveLength(1)
    )
  })
})
