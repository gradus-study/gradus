// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { initI18n } from '@/i18n/init'
import { ProviderAdvancedFields } from '@/features/settings/admin/ProviderAdvancedFields'
import { AdminProvidersWorkspace } from '@/components/settings/admin/AdminProvidersWorkspace'
import { AppShellProvider } from '@/context/AppShellContext'
import { SettingsProvider, defaultCatalog } from '@/features/settings/store/SettingsStore'
import { jsonResponse, stubFetch } from '@/tests/helpers/boundary'

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => '/settings/llm',
}))

initI18n('en')
afterEach(() => vi.unstubAllGlobals())

describe('ProviderAdvancedFields API format selector', () => {
  it('filters protocol options to supplier-provided apiFormats and commits changes', () => {
    const onApiFormatChange = vi.fn()
    render(
      <ProviderAdvancedFields
        apiFormat="openai_chat"
        apiFormats={['openai_chat', 'openai_responses', 'anthropic']}
        onApiFormatChange={onApiFormatChange}
        overrides={{}}
        autoServices={['llm']}
        onOverridesChange={vi.fn()}
      />
    )

    const select = screen.getByLabelText('Interface protocol') as HTMLSelectElement
    const optionValues = [...select.options].map(option => option.value)
    expect(optionValues).toEqual(['openai_chat', 'openai_responses', 'anthropic'])

    fireEvent.change(select, { target: { value: 'openai_responses' } })
    expect(onApiFormatChange).toHaveBeenCalledWith('openai_responses')
  })
})

function serveProviderSettings() {
  const catalog = defaultCatalog()
  catalog.connections = [
    {
      id: 'connection-1',
      name: 'OpenAI',
      provider: 'openai',
      api_key: 'test-key',
      base_url: 'https://api.openai.com/v1',
      api_version: '',
      api_format: 'openai_chat',
    },
  ]
  const connection = catalog.connections[0]
  return stubFetch(request => {
    if (request.pathname === '/api/settings/apply/registry') {
      return jsonResponse({
        catalog: {
          ...catalog,
          connections: [{ ...connection, api_format: 'openai_responses' }],
        },
      })
    }
    if (request.pathname === '/api/settings') {
      return jsonResponse({
        ui: {
          content_font_scale: 100,
          content_line_spacing: 'normal',
          theme: 'light',
          language: 'en',
          response_language: 'en',
          code_block_theme: 'oneDark',
          code_block_show_line_numbers: false,
          code_block_wrap_long_lines: false,
        },
        catalog,
        providers: {
          llm: [
            {
              value: 'openai',
              label: 'OpenAI',
              api_formats: ['openai_chat', 'openai_responses'],
            },
          ],
          task: [],
          embedding: [],
          search: [],
          tts: [],
          stt: [],
        },
        connection_targets: [],
      })
    }
    return jsonResponse({})
  })
}

it('shows the API format supplied by the backend in the provider page', async () => {
  const fetcher = serveProviderSettings()
  render(
    <AppShellProvider>
      <SettingsProvider>
        <AdminProvidersWorkspace />
      </SettingsProvider>
    </AppShellProvider>
  )

  const provider = await screen.findByRole('region', { name: 'OpenAI' })
  fireEvent.click(within(provider).getByRole('button', { name: /OpenAI.*Key set/ }))
  fireEvent.click(screen.getByText('Advanced', { selector: 'summary' }))
  const select = await screen.findByLabelText('Interface protocol')
  expect(select).toBeVisible()
  await waitFor(() => expect(select).toHaveDisplayValue('OpenAI Chat Completions'))
  expect([...(select as HTMLSelectElement).options].map(option => option.value)).toEqual([
    'openai_chat',
    'openai_responses',
  ])
  await act(async () => {
    fireEvent.change(select, { target: { value: 'openai_responses' } })
  })
  expect(
    fetcher.calls.find(call => call.pathname === '/api/settings/apply/registry')?.json()
  ).toMatchObject({ kind: 'provider', fields: { api_format: 'openai_responses' } })
  await waitFor(() => expect(select).toHaveDisplayValue('OpenAI Responses'))
})
