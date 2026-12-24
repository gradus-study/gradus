// Modified by the Gradus project, 2026.
import { expect, it } from 'vitest'
import {
  favoriteAnswer,
  favoriteHeadings,
  favoriteKind,
  favoriteMedia,
  favoriteTranscript,
} from '@/lib/favorite-content'

it('keeps role-like headings inside code in the same conversation turn', () => {
  const turns = favoriteTranscript(
    '## User\nQuestion\n## Assistant\n```md\n## User\ncode\n```\nAnswer'
  )
  expect(turns).toHaveLength(2)
  expect(turns[1].content).toContain('## User\ncode')
  expect(turns[1].content).toContain('Answer')
})
it('uses capability-specific rendering even for favorites collected from chat', () => {
  expect(favoriteKind('deep_question')).toBe('question')
  expect(favoriteKind('chat', { capability: 'deep_question' })).toBe('question')
  expect(favoriteKind('chat', { source: 'chat', capability: 'deep_research' })).toBe('research')
  expect(favoriteKind('chat', { capability: 'deep_solve' })).toBe('solve')
  expect(favoriteKind('chat', { source: 'deep_solve' })).toBe('solve')
  expect(favoriteKind('chat', { capability: 'tm_mastery' })).toBe('guided_learning')
  expect(favoriteKind('chat', { source: 'tm_mastery' })).toBe('guided_learning')
  expect(favoriteKind('chat', { capability: 'mastery_path' })).toBe('guided_learning')
})
it('does not mistake code or similarly named headings for an answer', () => {
  expect(favoriteAnswer('# Question\n```md\n## Answer\n```')).toBeNull()
  expect(favoriteAnswer('# Question\n## Answering strategies\nThink first')).toBeNull()
  const source = '# Question\n2+2?\n## Answer\n**4**'
  const parts = favoriteAnswer(source)!
  expect(parts.question + parts.answer).toBe(source)
})
it('excludes fenced headings from article navigation', () => {
  expect(
    favoriteHeadings('# Intro\n```md\n## Not a heading\n```\n## Evidence ##\n### End')
  ).toEqual(['Intro', 'Evidence', 'End'])
})
it('only enables players for safe, direct media URLs', () => {
  expect(favoriteMedia({ video_url: 'javascript:alert(1)' })).toBeNull()
  expect(favoriteMedia({ video_url: '//evil.test/v.mp4' })).toBeNull()
  expect(favoriteMedia({ video_url: '/api/v.mp4?dt_workspace=' })).toEqual({
    kind: 'video',
    url: '/api/v.mp4?dt_workspace=',
  })
})
