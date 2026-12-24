// Modified by the Gradus project, 2026.
// Cover the available learning surfaces and navigation.
import React from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { LearningWays } from '@/components/learning/LearningWays'
import { LearningDashboard } from '@/components/learning/LearningDashboard'
import { ClassicLearningDashboard } from '@/features/ui-layout/classic/ClassicLearningDashboard'
import { LEARNING_SURFACES, learningSurface } from '@/components/learning/surfaces'
import type { LearningKind } from '@/lib/learning-dashboard'

vi.mock('next/navigation', () => ({ usePathname: () => '/learning', useRouter: () => ({ push: vi.fn() }), useSearchParams: () => new URLSearchParams() }))

const mock = vi.hoisted(() => ({
  topics: vi.fn(),
}))
vi.mock('@/lib/learning-api', () => ({ fetchMasteryTopics: mock.topics }))
vi.mock('@/lib/api', () => ({
  apiUrl: (url: string) => url,
  apiFetch: vi.fn(async () => {
    const mastery = await mock.topics()
    return { ok: true, json: async () => ({ sources: { mastery, practice: [] }, failed: [] }) }
  }),
}))
vi.mock('@/hooks/useChatWorkspaces', () => ({ useChatWorkspaces: () => ({
  workspaces: [{ workspace_id: 'ws_a', display_name: 'Physics', kind: 'workspace', status: 'ready' }], error: ''
}) }))
/**
 * The card-to-panel morph is framer-motion's to render, and its exit animation
 * never settles under jsdom — the panel would stay mounted for good. What a
 * test can hold is the behaviour around the morph, so motion elements stand in
 * as plain ones here and `AnimatePresence` mounts and unmounts at once.
 */
vi.mock('framer-motion', async () => {
  const { createElement } = await import('react')
  const strip = (props: Record<string, unknown>) => {
    const plain: Record<string, unknown> = {}
    const motionOnly = new Set([
      'layoutId',
      'layout',
      'initial',
      'animate',
      'exit',
      'transition',
      'variants',
      'whileHover',
      'whileTap',
      'layoutRoot',
    ])
    for (const [name, value] of Object.entries(props))
      if (!motionOnly.has(name)) plain[name] = value
    return plain
  }
  const cache: Record<string, unknown> = {}
  // Both names, one proxy: the app renders inside a strict `LazyMotion`, so its
  // components import `m` rather than `motion` (#1549). A mock that exports only
  // `motion` fails the import itself, which is a mock gap, not a real crash.
  const motion = new Proxy(cache, {
    get: (store, tag: string) =>
      (store[tag] ??= (props: Record<string, unknown>) => createElement(tag, strip(props))),
  })
  return {
    motion,
    m: motion,
    AnimatePresence: ({ children }: { children?: unknown }) => children,
    useReducedMotion: () => false,
  }
})
const t = (key: string) =>
  ({
    Home: '主页',
    Settings: '设置',
    Memory: '记忆',
    'Mastery Path': 'Course',
  })[key] || key
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t, i18n: { language: 'en' } }) }))

// Card titles are translation keys, so anchor the accessible-name matcher.
const named = (label: string) => new RegExp(`^${label}\\b`)

beforeEach(() => {
  vi.clearAllMocks()
  mock.topics.mockResolvedValue([])
})

it('shows an error when the learning index fails, and retry clears it', async () => {
  mock.topics.mockRejectedValueOnce(new Error('offline'))
  render(<LearningDashboard />)
  expect(await screen.findByRole('alert')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
  await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
})

it.each([
  ['mastery', 'Mastery Path'],
  ['practice', 'Practice'],
] satisfies [LearningKind, string][])('resolves a surface for %s activity', (kind, title) => {
  const surface = learningSurface(kind)
  expect(surface.title).toBe(title)
})

it('exposes the active learning surfaces', () => {
  expect(LEARNING_SURFACES.map(surface => surface.kind)).toEqual(['mastery', 'practice'])
})





it.each([
  ['modern', LearningDashboard],
  ['classic', ClassicLearningDashboard],
])('describes available learning activities in the empty %s dashboard', async (_layout, Dashboard) => {
  render(<Dashboard />)
  expect(await screen.findByText('Explore a topic, or open a collection.')).toBeInTheDocument()
})

it('a way introduces itself before it commits you, and hands focus back', async () => {
  render(<LearningWays />)
  const card = await screen.findByRole('button', { name: named('Course') })
  fireEvent.click(card)
  const panel = await screen.findByRole('dialog')
  expect(panel).toHaveTextContent('You and the tutor settle the outline together')
  expect(screen.getByRole('link', { name: 'Start' })).toHaveAttribute('href', '/learning/mastery')
  fireEvent.click(screen.getByRole('button', { name: 'Go back' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(card).toHaveFocus()
})



it('contains focus and restores background interaction on Escape', async () => {
  const { container } = render(<LearningWays />)
  const card = await screen.findByRole('button', { name: named('Course') })
  fireEvent.click(card)
  const panel = screen.getByRole('dialog')
  expect(panel).toHaveFocus()
  expect(container.inert).toBe(true)
  expect(document.body.style.overflow).toBe('hidden')
  fireEvent.keyDown(panel, { key: 'Tab', shiftKey: true })
  const start = screen.getByRole('link', { name: 'Start' })
  expect(start).toHaveFocus()
  fireEvent.keyDown(start, { key: 'Tab' })
  expect(screen.getByRole('button', { name: 'Close' })).toHaveFocus()
  fireEvent.keyDown(panel, { key: 'Escape' })
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(container.inert).not.toBe(true)
  expect(document.body.style.overflow).not.toBe('hidden')
  expect(card).toHaveFocus()
})

it('opens the complete course library without assigning a workspace', async () => {
  render(<LearningWays />)
  fireEvent.click(await screen.findByRole('button', { name: named('Course') }))
  expect(screen.queryByRole('button', { name: 'Workspace' })).toBeNull()
  expect(screen.getByRole('link', { name: 'Start' })).toHaveAttribute('href', '/learning/mastery')
})
