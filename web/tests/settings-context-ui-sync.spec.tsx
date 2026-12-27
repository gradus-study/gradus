import { act, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AppShellProvider } from '@/context/AppShellContext'
import RichCodeBlock from '@/components/common/RichCodeBlock'
import { SettingsProvider } from '@/features/settings/store/SettingsStore'
import { initI18n } from '@/i18n/init'
import { jsonResponse, stubFetch } from '@/tests/helpers/boundary'

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => '/settings/appearance',
}))

initI18n('en')

describe('SettingsProvider code-block hydration', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    localStorage.clear()
  })

  it('updates code-block color, wrapping and line numbers when settings load', async () => {
    let load!: (response: Response) => void
    const settings = new Promise<Response>(resolve => {
      load = resolve
    })
    stubFetch(request => {
      if (request.pathname === '/api/settings') {
        return settings
      }
      return jsonResponse({})
    })

    const { container } = render(
      <AppShellProvider>
        <SettingsProvider>
          <RichCodeBlock raw={'first line\nsecond line'} lang="text" />
        </SettingsProvider>
      </AppShellProvider>
    )
    expect(screen.getByText(/first line/)).toBeVisible()
    expect(container.querySelector('pre')).toHaveStyle({ whiteSpace: 'pre' })
    expect(container.querySelector('.linenumber')).toBeNull()
    await act(async () => {
      load(
        jsonResponse({
          ui: {
            content_font_scale: 100,
            content_line_spacing: 'normal',
            theme: 'light',
            language: 'en',
            response_language: 'en',
            code_block_theme: 'dracula',
            code_block_show_line_numbers: true,
            code_block_wrap_long_lines: true,
          },
        })
      )
    })
    await waitFor(() => {
      expect(container.querySelector('.md-code-block')).toHaveStyle({
        backgroundColor: 'rgb(40, 42, 54)',
      })
      expect(container.querySelector('pre')).toHaveStyle({
        whiteSpace: 'pre-wrap',
        overflowX: 'hidden',
      })
      expect([...container.querySelectorAll('.linenumber')].map(line => line.textContent)).toEqual([
        '1',
        '2',
      ])
    })
  })
})
