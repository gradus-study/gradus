// MIT-licensed project file (not derived from DeepTutor sources).
import { act, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { ClassicLearningDashboard } from '@/features/ui-layout/classic/ClassicLearningDashboard'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'en' } }) }))
vi.mock('next/navigation', () => ({
  usePathname: () => '/learning',
  useRouter: () => ({ push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}))
vi.mock('@/lib/api', () => ({
  apiUrl: (url: string) => url,
  apiFetch: vi.fn(async () => ({ ok: false, json: async () => ({}) })),
}))
vi.mock('@/components/learning/LearningWays', () => ({ LearningWays: () => null }))

it('links the classic learning dashboard to a new learning conversation', async () => {
  await act(async () => {
    render(<ClassicLearningDashboard />)
  })
  expect(screen.getByRole('link', { name: 'New learning conversation' })).toHaveAttribute(
    'href',
    // The chat page in learning mode.
    '/chat?mode=learning'
  )
})
