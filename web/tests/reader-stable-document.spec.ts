// MIT-licensed project file (not derived from DeepTutor sources).
import { afterEach, expect, it, vi } from 'vitest'

import {
  KnowledgeCatalog,
  LibraryPermissions,
} from '@/features/ui-layout/tm/knowledge/catalog-model'
import { KnowledgeCatalogSearch } from '@/features/ui-layout/tm/knowledge/catalog-search'
import { decodeReaderBookId, encodeReaderBookId } from '@/core/reading/book-id'
import { encodeIdParts } from '@/core/reading/id-parts'
import {
  catalogRecord,
  ExistingApiReaderDataSource,
  ReaderBookCatalogApi,
} from '@/core/reading/library-book'
import { LocalReaderPositionStore } from '@/core/reading/preferences'
import { knowledgeBookRoute } from '@/lib/resource-routes'
import { rawBook, rawCatalog } from './knowledge-fixtures'

afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

it('keeps the same route, search key and reading position after a rename', async () => {
  let row = rawBook()
  const requests: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      requests.push(url)
      if (url.includes('/api/kb-catalog/books?')) return Response.json(rawCatalog({ items: [row] }))
      if (url.includes('/book-catalog?')) return Response.json({ source: 'none', sections: [] })
      if (url.includes('/reflow-pages?'))
        return Response.json({
          pages: [
            { page: 4, quality: 'ok', blocks: [{ id: 'p4', html: '<p>Synthetic page</p>' }] },
          ],
        })
      return new Response(null, { status: 206, headers: { 'content-type': 'application/pdf' } })
    })
  )
  const permissions = new LibraryPermissions(null, false)
  const before = KnowledgeCatalog.fromResponse(rawCatalog({ items: [row] }), { isAdmin: false })
    .items[0]
  const id = permissions.readerBookId(before)!
  const hit = (await KnowledgeCatalogSearch.books('control'))[0]
  const position = new LocalReaderPositionStore()
  position.save('synthetic-reader', id, '4')
  row = { ...row, path: 'renamed/new-title.pdf', file_name: 'new-title.pdf', title: 'Renamed book' }
  const after = KnowledgeCatalog.fromResponse(rawCatalog({ items: [row] }), { isAdmin: false })
    .items[0]
  expect(permissions.readerBookId(after)).toBe(id)
  expect((await KnowledgeCatalogSearch.books('renamed'))[0]).toMatchObject({
    id: hit.id,
    bookId: id,
    title: 'Renamed book',
  })
  expect(position.load('synthetic-reader', permissions.readerBookId(after)!)).toBe('4')
  expect(decodeReaderBookId(id)).toEqual({ kbName: 'Textbooks', documentId: 'doc-control-1' })
  expect(knowledgeBookRoute('Textbooks', after.documentId)).toBe(
    '/knowledge-bases?kb=Textbooks&book=doc-control-1'
  )
  const source = new ExistingApiReaderDataSource()
  expect(await source.getBook(id)).toMatchObject({ id, title: 'Renamed book' })
  expect(await source.getPage(id, '4')).toMatchObject({
    imageUrl: '/api/knowledge-bases/Textbooks/source-page?document_id=doc-control-1&page=4',
  })
  expect((await source.getReflowPages(id, ['4'])).get('4')?.blocks).toEqual([
    { id: 'p4', html: '<p>Synthetic page</p>' },
  ])
  await ReaderBookCatalogApi.load(decodeReaderBookId(id)!)
  expect(requests.some(url => url.includes('/documents/doc-control-1/file'))).toBe(true)
  expect(requests.some(url => url.includes('/book-catalog?document_id=doc-control-1'))).toBe(true)
  expect(requests.join('\n')).not.toMatch(/document_key|control\.pdf|new-title\.pdf/)
})

it('does not turn display paths into reader identities when an id is missing', () => {
  const row = rawBook({ document_id: null })
  const book = KnowledgeCatalog.fromResponse(rawCatalog({ items: [row] }), { isAdmin: false })
    .items[0]
  expect(new LibraryPermissions(null, false).readerBookId(book)).toBeNull()
  expect(catalogRecord(row)).toBeNull()
  const withoutPath = rawBook({ path: null, file_name: '' })
  expect(catalogRecord(withoutPath)?.documentId).toBe('doc-control-1')
  const readable = KnowledgeCatalog.fromResponse(rawCatalog({ items: [withoutPath] }), {
    isAdmin: false,
  }).items[0]
  expect(new LibraryPermissions(null, false).readerBookId(readable)).toBe(
    encodeReaderBookId('Textbooks', 'doc-control-1')
  )
})

