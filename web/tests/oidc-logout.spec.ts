import { afterEach, describe, expect, it, vi } from 'vitest'
import { logout } from '@/lib/auth'

afterEach(() => vi.unstubAllGlobals())

describe('logout continuation', () => {
  it('returns the same-origin continuation from the local logout POST', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>(
      async () =>
        new Response(
          JSON.stringify({
            ok: true,
            continuation_url: '/api/auth/oidc/logout/continue?state=synthetic-state',
            sso_cookie_may_remain: true,
          }),
          { status: 200 }
        )
    )
    vi.stubGlobal('fetch', fetch)
    expect(await logout()).toEqual({
      continuationUrl: '/api/auth/oidc/logout/continue?state=synthetic-state',
      ssoCookieMayRemain: true,
    })
    expect(fetch.mock.calls[0]?.[1]).toMatchObject({ method: 'POST' })
  })

  it.each([
    'https://evil.example',
    '//evil.example',
    '/api/auth/oidc/logout/continue?state=ok&redirect=evil',
  ])('rejects untrusted continuation %s', async continuation => {
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              continuation_url: continuation,
              sso_cookie_may_remain: true,
            }),
            { status: 200 }
          )
      )
    )
    expect(await logout()).toEqual({ ssoCookieMayRemain: true })
  })

  it('keeps the local logout response compatible', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('{"ok":true}', { status: 200 }))
    )
    expect(await logout()).toEqual({ ssoCookieMayRemain: false })
  })
})
