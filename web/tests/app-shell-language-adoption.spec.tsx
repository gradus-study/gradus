// Modified by the Gradus project, 2026.
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AppShellProvider, useAppShell } from '@/context/AppShellContext'
import { LANGUAGE_STORAGE_KEY, RESPONSE_LANGUAGE_STORAGE_KEY } from '@/context/app-shell-storage'
import {
  preferredLanguagesForLocale,
  preferredLanguagesFromLocales,
} from '@/i18n/languages'
import { apiFetch } from '@/lib/api'
import { updateRecoveryPrincipal } from '@/lib/recovery-principal'

// This fixture exercises language adoption, independently of auth bootstrap.
vi.mock('@/lib/auth', () => ({ fetchAuthStatus: vi.fn(async () => null) }))
vi.mock('@/lib/api', () => ({
  apiFetch: vi.fn(),
  apiUrl: (path: string) => path,
}))

function LanguageProbe() {
  const { language, languageReady } = useAppShell()
  return (
    <output data-testid="language" data-ready={languageReady}>
      {language}
    </output>
  )
}

beforeEach(() => {
  localStorage.clear()
  vi.mocked(apiFetch).mockReset()
})

afterEach(() => {
  cleanup()
  updateRecoveryPrincipal(null)
})

function setBrowserLanguages(languages: string[]) {
  Object.defineProperty(window.navigator, 'languages', {
    configurable: true,
    value: languages,
  })
  Object.defineProperty(window.navigator, 'language', {
    configurable: true,
    value: languages[0] ?? '',
  })
}

function mockUiSettings(
  payload: Record<string, unknown>,
  writes: Array<Record<string, unknown>> = [],
) {
  vi.mocked(apiFetch).mockImplementation(async (_url, init) => {
    await new Promise((resolve) => setTimeout(resolve, 20))
    if (init?.method === 'PUT') {
      writes.push(JSON.parse(String(init.body)) as Record<string, unknown>)
    }
    return {
      ok: true,
      json: async () => payload,
    } as Response
  })
}

it('adopts Chinese UI and Japanese output preferences from the server on a new browser', async () => {
  mockUiSettings({ language: 'zh', response_language: 'ja' })
  render(
    <AppShellProvider>
      <LanguageProbe />
    </AppShellProvider>
  )

  await waitFor(() =>
    expect(screen.getByTestId('language')).toHaveAttribute('data-ready', 'true'),
  )
  expect(screen.getByTestId('language')).toHaveTextContent('zh')
  expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe('zh')
  expect(localStorage.getItem(RESPONSE_LANGUAGE_STORAGE_KEY)).toBe('ja')
})

it("treats a configured account as authoritative over a stale browser choice", async () => {
  localStorage.setItem(LANGUAGE_STORAGE_KEY, 'ja')
  mockUiSettings({
    authenticated: true,
    language_configured: true,
    language: 'zh',
    response_language: 'zh',
  })
  render(
    <AppShellProvider>
      <LanguageProbe />
    </AppShellProvider>
  )

  await waitFor(() =>
    expect(screen.getByTestId('language')).toHaveAttribute('data-ready', 'true'),
  )
  expect(screen.getByTestId('language')).toHaveTextContent('zh')
  expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe('zh')
  expect(localStorage.getItem(RESPONSE_LANGUAGE_STORAGE_KEY)).toBe('zh')
})

describe('an authenticated account with no language preference', () => {
  it.each([
    ['zh-CN', 'zh', 'zh'],
    ['zh-TW', 'zh', 'zh'],
    ['en-US', 'en', 'en'],
    ['ja-JP', 'ja', 'ja'],
    ['ko-KR', 'en', 'en'],
  ])(
    'persists navigator.languages %s as %s / %s through the settings API',
    async (locale, language, responseLanguage) => {
      setBrowserLanguages([locale])
      const writes: Array<Record<string, unknown>> = []
      mockUiSettings(
        {
          authenticated: true,
          language_configured: false,
          language: 'en',
          response_language: 'en',
        },
        writes,
      )

      render(
        <AppShellProvider>
          <LanguageProbe />
        </AppShellProvider>
      )

      await waitFor(() =>
        expect(screen.getByTestId('language')).toHaveAttribute('data-ready', 'true'),
      )
      expect(screen.getByTestId('language')).toHaveTextContent(language)
      await waitFor(() => expect(writes).toHaveLength(1))
      expect(writes[0]).toEqual({
        language,
        response_language: responseLanguage,
      })
      expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe(language)
      expect(localStorage.getItem(RESPONSE_LANGUAGE_STORAGE_KEY)).toBe(responseLanguage)
    },
  )

  it('replaces cache left by a previous account on an imported account first login', async () => {
    localStorage.setItem(LANGUAGE_STORAGE_KEY, 'ja')
    localStorage.setItem(RESPONSE_LANGUAGE_STORAGE_KEY, 'ja')
    setBrowserLanguages(['zh-TW'])
    const writes: Array<Record<string, unknown>> = []
    mockUiSettings(
      {
        authenticated: true,
        language_configured: false,
        language: 'en',
        response_language: 'en',
      },
      writes,
    )

    render(
      <AppShellProvider>
        <LanguageProbe />
      </AppShellProvider>
    )

    await waitFor(() => expect(writes).toHaveLength(1))
    expect(writes[0]).toEqual({ language: 'zh', response_language: 'zh' })
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe('zh')
    expect(localStorage.getItem(RESPONSE_LANGUAGE_STORAGE_KEY)).toBe('zh')
  })
})