it.each([
  ['Textbooks', 'books/control.pdf'],
  ['Textbooks', 'books/control.pdf', 'doc-control-1'],
])('rejects old path-bearing reader links: %j', async (...parts) => {
  const legacy = encodeIdParts('kb1', parts)
  expect(decodeReaderBookId(legacy)).toBeNull()
  await expect(new ExistingApiReaderDataSource().getBook(legacy)).rejects.toThrow(
    'Unknown reader book'
  )
})

it('opens renamed library slides by document id without a path lookup', async () => {
  const requests: string[] = []
  let path = 'old/slides.pptx'
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      requests.push(url)
      if (url.includes('/api/kb-catalog/books?'))
        return Response.json(
          rawCatalog({
            items: [rawBook({ document_id: 'doc-slides', path, file_name: path.split('/').pop() })],
          })
        )
      if (url.includes('/api/file-preview/pdf?'))
        return new Response('synthetic', { headers: { 'content-type': 'application/pdf' } })
      return new Response(null, { status: 206 })
    })
  )
  const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:slides')
  const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  const id = encodeReaderBookId('Textbooks', 'doc-slides')
  const first = new ExistingApiReaderDataSource()
  expect(await first.getBook(id)).toMatchObject({
    fileView: 'pdf',
    originalPdfUrl: 'blob:slides',
    title: 'slides.pptx',
  })
  first.dispose()
  path = 'moved/renamed.pptx'
  const reopened = new ExistingApiReaderDataSource()
  expect(await reopened.getBook(id)).toMatchObject({
    fileView: 'pdf',
    originalPdfUrl: 'blob:slides',
    title: 'renamed.pptx',
  })
  expect((await reopened.getToc(id)).complete).toBe(false)
  expect((await reopened.getPage(id, '1')).quality).toBe('missing')
  expect(requests.filter(url => url.includes('/documents/doc-slides/file'))).toHaveLength(2)
  expect(requests.join('\n')).not.toMatch(/document_key|slides\.pptx|renamed\.pptx/)
  reopened.dispose()
  await Promise.resolve()
  expect(revoke).toHaveBeenCalledTimes(2)
  create.mockRestore()
  revoke.mockRestore()
})

it.each([
  { documentId: 'looks-like-slides.pptx', path: 'book.PDF', mime: 'application/pdf', pdf: true },
  { documentId: 'looks-like-pdf.pdf', path: 'book.epub', mime: 'application/pdf', pdf: false },
  { documentId: 'looks-like-pdf.pdf', path: '', mime: 'application/octet-stream', pdf: false },
  { documentId: 'opaque-document', path: '', mime: 'application/pdf', pdf: true },
])('uses display metadata or the original MIME type, not the id: $documentId / $path / $mime',
  async ({ documentId, path, mime, pdf }) => {
    const requests: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      requests.push(String(input))
      return new Response(null, { status: 206, headers: { 'content-type': mime } })
    }))
    const record = catalogRecord(rawBook({ document_id: documentId, path, file_name: path }))!
    const source = new ExistingApiReaderDataSource(async () => record)
    const book = await source.getBook(encodeReaderBookId('Textbooks', documentId))
    const file = `/api/knowledge-bases/Textbooks/documents/${documentId}/file`
    expect(book.originalPdfUrl).toBe(pdf ? file : null)
    expect(book.fileView).toBeUndefined()
    expect(requests).toEqual([`${file}${path === 'book.PDF' ? '?opening_index=latest' : ''}`])
  }
)

it('converts slides by their current filename even when the stable id ends in pdf', async () => {
  const requests: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    requests.push(url)
    return url.startsWith('/api/file-preview/pdf?')
      ? new Response('synthetic', { headers: { 'content-type': 'application/pdf' } })
      : new Response(null, { status: 206 })
  }))
  const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:converted-slides')
  const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  const record = catalogRecord(rawBook({
    document_id: 'opaque.pdf',
    path: 'renamed/slides.PPTX',
    file_name: 'slides.PPTX',
  }))!
  const source = new ExistingApiReaderDataSource(async () => record)
  try {
    const book = await source.getBook(encodeReaderBookId('Textbooks', 'opaque.pdf'))
    expect(book).toMatchObject({
      title: 'slides.PPTX',
      fileView: 'pdf',
      originalPdfUrl: 'blob:converted-slides',
      fileUrl: '/api/knowledge-bases/Textbooks/documents/opaque.pdf/file',
    })
    expect(requests).toEqual([
      '/api/knowledge-bases/Textbooks/documents/opaque.pdf/file',
      '/api/file-preview/pdf?source=%2Fapi%2Fknowledge-bases%2FTextbooks%2Fdocuments%2Fopaque.pdf%2Ffile',
    ])
  } finally {
    source.dispose()
    await Promise.resolve()
    create.mockRestore()
    revoke.mockRestore()
  }
})
