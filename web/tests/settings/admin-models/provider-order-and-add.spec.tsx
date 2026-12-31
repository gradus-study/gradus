// MIT-licensed project file (not derived from DeepTutor sources).
// The order of the provider choices, and adding a provider.

import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { AdminProvidersWorkspace } from '@/components/settings/admin/AdminProvidersWorkspace'
import {
  orderProviderChoices,
  providerChoiceAutoServices,
} from '@/features/settings/admin/provider-admin'
import {
  adminTest,
  renderAdmin,
  saveThroughStore,
  resetAdminTest,
} from '@/tests/helpers/admin-model-settings'

vi.mock('next/navigation', async importOriginal => ({
  ...(await importOriginal<typeof import('next/navigation')>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))
vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (s: string, args?: Record<string, unknown>) =>
      s.replace(/{{(\w+)}}/g, (_, name) => String(args?.[name] ?? name)),
    i18n: { resolvedLanguage: 'en', language: 'en' },
  }),
}))
vi.mock('@/features/knowledge/api/engines', async importOriginal => ({
  ...(await importOriginal<object>()),
  getEmbeddingUsage: () => Promise.resolve([]),
}))

beforeEach(resetAdminTest)
it('pins the common providers at the head in the approved order', () => {
  expect(
    orderProviderChoices([
      { value: 'openai', label: 'OpenAI' },
      { value: 'custom', label: 'Custom' },
      { value: 'openrouter', label: 'OpenRouter' },
      { value: 'aliyun', label: 'Alibaba Cloud' },
      { value: 'deepseek', label: 'DeepSeek' },
      { value: 'dashscope', label: 'DashScope' },
    ]).map(choice => choice.value)
  ).toEqual(['deepseek', 'dashscope', 'aliyun', 'openrouter', 'custom', 'openai'])
})

it('starts a custom connection automatic on language models only', () => {
  expect(
    providerChoiceAutoServices({
      value: 'custom',
      services: ['llm', 'embedding', 'tts', 'stt'],
    })
  ).toEqual(['llm'])
  expect(
    providerChoiceAutoServices({
      value: 'openai',
      services: ['llm', 'embedding', 'tts'],
    })
  ).toEqual(['llm', 'embedding', 'tts'])
})

it('adds a provider through a two-step dialog and saves the connection once', async () => {
  await renderAdmin(<AdminProvidersWorkspace />)

  fireEvent.click(screen.getByRole('button', { name: 'Add provider' }))
  const dialog = screen.getByRole('dialog')
  expect(within(dialog).getByRole('heading', { name: 'Add provider' })).toBeTruthy()
  // A single dialog with a single-column list, not a page of vendor cards.
  expect(within(dialog).getAllByRole('listitem')).toHaveLength(2)
  expect(within(dialog).queryByLabelText('Address')).toBeNull()

  // The common vendors sit at the head, in the approved order.
  expect(
    within(dialog)
      .getAllByRole('button')
      .filter(button => button.textContent === 'DeepSeek' || button.textContent === 'Custom')
      .map(button => button.textContent)
  ).toEqual(['DeepSeek', 'Custom'])

  fireEvent.click(within(dialog).getByRole('button', { name: 'DeepSeek' }))
  expect(within(dialog).getByLabelText('Address')).toBeTruthy()
  expect(within(dialog).getByLabelText('API key')).toBeTruthy()
  fireEvent.change(within(dialog).getByLabelText('Address'), {
    target: { value: 'https://api.deepseek.com/v1' },
  })
  fireEvent.change(within(dialog).getByLabelText('API key'), {
    target: { value: 'sk-test' },
  })
  fireEvent.click(within(dialog).getByRole('button', { name: 'Finish' }))

  await waitFor(() => expect(adminTest.registry).toHaveBeenCalledTimes(1))
  expect(adminTest.registry).toHaveBeenCalledWith({
    kind: 'provider',
    ref: { connection_id: expect.stringMatching(/^conn-/) },
    fields: {
      name: 'DeepSeek',
      provider: 'deepseek',
      base_url: 'https://api.deepseek.com/v1',
      api_key: 'sk-test',
      api_format: 'auto',
      source_service: 'llm',
    },
  })
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
})

it('saves a custom provider under the name the admin types', async () => {
  await renderAdmin(<AdminProvidersWorkspace />)

  fireEvent.click(screen.getByRole('button', { name: 'Add provider' }))
  const dialog = screen.getByRole('dialog')
  fireEvent.click(within(dialog).getByRole('button', { name: 'Custom' }))
  fireEvent.change(within(dialog).getByLabelText('Name'), {
    target: { value: 'Campus gateway' },
  })
  fireEvent.change(within(dialog).getByLabelText('Address'), {
    target: { value: 'https://gateway.example/v1' },
  })
  fireEvent.change(within(dialog).getByLabelText('API key'), {
    target: { value: 'sk-test' },
  })
  fireEvent.click(within(dialog).getByRole('button', { name: 'Finish' }))

  await waitFor(() => expect(adminTest.registry).toHaveBeenCalledTimes(1))
  expect(adminTest.registry.mock.calls[0][0].fields).toMatchObject({
    name: 'Campus gateway',
    provider: 'custom',
    base_url: 'https://gateway.example/v1',
  })
})

