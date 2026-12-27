// Modified by the Gradus project, 2026.
import React from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import DocumentParsingSettingsPage from '@/features/settings/sections/DocumentParsingSettingsSection'
import { ImageDescriptionModelSetting } from '@/features/settings/sections/ImageDescriptionModelSetting'

const mocks = vi.hoisted(() => ({ options: vi.fn(), fetch: vi.fn() }))
vi.mock('@/lib/llm-options', () => ({ listLLMOptions: () => mocks.options() }))
vi.mock('@/core/http/client', () => ({
  apiUrl: (value: string) => value,
  apiFetch: (...args: unknown[]) => mocks.fetch(...args),
}))
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }))

let currentImageModel: { profile_id: string; model_id: string } | null = null

beforeEach(() => {
  currentImageModel = null
  mocks.options.mockResolvedValue({
    options: [
      {
        profile_id: 'vision',
        model_id: 'image',
        profile_name: 'Pictures',
        model_name: 'Vision',
        supports_vision: true,
      },
      {
        profile_id: 'chat',
        model_id: 'text',
        profile_name: 'Chat',
        model_name: 'Text',
        supports_vision: false,
      },
    ],
  })
  mocks.fetch.mockImplementation(async (_url: string, init?: RequestInit) => {
    if (init?.method === 'PUT') {
      const body = JSON.parse(String(init.body)) as {
        image_description_model?: { profile_id: string; model_id: string } | null
      }
      if ('image_description_model' in body) {
        currentImageModel = body.image_description_model ?? null
      }
    }
    return {
      ok: true,
      json: async () => ({
        engine: 'text_only',
        image_description_model: currentImageModel,
        engines: { text_only: {} },
        available_engines: [],
        readiness: {},
      }),
    }
  })
})

it('lists vision models and immediately persists explicit IDs or null without changing the parser', async () => {
  render(<DocumentParsingSettingsPage />)
  await screen.findByRole('option', { name: 'Pictures / Vision' })
  expect(screen.queryByRole('option', { name: 'Chat / Text' })).toBeNull()

  fireEvent.change(screen.getByLabelText('Image description model'), {
    target: { value: '["vision","image"]' },
  })
  await waitFor(() =>
    expect(
      mocks.fetch.mock.calls.filter(([, init]) => (init as RequestInit | undefined)?.method === 'PUT'),
    ).toHaveLength(1),
  )
  const putCalls = () =>
    mocks.fetch.mock.calls.filter(([, init]) => (init as RequestInit | undefined)?.method === 'PUT')
  expect(JSON.parse(String((putCalls()[0][1] as RequestInit).body))).toEqual({
    image_description_model: { profile_id: 'vision', model_id: 'image' },
  })

  fireEvent.change(screen.getByLabelText('Image description model'), { target: { value: '' } })
  await waitFor(() => expect(putCalls()).toHaveLength(2))
  expect(JSON.parse(String((putCalls()[1][1] as RequestInit).body))).toEqual({
    image_description_model: null,
  })
})

it('keeps an unavailable saved selection visible instead of silently choosing the main model', async () => {
  render(
    <ImageDescriptionModelSetting
      value={{ profile_id: 'deleted', model_id: 'gone' }}
      disabled={false}
      onChange={vi.fn()}
    />
  )
  await screen.findByRole('option', { name: 'Pictures / Vision' })
  expect(screen.getByLabelText('Image description model')).toHaveValue('["deleted","gone"]')
  expect(screen.getByRole('option', { name: 'Selected model unavailable' })).toBeDisabled()
})

it('reports a model-list error while retaining the ability to reset', async () => {
  mocks.options.mockRejectedValue(new Error('unavailable'))
  const onChange = vi.fn()
  render(
    <ImageDescriptionModelSetting
      value={{ profile_id: 'saved', model_id: 'model' }}
      disabled={false}
      onChange={onChange}
    />
  )
  await screen.findByRole('alert')
  fireEvent.change(screen.getByLabelText('Image description model'), { target: { value: '' } })
  expect(onChange).toHaveBeenCalledWith(null)
})
