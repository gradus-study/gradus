// Modified by the Gradus project, 2026.
import React from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import UsageSettingsSection from '@/features/settings/sections/UsageSettingsSection'
import UsageActivity from '@/features/settings/components/UsageActivity'
import { activityCalendar, usageYear, type UsageStatistics } from '@/lib/usage-statistics'
import { jsonResponse, stubFetch } from './helpers/boundary'
const mocks = vi.hoisted(() => ({ push: vi.fn(), search: 'year=2024' }))
vi.mock('next/navigation', () => ({ useRouter: () => ({push: mocks.push}), useSearchParams: () => new URLSearchParams(mocks.search) }))
vi.mock('react-i18next', () => ({useTranslation: () => ({t: (key: string, vars?: Record<string, unknown>) => key.replace(/{{(.*?)}}/g, (_, k) => String(vars?.[k] ?? k)), i18n: {language: 'en'}})}))
const day = {date: '2024-02-29', turns: 3, total_calls: 5, total_tokens: 200, tracked_turns: 3}
const totals = {total_tokens: 200, prompt_tokens: 180, completion_tokens: 20, total_calls: 5, cache_read_input_tokens: 90, cache_creation_input_tokens: 0, cache_input_tokens: 180, cache_reported_calls: 5, cache_hit_rate: .5, ttft_seconds: 1.2, tokens_per_second: 40, duration_seconds: 8, estimated_calls: 0}
const data: UsageStatistics = {year: 2024, timezone: 'UTC', totals, days: activityCalendar([day], 2024).dates, models: [{...totals, provider: 'zhipu', model: 'glm-test'}], active_days: 1, sessions: 1, turns: 3, tracked_turns: 3, updated_at: 1709164800}
/** The server's answers to the usage requests, in order; the last one repeats. */
let answers: Array<() => Response | Promise<Response>>
let asked: string[]
beforeEach(() => {
  mocks.search = 'year=2024'
  mocks.push.mockReset()
  answers = []
  asked = []
  stubFetch(request => {
    if (request.pathname !== '/api/settings/usage') return undefined
    asked.push(request.searchParams.get('year') ?? '')
    return (answers.length > 1 ? answers.shift()! : answers[0])()
  })
})
afterEach(() => vi.unstubAllGlobals())
const answer = (body: unknown) => () => jsonResponse(body)
it('builds a Monday-first leap-year calendar without losing days', () => {
  const calendar = activityCalendar([day], 2024)
  expect(calendar.offset).toBe(0)
  expect(calendar.dates).toHaveLength(366)
  expect(calendar.weeks.flat().filter(Boolean)).toHaveLength(366)
  expect(calendar.dates.find(value => value.date === '2024-02-29')?.turns).toBe(3)
  expect(usageYear('nonsense', 2026)).toBe(2026)
  expect(usageYear('2027', 2026)).toBe(2026)
})
it('supports day selection and keyboard movement across weeks', async () => {
  render(<UsageActivity days={data.days} year={2024} activeDays={1} turns={3} />)
  const leap = screen.getByRole('button', {name: /2024-02-29 · 3 activities/})
  fireEvent.click(leap)
  expect(leap).toHaveAttribute('aria-pressed', 'true')
  fireEvent.keyDown(leap, {key: 'ArrowRight'})
  expect(screen.getByRole('button', {name: /2024-03-07/})).toHaveFocus()
  // Keyboard focus shows the day's hint, whose layer loads lazily.
  await waitFor(() =>
    expect(document.querySelector('[role="tooltip"][data-side]')).toHaveTextContent(/2024-03-07/),
  )
})
it('loads yearly totals and persists navigation in the URL', async () => {
  answers = [answer(data)]
  render(<UsageSettingsSection />)
  expect(await screen.findByText('glm-test')).toBeVisible()
  expect(screen.getAllByText('50.0%')).toHaveLength(2)
  fireEvent.click(screen.getByRole('button', {name: 'Previous year'}))
  expect(mocks.push).toHaveBeenCalledWith('/settings/usage?year=2023', {scroll: false})
})
it('shows errors and retries instead of presenting failure as zero usage', async () => {
  answers = [() => jsonResponse({detail: 'Usage store offline'}, 503), answer(data)]
  render(<UsageSettingsSection />)
  expect(await screen.findByRole('alert')).toHaveTextContent('Unable to load usage statistics.')
  expect(screen.getByRole('alert')).toHaveTextContent('Usage store offline')
  expect(screen.queryByText('No recorded model usage for this year.')).toBeNull()
  fireEvent.click(screen.getByRole('button', {name: 'Retry'}))
  expect(await screen.findByText('glm-test')).toBeVisible()
})
it('discards a late response after the requested year changes', async () => {
  let resolveLate!: (response: Response) => void
  answers = [() => new Promise(resolve => {resolveLate = resolve}), answer({...data, year: 2023, models: []})]
  const view = render(<UsageSettingsSection />)
  mocks.search = 'year=2023'
  view.rerender(<UsageSettingsSection />)
  expect(await screen.findByText('No recorded model usage for this year.')).toBeVisible()
  expect(asked).toEqual(['2024', '2023'])
  // The late answer arrives and is read; the page keeps the year it asked for last.
  const lateResponse = new Response(JSON.stringify(data), {headers: {'Content-Type': 'application/json'}})
  const lateText = vi.spyOn(lateResponse, 'text')
  await act(async () => {
    resolveLate(lateResponse)
  })
  await waitFor(() => expect(lateText).toHaveBeenCalledOnce())
  expect(screen.queryByText('glm-test')).toBeNull()
  expect(screen.getByText('No recorded model usage for this year.')).toBeVisible()
})

it('shows recovered model rows and retains unrecoverable history outside the model table', async () => {
  answers = [answer({
    ...data,
    models: [...data.models, {...totals, model: '', provider: ''}],
  })]
  render(<UsageSettingsSection />)
  expect(await screen.findByText('glm-test')).toBeVisible()
  expect(screen.queryByText('Model not recorded')).toBeNull()
  expect(screen.getByText('Historical usage without recoverable model details')).toBeVisible()
  expect(screen.getByText('200 tokens')).toBeVisible()
})
