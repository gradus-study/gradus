// MIT-licensed project file (not derived from DeepTutor sources).
import { describe, expect, it } from 'vitest'
import { CitationResolver } from '@/core/answer/citation-targets'
import type { StreamEvent } from '@/core/turn/protocol'

describe('presentation source numbering', () => {
  const events: StreamEvent[] = [
    {
      type: 'sources',
      stage: 'responding',
      timestamp: 0,
      source: 'tm_mastery',
      content: '',
      metadata: {
        sources: [
          { n: 4, type: 'web', url: 'https://example.invalid/four' },
          { type: 'web', url: 'https://example.invalid/unnumbered' },
          {
            n: 1,
            type: 'rag',
            kb_name: 'synthetic',
            document_id: 'doc-synthetic-book',
            file_name: 'synthetic-book.pdf',
            page: 12,
            chunk_ids: ['synthetic-chunk'],
          },
        ],
      },
    },
  ]

  it('uses explicit n regardless of row order, ignoring unnumbered sources', () => {
    const citations = CitationResolver.fromEvents(events, { explicitNumbersOnly: true })
    expect(citations.resolve('4')).toEqual({ kind: 'web', href: 'https://example.invalid/four' })
    expect(citations.resolve('2')).toBeNull()
    const book = citations.resolve('1')
    expect(book?.kind).toBe('book')
    if (book?.kind === 'book') {
      expect(book.target.pageId).toBe('12')
      expect(book.target).not.toHaveProperty('chunk_ids')
    }
  })

  it('does not change the ordinary-chat resolver default', () => {
    expect(CitationResolver.fromEvents(events).resolve('2')).toEqual({
      kind: 'web',
      href: 'https://example.invalid/unnumbered',
    })
  })

  it('resolves sources that arrive after the content', () => {
    expect(CitationResolver.fromEvents([], { explicitNumbersOnly: true }).resolve('4')).toBeNull()
    expect(
      CitationResolver.fromEvents(events, { explicitNumbersOnly: true }).resolve('4')
    ).not.toBeNull()
  })
})
