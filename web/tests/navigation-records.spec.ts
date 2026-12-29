// Modified by the Gradus project, 2026.
import { expect, it } from 'vitest'
import { allLearningActivity, type LearningSources } from '@/lib/learning-dashboard'
import { categoryForPath, isNavigationTargetActive } from '@/lib/navigation'

it('keeps old feature URLs in their new categories', () => {
  for (const path of ['/chat/old-session', '/co-writer/old-document', '/kanban', '/notebooks/old-notebook'])
    expect(categoryForPath(path)).toBe('home')
  expect(categoryForPath('/learning/books/old-book')).toBe('learning')
  for (const path of ['/space', '/space/chat-history', '/knowledge-bases/old-kb'])
    expect(categoryForPath(path)).toBe('resources')
  // The account's own places, the same in every workspace.
  for (const path of ['/personalization', '/agents', '/space/mcp', '/space/skills', '/space/personas'])
    expect(categoryForPath(path)).toBe('personalization')
})
