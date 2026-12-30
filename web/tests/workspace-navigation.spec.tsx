// Modified by the Gradus project, 2026.
import { act, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { expect, it, vi } from 'vitest'
import { WorkspaceNavigation } from '@/components/workspaces/WorkspaceNavigation'
import { WorkspaceRuntimeBoundary } from '@/components/workspaces/WorkspaceRuntimeBoundary'
import { activeWorkspaceId, selectWorkspace } from '@/lib/workspace-scope'
import { invalidateClientCache, withClientCache } from '@/core/client-cache'

const fixture = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn(), query: new URLSearchParams() }))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: fixture.push, replace: fixture.replace }),
  usePathname: () => window.location.pathname,
  useSearchParams: () => fixture.query,
}))
vi.mock('@/lib/workspaces-api', () => ({
  listWorkspaces: () => Promise.resolve(['first', 'second'].map(workspace_id => ({ workspace_id, kind: 'workspace' }))),
}))

it('keeps default-scope links after draft persistence', async () => {
  window.history.replaceState(null, '', '/chat')
  let saved!: () => void
  const saving = new Promise<void>(resolve => { saved = resolve })
  const save = (event: Event) => (event as CustomEvent<Promise<void>[]>).detail.push(saving)
  window.addEventListener('deeptutor:before-workspace-switch', save)
  render(<><WorkspaceNavigation /><a href="/chat">Home</a></>)
  fireEvent.click(screen.getByText('Home'))
  expect(fixture.push).not.toHaveBeenCalled()
  await act(async () => saved())
  expect(fixture.push).not.toHaveBeenCalled()
  // A real document navigation would change location; only the router is called.
  expect(window.location.search).toBe('')
  window.removeEventListener('deeptutor:before-workspace-switch', save)
})

it('keeps links in the default scope', () => {
  window.history.replaceState(null, '', '/chat')
  fixture.query = new URLSearchParams()
  fixture.push.mockClear()
  render(<><WorkspaceNavigation /><a href="/co-writer" onClick={event => event.preventDefault()}>Notebook</a></>)
  fireEvent.click(screen.getByText('Notebook'))
  expect(fixture.push).not.toHaveBeenCalled()
})

it('writes the tab workspace into a URL that arrived without one', () => {
  window.history.replaceState(null, '', '/chat')
  activeWorkspaceId()
  window.history.replaceState(null, '', '/learning/books')
  fixture.query = new URLSearchParams()
  fixture.replace.mockClear()
  render(<WorkspaceNavigation />)
  expect(window.location.pathname + window.location.search).toBe('/learning/books')
  expect(fixture.replace).not.toHaveBeenCalled()
})

it('keeps a reading navigation target when workspace back-fill starts afterwards', async () => {
  window.history.replaceState(null, '', '/learning/books?dt_workspace=first')
  fixture.query = new URLSearchParams('dt_workspace=first')
  let finishPush!: () => void
  let cancelPush!: () => void
  let pushCanceled = false
  const pushNavigation = new Promise<void>(resolve => {
    finishPush = () => {
      if (!pushCanceled) {
        window.history.replaceState(null, '', '/learning/books/next?dt_workspace=first')
      }
      resolve()
    }
    cancelPush = () => {
      pushCanceled = true
      resolve()
    }
  })
  fixture.push.mockImplementation(() => pushNavigation)
  fixture.replace.mockImplementation(path => {
    cancelPush()
    window.history.replaceState(null, '', path)
  })

  const view = render(
    <>
      <WorkspaceNavigation />
      <a
        href="/learning/books/next?dt_workspace=first"
        onClick={event => {
          event.preventDefault()
          fixture.push('/learning/books/next?dt_workspace=first')
        }}
      >
        Read
      </a>
    </>,
  )

  fireEvent.click(screen.getByRole('link', { name: 'Read' }))
  window.history.replaceState(null, '', '/learning/books')
  fixture.query = new URLSearchParams()
  view.rerender(
    <>
      <WorkspaceNavigation />
      <a
        href="/learning/books/next?dt_workspace=first"
        onClick={event => {
          event.preventDefault()
          fixture.push('/learning/books/next?dt_workspace=first')
        }}
      >
        Read
      </a>
    </>,
  )
  finishPush()
  await act(async () => pushNavigation)

  expect(window.location.pathname + window.location.search).toBe(
    '/learning/books/next?dt_workspace=first',
  )
})

it('does not navigate when the retired workspace is named', async () => {
  window.history.replaceState(null, '', '/learning/books?dt_workspace=removed')
  fixture.query = new URLSearchParams('dt_workspace=removed')
  fixture.push.mockClear()
  render(<WorkspaceNavigation />)
  await vi.waitFor(() => expect(fixture.push).not.toHaveBeenCalled())
})

it('lets the latest navigation win when several switches await a draft', async () => {
  window.history.replaceState(null, '', '/chat?dt_workspace=first')
  fixture.push.mockClear()
  render(<WorkspaceNavigation />)
  await expect(selectWorkspace('first', '/chat')).rejects.toThrow('Explicit content workspaces')
  expect(fixture.push).not.toHaveBeenCalled()
})

it('resets content for query-only switches and back navigation, but retains it within one workspace', () => {
  function Content() {
    const [value, setValue] = useState('')
    return <input aria-label="Local state" value={value} onChange={event => setValue(event.target.value)} />
  }
  fixture.query = new URLSearchParams('dt_workspace=first')
  const view = render(<WorkspaceRuntimeBoundary><Content /></WorkspaceRuntimeBoundary>)
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'First workspace only' } })
  fixture.query = new URLSearchParams('dt_workspace=first&tab=files')
  view.rerender(<WorkspaceRuntimeBoundary><Content /></WorkspaceRuntimeBoundary>)
  expect(screen.getByRole('textbox')).toHaveValue('First workspace only')
  fixture.query = new URLSearchParams()
  view.rerender(<WorkspaceRuntimeBoundary><Content /></WorkspaceRuntimeBoundary>)
  expect(screen.getByRole('textbox')).toHaveValue('First workspace only')
})

it('does not let invalidated in-flight requests overwrite fresh cache entries', async () => {
  let finishOld!: (value: string) => void
  const old = withClientCache('scope-regression', () => new Promise<string>(resolve => { finishOld = resolve }))
  invalidateClientCache('scope-regression')
  await withClientCache('scope-regression', async () => 'fresh')
  finishOld('stale')
  await old
  expect(await withClientCache('scope-regression', async () => 'unexpected')).toBe('fresh')
})

it('keeps navigation snapshots during refresh and clears them on account changes', async () => {
  const { readClientCache } = await import('@/core/client-cache')
  const { invalidateAuthStatusCache } = await import('@/lib/auth')
  const key = 'navigation:retained-view'
  window.history.replaceState(null, '', '/learning?dt_workspace=first')
  await withClientCache(key, async () => 'first account')
  let finish!: (value: string) => void
  const refresh = withClientCache(key, () => new Promise<string>(resolve => { finish = resolve }), { force: true })
  expect(readClientCache(key)).toBe('first account')
  window.history.replaceState(null, '', '/learning')
  expect(readClientCache(key)).toBe('first account')
  window.history.replaceState(null, '', '/learning?dt_workspace=first')
  invalidateAuthStatusCache()
  expect(readClientCache(key)).toBeUndefined()
  finish('outdated account response')
  await refresh
  expect(readClientCache(key)).toBeUndefined()
})