it('keeps the advanced panel collapsed and saves service overrides immediately including restore auto', async () => {
  saveThroughStore()
  await renderAdmin(<AdminProvidersWorkspace />)

  fireEvent.click(screen.getByRole('button', { name: /^DeepSeek/ }))
  const summary = screen.getByText('Advanced')
  const details = summary.closest('details') as HTMLDetailsElement
  expect(details.open).toBe(false)

  fireEvent.click(summary)
  expect(details.open).toBe(true)
  expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Apply changes' })).toBeNull()

  const services = screen.getByRole('group', { name: 'Service type' })
  expect(within(services).getByRole('button', { name: 'Language models' })).toHaveAttribute(
    'aria-pressed',
    'true'
  )
  expect(within(services).getByRole('button', { name: 'Embedding models' })).toHaveAttribute(
    'aria-pressed',
    'true'
  )
  expect(within(services).getByRole('button', { name: 'Text-to-Speech' })).toHaveAttribute(
    'aria-pressed',
    'false'
  )
  expect(screen.getByText('Detected from built-in adapters')).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Restore auto' })).toBeNull()

  fireEvent.click(within(services).getByRole('button', { name: 'Text-to-Speech' }))
  await waitFor(() => expect(adminTest.registry).toHaveBeenCalledTimes(1))
  await waitFor(() =>
    expect(within(services).getByRole('button', { name: 'Text-to-Speech' })).toHaveAttribute(
      'aria-pressed',
      'true'
    )
  )
  expect(screen.getByText(/Manually configured/)).toBeTruthy()

  fireEvent.click(screen.getByRole('button', { name: 'Restore auto' }))
  await waitFor(() => expect(adminTest.registry).toHaveBeenCalledTimes(2))
  expect(await screen.findByText('Detected from built-in adapters')).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Restore auto' })).toBeNull()
  expect(within(services).getByRole('button', { name: 'Text-to-Speech' })).toHaveAttribute(
    'aria-pressed',
    'false'
  )
})

it('preselects adapter services in the add dialog and defaults custom to automatic', async () => {
  await renderAdmin(<AdminProvidersWorkspace />)

  fireEvent.click(screen.getByRole('button', { name: 'Add provider' }))
  const dialog = screen.getByRole('dialog')
  fireEvent.click(within(dialog).getByRole('button', { name: 'DeepSeek' }))

  const summary = within(dialog).getByText('Advanced')
  const details = summary.closest('details') as HTMLDetailsElement
  expect(details.open).toBe(false)
  fireEvent.click(summary)

  const services = within(dialog).getByRole('group', { name: 'Service type' })
  expect(within(services).getByRole('button', { name: 'Language models' })).toHaveAttribute(
    'aria-pressed',
    'true'
  )
  expect(within(services).getByRole('button', { name: 'Embedding models' })).toHaveAttribute(
    'aria-pressed',
    'true'
  )
  expect(within(services).getByRole('button', { name: 'Text-to-Speech' })).toHaveAttribute(
    'aria-pressed',
    'false'
  )
  expect(within(dialog).getByText('Detected from built-in adapters')).toBeTruthy()

  fireEvent.click(within(dialog).getByRole('button', { name: 'Back' }))
  fireEvent.click(within(dialog).getByRole('button', { name: 'Custom' }))
  fireEvent.click(within(dialog).getByText('Advanced'))
  expect(within(dialog).getByText('Detected from built-in adapters')).toBeTruthy()
  expect(within(dialog).queryByRole('button', { name: 'Restore auto' })).toBeNull()
})

it('saves manual protocol and service overrides with a new provider', async () => {
  await renderAdmin(<AdminProvidersWorkspace />)

  fireEvent.click(screen.getByRole('button', { name: 'Add provider' }))
  const dialog = screen.getByRole('dialog')
  fireEvent.click(within(dialog).getByRole('button', { name: 'DeepSeek' }))
  fireEvent.change(within(dialog).getByLabelText('Address'), {
    target: { value: 'https://api.deepseek.com/v1' },
  })
  fireEvent.change(within(dialog).getByLabelText('API key'), {
    target: { value: 'sk-test' },
  })

  fireEvent.click(within(dialog).getByText('Advanced'))
  fireEvent.change(within(dialog).getByLabelText('Interface protocol'), {
    target: { value: 'openai_chat' },
  })
  const services = within(dialog).getByRole('group', { name: 'Service type' })
  fireEvent.click(within(services).getByRole('button', { name: 'Text-to-Speech' }))
  fireEvent.click(within(dialog).getByRole('button', { name: 'Finish' }))

  await waitFor(() => expect(adminTest.registry).toHaveBeenCalledTimes(1))
  expect(adminTest.registry).toHaveBeenCalledWith({
    kind: 'provider',
    ref: { connection_id: expect.stringMatching(/^conn-/) },
    fields: {
      name: 'DeepSeek',
      provider: 'deepseek',
      base_url: 'https://api.deepseek.com/v1',
      api_key: 'sk-test',
      api_format: 'openai_chat',
      source_service: 'llm',
      service_overrides: {
        llm: { enabled: true, binding: 'deepseek' },
        embedding: { enabled: true, binding: 'deepseek' },
        tts: { enabled: true, binding: 'custom' },
        stt: { enabled: false, binding: 'custom' },
        search: { enabled: false, binding: 'deepseek' },
      },
    },
  })
})

it('keeps the add-provider dialog open and explains a refused save', async () => {
  adminTest.registry.mockResolvedValue({ ok: false, message: 'Key rejected' })
  await renderAdmin(<AdminProvidersWorkspace />)

  fireEvent.click(screen.getByRole('button', { name: 'Add provider' }))
  const dialog = screen.getByRole('dialog')
  fireEvent.click(within(dialog).getByRole('button', { name: 'DeepSeek' }))
  fireEvent.change(within(dialog).getByLabelText('API key'), {
    target: { value: 'sk-wrong' },
  })
  fireEvent.click(within(dialog).getByRole('button', { name: 'Finish' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('Key rejected')
  expect(screen.getByRole('dialog')).toBeTruthy()
})