it('shows the browser language on anonymous pages without writing account storage', async () => {
  setBrowserLanguages(['zh-CN'])
  const writes: Array<Record<string, unknown>> = []
  mockUiSettings(
    {
      authenticated: false,
      language_configured: false,
      language: 'en',
      response_language: 'en',
    },
    writes,
  )

  render(
    <AppShellProvider>
      <LanguageProbe />
    </AppShellProvider>
  )

  await waitFor(() =>
    expect(screen.getByTestId('language')).toHaveAttribute('data-ready', 'true'),
  )
  expect(screen.getByTestId('language')).toHaveTextContent('zh')
  expect(writes).toHaveLength(0)
  expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBeNull()
  expect(localStorage.getItem(RESPONSE_LANGUAGE_STORAGE_KEY)).toBeNull()
})

it('does not rewrite a configured account choice', async () => {
  setBrowserLanguages(['zh-CN'])
  const writes: Array<Record<string, unknown>> = []
  mockUiSettings(
    {
      authenticated: true,
      language_configured: true,
      language: 'en',
      response_language: 'ja',
    },
    writes,
  )

  render(
    <AppShellProvider>
      <LanguageProbe />
    </AppShellProvider>
  )

  await waitFor(() =>
    expect(screen.getByTestId('language')).toHaveAttribute('data-ready', 'true'),
  )
  expect(screen.getByTestId('language')).toHaveTextContent('en')
  expect(writes).toHaveLength(0)
  expect(localStorage.getItem(RESPONSE_LANGUAGE_STORAGE_KEY)).toBe('ja')
})

it("does not show the previous account's cached language while a switch loads", async () => {
  localStorage.setItem(LANGUAGE_STORAGE_KEY, 'ja')
  localStorage.setItem(RESPONSE_LANGUAGE_STORAGE_KEY, 'ja')
  setBrowserLanguages(['zh-CN'])
  let calls = 0
  vi.mocked(apiFetch).mockImplementation(async () => {
    calls += 1
    if (calls === 1) {
      return {
        ok: true,
        json: async () => ({
          authenticated: true,
          language_configured: true,
          language: 'ja',
          response_language: 'ja',
        }),
      } as Response
    }
    // The next account's bootstrap never resolves: the placeholder must not
    // come from the previous account's local cache.
    return new Promise<Response>(() => undefined)
  })

  render(
    <AppShellProvider>
      <LanguageProbe />
    </AppShellProvider>
  )

  await waitFor(() => {
    expect(screen.getByTestId('language')).toHaveTextContent('ja')
  })

  act(() =>
    updateRecoveryPrincipal({
      enabled: true,
      authenticated: true,
      user_id: 'next-account',
    }),
  )

  await waitFor(() => {
    expect(screen.getByTestId('language')).toHaveTextContent('zh')
  })
})

it('does not abort a slow /api/settings/ui fetch after 1.5s and adopts the late server response', async () => {
  vi.useFakeTimers()
  try {
    setBrowserLanguages(['en-US'])
    let resolveUi!: (value: Response) => void
    let capturedSignal: AbortSignal | undefined
    vi.mocked(apiFetch).mockImplementation(async (_url, init) => {
      capturedSignal = init?.signal ?? undefined
      return await new Promise<Response>((resolve) => {
        resolveUi = resolve
      })
    })

    render(
      <AppShellProvider>
        <LanguageProbe />
      </AppShellProvider>
    )

    // Unblock first-paint languageReady at 1500ms without aborting the in-flight request.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500)
    })
    expect(screen.getByTestId('language')).toHaveAttribute('data-ready', 'true')
    expect(capturedSignal?.aborted).toBe(false)

    await act(async () => {
      resolveUi({
        ok: true,
        json: async () => ({
          authenticated: true,
          language_configured: true,
          language: 'zh',
          response_language: 'zh',
        }),
      } as Response)
      await Promise.resolve()
    })

    expect(screen.getByTestId('language')).toHaveTextContent('zh')
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe('zh')
    expect(localStorage.getItem(RESPONSE_LANGUAGE_STORAGE_KEY)).toBe('zh')
  } finally {
    vi.useRealTimers()
  }
})

describe('locale mapping shared with the backend Accept-Language fallback', () => {
  it.each([
    ['zh-CN', 'zh', 'zh'],
    ['zh-Hans-CN', 'zh', 'zh'],
    ['zh-TW', 'zh', 'zh'],
    ['zh-Hant-HK', 'zh', 'zh'],
    ['en-US', 'en', 'en'],
    ['ja-JP', 'ja', 'ja'],
  ])('maps %s to %s / %s', (locale, language, responseLanguage) => {
    expect(preferredLanguagesForLocale(locale)).toEqual({
      language,
      responseLanguage,
    })
  })

  it('returns null for a locale without a shipped bundle', () => {
    expect(preferredLanguagesForLocale('ko-KR')).toBeNull()
    expect(preferredLanguagesForLocale('')).toBeNull()
  })

  it('takes the first supported entry from navigator.languages', () => {
    expect(
      preferredLanguagesFromLocales(['ko-KR', 'ja-JP', 'en-US']),
    ).toEqual({
      language: 'ja',
      responseLanguage: 'ja',
    })
    expect(preferredLanguagesFromLocales(['ko-KR', 'es-ES'])).toEqual({
      language: 'en',
      responseLanguage: 'en',
    })
  })

  it('keeps the historical English default when there is no locale signal', () => {
    expect(preferredLanguagesFromLocales([])).toEqual({
      language: 'en',
      responseLanguage: 'en',
    })
    expect(preferredLanguagesFromLocales(undefined)).toEqual({
      language: 'en',
      responseLanguage: 'en',
    })
  })
})
