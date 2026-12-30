// Modified by the Gradus project, 2026.
import { expect, it } from 'vitest'
import { categoryForPath, isNavigationTargetActive } from '@/lib/navigation'

it('keeps old feature URLs in their new categories', () => {
  for (const path of ['/chat/old-session', '/co-writer/old-document', '/notebooks/old-notebook'])
    expect(categoryForPath(path)).toBe('home')
  expect(categoryForPath('/learning/books/old-book')).toBe('learning')
  for (const path of ['/space', '/space/chat-history', '/knowledge-bases/old-kb'])
    expect(categoryForPath(path)).toBe('resources')
  // The account's own places, the same in every workspace.
  for (const path of [
    '/personalization',
    '/agents',
    '/space/mcp',
    '/space/skills',
    '/space/personas',
  ])
    expect(categoryForPath(path)).toBe('personalization')
})

it('matches nested navigation paths only when every target query value matches', () => {
  const target = '/space/skills?tab=library&source=user'
  expect(
    isNavigationTargetActive(
      target,
      '/space/skills/example',
      new URLSearchParams('tab=library&source=user&sort=name')
    )
  ).toBe(true)
  expect(
    isNavigationTargetActive(
      target,
      '/space/skills',
      new URLSearchParams('tab=library&source=builtin')
    )
  ).toBe(false)
  expect(
    isNavigationTargetActive(target, '/space/skills', new URLSearchParams('tab=library'))
  ).toBe(false)
  expect(
    isNavigationTargetActive(
      target,
      '/space/skills-other',
      new URLSearchParams('tab=library&source=user')
    )
  ).toBe(false)
})
