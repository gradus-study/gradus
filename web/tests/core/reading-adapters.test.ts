// MIT-licensed project file (not derived from DeepTutor sources).
// Where the reader gets a book or an attachment, and what it asks the server for.
import assert from 'node:assert/strict'
import { afterEach, test } from 'node:test'

import {
  AttachmentReaderDataSource,
  decodeLibrarySlidesId,
  failureOf,
} from '../../core/reading/attachment-file'
import { encodeReaderAttachmentId } from '../../core/reading/attachment-id'
import { encodeReaderBookId } from '../../core/reading/book-id'
import {
  catalogRecord,
  ExistingApiReaderDataSource,
  isPdfDocumentKey,
  rawFileUrl,
  ReaderBookCatalogHttpError,
  reflowPagesUrl,
  sourcePageUrl,
} from '../../core/reading/library-book'
import { originalState } from '../../core/reading/original-status'

const realFetch = globalThis.fetch
const realCreate = URL.createObjectURL
const realRevoke = URL.revokeObjectURL
afterEach(() => {
  globalThis.fetch = realFetch
  URL.createObjectURL = realCreate
  URL.revokeObjectURL = realRevoke
})

test('catalogue adapter helpers normalize labels, pages, identities, and encoded file paths', () => {
  assert.deepEqual(
    catalogRecord({
      kb_id: 'account:u1:kb:Course',
      kb_name: 'Course',
      kb_source: 'admin',
      document_id: 'doc-course-1',
      document_key: 'chapter one/课本.pdf',
      title: '标题',
      subtitle: '副标题',
      authors: [' Ada ', { name: ' Lin ' }, { name: ' ' }, 7],
      language: ' zh ',
      page_count: '8',
      ocr: { state: 'running' },
    }),
    {
      kbName: 'account:u1:kb:Course',
      documentKey: 'chapter one/课本.pdf',
      documentId: 'doc-course-1',
      title: '标题: 副标题',
      authors: ['Ada', 'Lin'],
      language: 'zh',
      pageCount: 8,
      isRecognizing: true,
    }
  )
  assert.equal(catalogRecord({ kb_name: '', document_key: 'x' }), null)
  assert.equal(isPdfDocumentKey('  UNIT.PDF '), true)
  assert.equal(isPdfDocumentKey('unit.docx'), false)
  assert.equal(
    rawFileUrl('课程 库', 'doc 1/a', 'v 1'),
    '/api/knowledge-bases/%E8%AF%BE%E7%A8%8B%20%E5%BA%93/documents/doc%201%2Fa/file?opening_index=v+1&dt_workspace='
  )
  assert.match(sourcePageUrl('Course', 'doc-1', 4)!, /document_id=doc-1&page=4/)
  assert.equal(sourcePageUrl('', 'doc-1', 4), null)
  assert.match(reflowPagesUrl('Course', 'doc-1', 3, 2), /document_id=doc-1&first=3&count=2/)
  const retryable = new ReaderBookCatalogHttpError(503, 1200)
  assert.equal(retryable.retryable, true)
  assert.equal(retryable.retryAfterMs, 1200)
  assert.equal(new ReaderBookCatalogHttpError(404).retryable, false)
})

test('original status asks for one byte, maps an empty file to present, and reports its version', async () => {
  let requested: RequestInit | undefined
  globalThis.fetch = (async (_input, init) => {
    requested = init
    return new Response(null, {
      status: 416,
      headers: { etag: '"v2"', 'x-opening-index': 'pages.bin' },
    })
  }) as typeof fetch
  assert.deepEqual(await originalState('/file.pdf'), {
    status: 200,
    version: '"v2"',
    openingIndex: 'pages.bin',
  })
  assert.equal(new Headers(requested?.headers).get('range'), 'bytes=0-0')
  assert.equal(requested?.cache, 'no-store')
  assert.equal((requested?.signal as AbortSignal).aborted, true)
})

