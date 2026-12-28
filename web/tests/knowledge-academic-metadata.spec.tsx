// MIT-licensed project file (not derived from DeepTutor sources).
import { createRef } from 'react'
import { act, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import {
  KnowledgeCatalog,
  LibraryPermissions,
} from '@/features/ui-layout/tm/knowledge/catalog-model'
import { KnowledgeBookDetail } from '@/features/ui-layout/tm/knowledge/KnowledgeBookDetail'
import { KnowledgeBookRow } from '@/features/ui-layout/tm/knowledge/KnowledgeBookRow'
import { KnowledgeSearchBar } from '@/features/ui-layout/tm/knowledge/KnowledgeSearchBar'
import { ensureLanguage, initI18n } from '@/i18n/init'
import { ACADEMIC_METADATA } from './fixtures/academic-metadata'
import { rawBook, rawCatalog, rawLibrary } from './knowledge-fixtures'

const api = vi.hoisted(() => ({ fetch: vi.fn() }))
vi.mock('@/core/http/client', () => ({
  apiFetch: api.fetch,
  apiUrl: (path: string) => path,
}))

describe('Knowledge academic metadata consumers', () => {
  it('localizes subject filters, rows and details through the shared academic-affairs store', async () => {
    api.fetch.mockImplementation(async (path: string) => {
      if (path === '/api/courses/metadata') {
        return { ok: true, json: async () => ACADEMIC_METADATA }
      }
      return { ok: false, status: 404 }
    })
    const i18n = initI18n('en')
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [rawBook({ discipline: 'math', title: 'Algebra' })],
        libraries: [rawLibrary({ book_count: 1 })],
        disciplines: [{ value: 'math', count: 1 }],
      }),
      { isAdmin: false }
    )
    render(
      <>
        <KnowledgeSearchBar
          search=""
          onSearchChange={vi.fn()}
          discipline={null}
          onDisciplineChange={vi.fn()}
          facets={[{ value: 'math', count: 1 }]}
          canUpload={false}
          onUpload={vi.fn()}
        />
        <ul>
          <KnowledgeBookRow
            row={catalog.rows({ allTab: true, etAlLabel: 'et al.' })[0]}
            onOpen={vi.fn()}
          />
        </ul>
        <KnowledgeBookDetail
          book={catalog.items[0]}
          library={catalog.libraries[0]}
          permissions={new LibraryPermissions(catalog.libraries[0], false)}
          returnFocusRef={createRef<HTMLElement>()}
          onClose={vi.fn()}
          onDeleted={vi.fn()}
        />
      </>
    )
    expect(await screen.findByRole('option', { name: 'Mathematics (1)' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Algebra,.*Mathematics/ })).toBeInTheDocument()
    expect(screen.getByText('Mathematics', { selector: 'dd' })).toBeInTheDocument()
    await act(async () => {
      await ensureLanguage('zh')
      await i18n.changeLanguage('zh')
    })
    expect(screen.getByRole('option', { name: '数学 (1)' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Algebra,.*数学/ })).toBeInTheDocument()
    expect(screen.getByText('数学', { selector: 'dd' })).toBeInTheDocument()
    expect(api.fetch).toHaveBeenCalledExactlyOnceWith('/api/courses/metadata')
  })
})
