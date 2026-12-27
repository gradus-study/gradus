// MIT-licensed project file (not derived from DeepTutor sources).
// How books, attachments, chapters and links are named.
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  decodeReaderAttachmentId,
  encodeReaderAttachmentId,
} from '../../core/reading/attachment-id'
import { isNoAuthor } from '../../core/reading/author-names'
import { ReaderBookCatalog } from '../../core/reading/catalog'
import { CODE_EXTS, langForFilename } from '../../core/reading/code-languages'
import {
  citedLibraryName,
  decodeReaderBookId,
  encodeReaderBookId,
  readerLibraryName,
  savedLibraryName,
} from '../../core/reading/book-id'
import { decodeIdParts, encodeIdParts } from '../../core/reading/id-parts'
import { readerPageRoute, readerTargetRoute } from '../../core/reading/reader-target'

test('reader ids preserve Unicode and URL-significant characters as one route segment', () => {
  const parts = ['资料 库/一', '章/节 ?#% &', '课本 中文.pdf']
  const id = encodeIdParts('test1', parts)
  assert.deepEqual(decodeIdParts(id, 'test1', 3), parts)
  assert.equal(decodeIdParts(id, 'wrong', 3), null)
  assert.equal(decodeIdParts('test1.YQ', 'test1', 2), null)

  const bookId = encodeReaderBookId(parts[0], parts[1])
  assert.deepEqual(decodeReaderBookId(bookId), { kbName: parts[0], documentKey: parts[1] })
  assert.equal(decodeReaderBookId(`${bookId}.extra`), null)
  assert.throws(() => encodeReaderBookId('  ', 'unit.pdf'), /needs a knowledge base/)

  const attachment = {
    kind: 'file' as const,
    sessionId: '会话 / 1',
    attachmentId: 'file?#',
    filename: '我的 文件.pdf',
  }
  assert.deepEqual(decodeReaderAttachmentId(encodeReaderAttachmentId(attachment)), attachment)
  const deleted = { kind: 'deleted' as const, filename: '遗失 / notes.txt' }
  assert.deepEqual(decodeReaderAttachmentId(encodeReaderAttachmentId(deleted)), deleted)
  assert.equal(decodeReaderAttachmentId('unknown.a'), null)
})

test('library identities keep granted account libraries distinct from bare names', () => {
  assert.equal(
    readerLibraryName({ kbId: 'account:u7:kb:Course', kbName: 'Course', kbSource: 'admin' }),
    'account:u7:kb:Course'
  )
  assert.equal(
    readerLibraryName({ kbId: 'account:kb:Course', kbName: 'Course', kbSource: 'user' }),
    'Course'
  )
  assert.equal(citedLibraryName('account:kb:Course'), 'Course')
  assert.equal(citedLibraryName('account:u7:kb:Course'), 'account:u7:kb:Course')
  assert.equal(savedLibraryName('account:u7:kb:Course'), 'Course')
})

test('author placeholders are empty names while a real name survives whitespace and case', () => {
  for (const name of ['', '   ', 'Unknown', '未知', '佚名', 'N/A', 'none', '-', '—']) {
    assert.equal(isNoAuthor(name), true, name)
  }
  assert.equal(isNoAuthor('  Ada Lovelace '), false)
})

test('code filenames resolve by basename or extension without guessing unknown types', () => {
  assert.equal(langForFilename('src/课程/Example.TS'), 'typescript')
  assert.equal(langForFilename('Dockerfile'), 'docker')
  assert.equal(langForFilename('.bashrc'), 'bash')
  assert.equal(langForFilename('notes.txt'), null)
  assert.equal(langForFilename(''), null)
  assert.ok(CODE_EXTS.has('.pdf') === false)
  assert.ok(CODE_EXTS.has('.py'))
})

test('catalog payloads produce a two-level chapter tree and bounded page list', () => {
  const catalog = ReaderBookCatalog.fromPayload({
    source: 'tree_catalog',
    page_count: 6,
    truncated: true,
    sections: [
      { title: '前言', level: 2, start_page: 1 },
      { title: '第一章', level: 1, start_page: 2 },
      { title: '采样', level: 2, start_page: 3 },
      { title: '第二章', level: 1, start_page: 5 },
    ],
  })
  assert.deepEqual(
    catalog?.chapters.map(chapter => [
      chapter.title,
      chapter.sections.map(section => [section.title, section.page]),
    ]),
    [
      ['', [['前言', 1]]],
      ['第一章', [['采样', 3]]],
      ['第二章', []],
    ]
  )
  assert.equal(catalog?.truncated, true)
  assert.equal(catalog?.pageCount, 6)
  assert.equal(ReaderBookCatalog.currentChapter(catalog, 3)?.title, '第一章')
  assert.equal(ReaderBookCatalog.currentChapter(catalog, 6), null)
  const toc = ReaderBookCatalog.toToc('book', catalog!, 8)
  assert.equal(toc.pages.length, 8)
  assert.equal(toc.pages[7].id, '8')
  assert.equal(ReaderBookCatalog.fromPayload({ source: 'none', sections: [] }), null)
})

test('reader routes encode book and page while allowing an explicit source', () => {
  const bookId = '知识 库/数据?#'
  assert.equal(
    readerPageRoute(bookId, '第 3 页', { source: 'synth', workspaceId: '秋季 1' }),
    `/learning/reader/${encodeURIComponent(bookId)}?page=%E7%AC%AC+3+%E9%A1%B5&source=synth&dt_workspace=%E7%A7%8B%E5%AD%A3+1`
  )
  assert.equal(
    readerTargetRoute({ bookId: 'book', pageId: '2', citedPageId: '9' }),
    '/learning/reader/book?page=9'
  )
  assert.equal(readerPageRoute('book', '  '), '/learning/reader/book')
})