test('attachment conversion cache is replaced when the original version changes', async () => {
  const created: string[] = []
  const revoked: string[] = []
  let version = '"first"'
  let conversion = 0
  URL.createObjectURL = () => {
    conversion += 1
    const url = `blob:converted-${conversion}`
    created.push(url)
    return url
  }
  URL.revokeObjectURL = url => {
    revoked.push(url)
  }
  globalThis.fetch = (async input => {
    if (String(input).includes('file-preview/pdf')) {
      return new Response('%PDF', { headers: { 'content-type': 'application/pdf' } })
    }
    return new Response(null, { status: 206, headers: { etag: version } })
  }) as typeof fetch

  const bookId = encodeReaderAttachmentId({
    kind: 'file',
    sessionId: 'session /一',
    attachmentId: 'attachment?#',
    filename: '讲义 1.docx',
  })
  const source = new AttachmentReaderDataSource()
  const first = await source.getBook(bookId)
  const sameVersion = await source.getBook(bookId)
  assert.equal(first.originalPdfUrl, 'blob:converted-1')
  assert.equal(sameVersion.originalPdfUrl, first.originalPdfUrl)
  assert.equal(conversion, 1)
  version = '"second"'
  const replaced = await source.getBook(bookId)
  assert.equal(replaced.originalPdfUrl, 'blob:converted-2')
  assert.deepEqual(revoked, ['blob:converted-1'])
  source.dispose()
  await Promise.resolve()
  assert.deepEqual(revoked, ['blob:converted-1', 'blob:converted-2'])
  assert.equal(failureOf(new TypeError('offline')), 'offline')
  assert.equal(failureOf(new Error('server')), 'failed')
})

test('sent attachments and library slides expose the correct file shape', async () => {
  const bookId = encodeReaderBookId('知识库', '材料/课件.pptx')
  assert.deepEqual(decodeLibrarySlidesId(bookId), {
    kind: 'library',
    kbName: '知识库',
    documentKey: '材料/课件.pptx',
    filename: '课件.pptx',
  })
  assert.equal(decodeLibrarySlidesId(encodeReaderBookId('kb', 'book.pdf')), null)
  const source = new AttachmentReaderDataSource()
  const deletedId = encodeReaderAttachmentId({ kind: 'deleted', filename: 'missing.txt' })
  const deleted = await source.getBook(deletedId)
  assert.equal(deleted.unavailable, 'deleted')
  assert.equal((await source.getToc(deletedId)).pages.length, 0)
})

test('a legacy library slide reference reports hidden when its document id is unavailable', async () => {
  globalThis.fetch = (async (input) => {
    if (String(input).includes('/api/kb-catalog/books?')) return new Response(null, { status: 404 })
    return new Response(null, { status: 403 })
  }) as typeof fetch
  const source = new AttachmentReaderDataSource()
  const book = await source.getBook(encodeReaderBookId('books', 'legacy/notes.pptx'))
  assert.equal(book.unavailable, 'deletedOrHidden')
})

test('a legacy library slide reference surfaces catalogue lookup failures', async () => {
  globalThis.fetch = (async () => new Response(null, { status: 500 })) as typeof fetch
  const source = new AttachmentReaderDataSource()
  await assert.rejects(
    source.getBook(encodeReaderBookId('books', 'legacy/notes.pptx')),
    /Catalog lookup failed \(500\)/,
  )
})

test('an opaque id can open directly when the catalogue has no row', async () => {
  globalThis.fetch = (async () =>
    new Response(null, {
      status: 206,
      headers: { 'content-type': 'application/pdf', etag: '"synthetic-v1"' },
    })) as typeof fetch
  const source = new ExistingApiReaderDataSource(async () => null)
  const book = await source.getBook(encodeReaderBookId('books', 'doc-opaque-1'))
  assert.equal(book.title, 'doc-opaque-1')
  assert.match(book.originalPdfUrl ?? '', /documents\/doc-opaque-1\/file/)
})

test('a missing sent attachment is reported as deleted after its file request returns 404', async () => {
  const requested: string[] = []
  globalThis.fetch = (async input => {
    requested.push(String(input))
    return new Response(null, { status: 404 })
  }) as typeof fetch
  const source = new AttachmentReaderDataSource()
  const id = encodeReaderAttachmentId({
    kind: 'file',
    sessionId: 'session-1',
    attachmentId: 'attachment-1',
    filename: 'notes.pdf',
  })

  assert.equal((await source.getBook(id)).unavailable, 'deleted')
  assert.equal(requested.length, 1)
  assert.match(requested[0], /files\/attachments\/session-1\/attachment-1\/notes\.pdf/)
})
