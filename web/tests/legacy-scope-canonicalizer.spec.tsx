// Modified by the Gradus project, 2026.
import { act, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { expect, it, vi } from 'vitest'
import { LegacyScopeCanonicalizer } from '@/components/layout/LegacyScopeCanonicalizer'
import { invalidateClientCache, withClientCache } from '@/core/client-cache'

const fixture = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn(), query: new URLSearchParams() }))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: fixture.push, replace: fixture.replace }),
  usePathname: () => window.location.pathname,
  useSearchParams: () => fixture.query,
}))
it.each([
  ['/learning/books?readerPage=4#text', '/learning/books?readerPage=4#text'],
  ['/learning/books?dt_workspace=removed&readerPage=4#text', '/learning/books?readerPage=4#text'],
  ['/chat?workspace=old&skill_workspace=old&dt_workspace=old', '/chat'],
])('canonicalizes %s to %s without router navigation', (input, expected) => {
  window.history.replaceState(null, '', input)
  fixture.query = new URLSearchParams(window.location.search)
  render(<LegacyScopeCanonicalizer />)
  expect(window.location.pathname + window.location.search + window.location.hash).toBe(expected)
  expect(fixture.push).not.toHaveBeenCalled()
  expect(fixture.replace).not.toHaveBeenCalled()
})

it('does not cancel a pending reading navigation while canonicalizing the current URL', async () => {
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
      <LegacyScopeCanonicalizer />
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
      <LegacyScopeCanonicalizer />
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

it('removes retired scope parameters without losing the reading target or remounting content', () => {
  function Content() {
    const [value, setValue] = useState('')
    return <input aria-label="Draft" value={value} onChange={event => setValue(event.target.value)} />
  }
  window.history.replaceState(null, '', '/learning/books?readerPage=4#text')
  fixture.query = new URLSearchParams('readerPage=4')
  const view = render(<><LegacyScopeCanonicalizer /><Content /></>)
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Unsent question' } })
  window.history.replaceState(null, '', '/learning/books?dt_workspace=retired&workspace=old&skill_workspace=old&readerPage=4#text')
  fixture.query = new URLSearchParams(window.location.search)
  view.rerender(<><LegacyScopeCanonicalizer /><Content /></>)
  expect(window.location.pathname + window.location.search + window.location.hash)
    .toBe('/learning/books?readerPage=4#text')
  expect(screen.getByRole('textbox')).toHaveValue('Unsent question')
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
