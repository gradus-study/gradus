// MIT-licensed project file (not derived from DeepTutor sources).
import { performance } from 'node:perf_hooks'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const server = await createServer({
  configFile: false,
  root,
  resolve: { alias: { '@': root } },
  server: { middlewareMode: true, hmr: false, ws: false },
})
try {
  const { preparePresentation, IncrementalPresentationPreparer } = await server.ssrLoadModule(
    '/core/answer/presentation/parse.ts'
  )
  const paragraph =
    '这是一个 mixed English 段落，含有数学 $x，y$ 与强调 **重要内容**，用于检查 streamed presentation preparation 的开销。\n\n'
  const block = [
    paragraph,
    '```python\nprint("中文，code")\n```',
    '$$\nx = a，b\n$$',
    '- 列表，item one\n- 列表，item two',
    '',
  ].join('\n\n')
  const sample = block.repeat(Math.ceil(30_000 / block.length)).slice(0, 30_000)
  const chunks = Array.from({ length: Math.ceil(sample.length / 50) }, (_, index) =>
    sample.slice(0, Math.min(sample.length, (index + 1) * 50))
  )
  function measure(prepare) {
    const timings = []
    for (const content of chunks) {
      const start = performance.now()
      prepare(content)
      timings.push(performance.now() - start)
    }
    const total = timings.reduce((sum, value) => sum + value, 0)
    const tail = timings.slice(-20).reduce((sum, value) => sum + value, 0) / 20
    return { total, tail }
  }
  const before = measure(content => preparePresentation(content, 'zh', true))
  const preparer = new IncrementalPresentationPreparer()
  const after = measure(content => preparer.prepare(content, 'zh', true))
  console.log(`sample=${sample.length} chars chunks=${chunks.length} size=50`)
  console.log(`before total=${before.total.toFixed(2)} ms tail-20 average=${before.tail.toFixed(2)} ms/chunk`)
  console.log(`after  total=${after.total.toFixed(2)} ms tail-20 average=${after.tail.toFixed(2)} ms/chunk`)
} finally {
  await server.close()
}
