// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { BookOpen } from 'lucide-react'
import { describe, expect } from 'vitest'
import ContextReferenceTree from '@/components/chat/home/ContextReferenceTree'
import { readerPageRoute } from '@/lib/learning-routes'
import { SynthReaderDataSource } from '@/lib/reader'
import { readerTest as it } from '../helpers/reader'
import { renderReader, setupReaderSurfaceHooks } from '../helpers/minimal-reader'

describe('reader surface', () => {
  setupReaderSurfaceHooks()

  it('jumps to a page chosen in the table of contents', async () => {
    // The drawer is the only contents surface now, and it starts closed. A
    // section click is a reading navigation like any other: the page column
    // moves to that page and the drawer marks its chapter as current.
    class CatalogReaderDataSource extends SynthReaderDataSource {
      async getTocCatalog() {
        return {
          chapters: [
            {
              id: 'synth-ch-2',
              title: '第二章　盐雾中的记录',
              startPage: 3,
              endPage: 4,
              sections: [
                { id: 'synth-s-3', title: '夜航记录', page: 3 },
                { id: 'synth-s-4', title: '铜锈与旧刻度', page: 4 },
              ],
            },
          ],
          truncated: false,
          pageCount: 5,
        }
      }
    }

    renderReader('synth-p-1', {
      dataSource: new CatalogReaderDataSource(),
      // Another test in this file stores the original-image view for this
      // learner and book; pin the reflowed body so the passage is text.
      mode: 'reflow',
    })
    await screen.findByRole('heading', { name: '涨潮之前' })

    fireEvent.click(screen.getByRole('button', { name: 'Table of contents' }))
    const nav = await screen.findByRole('navigation', {
      name: 'Table of contents',
    })
    // Only the chapter holding the reading position opens on its own; a
    // chapter the learner wants to jump elsewhere in unfolds on request.
    fireEvent.click(
      await within(nav).findByRole('button', {
        name: 'Show sections for 第二章　盐雾中的记录',
      })
    )
    fireEvent.click(await within(nav).findByRole('button', { name: '铜锈与旧刻度' }))

    expect(await screen.findByTitle('Page 4 of 5')).toBeInTheDocument()
    expect(within(nav).getByRole('button', { name: '第二章　盐雾中的记录' })).toHaveAttribute(
      'aria-current',
      'location'
    )
    expect(within(nav).getByRole('button', { name: '铜锈与旧刻度' })).toHaveAttribute(
      'aria-current',
      'page'
    )
  })

  it('builds a direct reader route and exposes the citation action', async () => {
    expect(readerPageRoute('book/1', 'page 2', { source: 'synth' })).toBe(
      '/learning/reader/book%2F1?page=page+2&source=synth'
    )
    render(
      <ContextReferenceTree
        direction="down"
        summaryNoun="references"
        items={[
          {
            key: 'book-1',
            icon: BookOpen,
            kind: 'Book',
            label: '1 chapters',
            action: {
              label: 'Open in reader',
              href: '/learning/reader/book-1?page=p1',
            },
          },
        ]}
      />
    )
    expect(screen.getByRole('link', { name: 'Open in reader' })).toHaveAttribute(
      'href',
      '/learning/reader/book-1?page=p1'
    )
  })

})
