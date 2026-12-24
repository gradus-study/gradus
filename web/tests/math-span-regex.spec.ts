// MIT-licensed project file (not derived from DeepTutor sources).
import { readFileSync } from 'node:fs'
import { Worker } from 'node:worker_threads'
import ts from 'typescript'
import { describe, expect, it } from 'vitest'
import { mathSpanMatcher } from '@/lib/math-spans'

const oldBody = String.raw`(?:\\.|[^$\n])`
const fixedBody = String.raw`(?:\\.|[^\\$\n])`

// Read the actual expressions, including the String.raw label token, so a
// regression at any call site cannot hide behind a safe copy in this test.
function mathRegexes(file: string, expectedCount: number): RegExp[] {
  const source = ts.createSourceFile(file, readFileSync(file, 'utf8'), ts.ScriptTarget.Latest)
  const regexes: RegExp[] = []
  const visit = (node: ts.Node) => {
    if (ts.isRegularExpressionLiteral(node)) {
      const literal = node.text
      const end = literal.lastIndexOf('/')
      const pattern = literal.slice(1, end)
      if (pattern.includes(fixedBody) || pattern.includes(oldBody))
        regexes.push(new RegExp(pattern, literal.slice(end + 1)))
    } else if (
      ts.isTaggedTemplateExpression(node) &&
      node.tag.getText(source) === 'String.raw' &&
      ts.isNoSubstitutionTemplateLiteral(node.template)
    ) {
      const pattern = node.template.getText(source).slice(1, -1)
      if (pattern.includes(fixedBody) || pattern.includes(oldBody))
        regexes.push(new RegExp(pattern, 'gu'))
    }
    ts.forEachChild(node, visit)
  }
  visit(source)
  expect(regexes).toHaveLength(expectedCount)
  return regexes
}

const cases = [
  ['tests/presentation-parse.spec.ts', 1],
] as const
const expressions = cases.flatMap(([file, count]) =>
  mathRegexes(file, count).map((regex, index) => ({ name: `${file} #${index + 1}`, regex }))
)

const authorExpressions = [
  {
    file: '../deeptutor/services/rag/book_meta.py',
    constant: '_RESP_SUFFIX_RE',
    old: String.raw`(?:主编|总主编|副主编|编著|编写|主审|主译|合著|著|编|译|等)+$`,
  },
  {
    file: '../deeptutor/services/rag/book_meta_merge.py',
    constant: '_ROLE_RE',
    old: String.raw`(?:总主编|副主编|主编|编著|主译|编译|校译|著|编|译|等)+$`,
  },
].map(({ file, constant, old }) => {
  const line = readFileSync(file, 'utf8')
    .split('\n')
    .find(line => line.startsWith(`${constant} =`))
  const pattern = line?.match(/re\.compile\(r"([^"]+)"\)/)?.[1]
  if (!pattern) throw new Error(`Missing Python regex ${file}:${constant}`)
  return { name: `${file}:${constant}`, regex: new RegExp(pattern, 'g'), old: new RegExp(old, 'g') }
})

const adversarial = ['$a\\$' + ' \\x'.repeat(40), '$a' + ' \\x'.repeat(40)]
const normalSamples = [
  '$x$ and $x + y = z$',
  '$\\frac{a}{b} + \\alpha$',
  '$$x^2 + y^2 = z^2$$',
  '$$\n\\begin{aligned}\na &= b \\\\\nc &= d\n\\end{aligned}\n$$',
  String.raw`由 \(x + y\) 得 \[x=1\]。`,
  String.raw`Price: \$5.`,
  '结果$x$，成立；$y$。',
  String.raw`$A=\begin{pmatrix}1&2\\3&4\end{pmatrix}$`,
  String.raw`$$\begin{pmatrix}a&b\\c&d\end{pmatrix}$$`,
  String.raw`$a\$+b$`,
  '$ x $ and $x $ and $ x$',
  '$a\nb$',
  '| $x|y$ | $\\text{甲，乙}$ |',
  '`$x$` and **bold**',
]

function matches(regex: RegExp, input: string) {
  return [...input.matchAll(new RegExp(regex))].map(match => ({
    index: match.index,
    captures: [...match],
  }))
}

function matchTime(regex: RegExp, input: string): Promise<number> {
  return new Promise((resolve, reject) => {
    const worker = new Worker(
      `const { parentPort, workerData } = require('node:worker_threads');
const regex = new RegExp(workerData.source, workerData.flags);
const start = performance.now();
const matches = [...workerData.input.matchAll(regex)];
const elapsed = performance.now() - start;
if (matches.length) throw new Error('Unclosed math must not match');
parentPort.postMessage(elapsed);`,
      { eval: true, workerData: { source: regex.source, flags: regex.flags, input } }
    )
    const timer = setTimeout(() => {
      void worker.terminate()
      reject(new Error('Math regex exceeded the 2 second worker deadline'))
    }, 2_000)
    worker.once('message', (elapsed: number) => {
      clearTimeout(timer)
      void worker.terminate()
      resolve(elapsed)
    })
    worker.once('error', error => {
      clearTimeout(timer)
      reject(error)
    })
  })
}

describe.each(expressions)('$name', ({ regex }) => {
  it.each(adversarial)('finishes an unclosed span within 50 ms: %s', async input => {
    // A synchronous exponential regression cannot be interrupted by Vitest's
    // test timeout. Bound it in a worker; measure only matching.
    expect(await matchTime(regex, input)).toBeLessThan(50)
  })

  it.each(normalSamples)('preserves old matches and replacement output: %s', input => {
    const old = new RegExp(regex.source.replace(fixedBody, oldBody), regex.flags)
    expect(matches(regex, input)).toEqual(matches(old, input))
    expect(input.replace(new RegExp(regex), '<math>$&</math>')).toBe(
      input.replace(old, '<math>$&</math>')
    )
  })

  it('treats an escaped dollar as content, never a closing delimiter', () => {
    const input = String.raw`$a\$`
    const old = new RegExp(regex.source.replace(fixedBody, oldBody), regex.flags)
    expect(matches(old, input)).toHaveLength(1)
    expect(matches(regex, input)).toEqual([])
    expect(matches(regex, String.raw`$a\$+b$`)).toHaveLength(1)
    // An even backslash run still allows the following dollar to close.
    expect(matches(regex, String.raw`$a\\$`)).toHaveLength(1)
  })

  it('no longer pairs escaped price dollars as math', () => {
    const input = String.raw`Prices: \$5 and \$10.`
    const old = new RegExp(regex.source.replace(fixedBody, oldBody), regex.flags)
    expect(matches(regex, input)).toEqual([])
    for (const match of matches(old, input)) expect(match.captures[0]).toBe(String.raw`$5 and \$`)
  })
})

describe.each(authorExpressions)('$name', ({ regex, old }) => {
  it.each([...adversarial, '编著'.repeat(40) + '!', '编译'.repeat(40) + '!'])(
    'finishes a failing suffix within 50 ms: %s',
    async input => {
      expect(await matchTime(regex, input)).toBeLessThan(50)
    }
  )

  it('preserves normal math and author-suffix cleanup', () => {
    const roles = [
      '主编',
      '总主编',
      '副主编',
      '编著',
      '编写',
      '主审',
      '主译',
      '合著',
      '编译',
      '校译',
      '著',
      '编',
      '译',
      '等',
    ]
    const samples = [
      ...normalSamples,
      ...roles.flatMap(a => roles.flatMap(b => [`张三${a}${b}`, `张三${a}${b}!`])),
    ]
    for (const input of samples)
      expect(input.replace(new RegExp(regex), '')).toBe(input.replace(new RegExp(old), ''))
  })
})

describe('linear math span scanner', () => {
  const scanner = mathSpanMatcher({ tight: true, slashDelimiters: true })

  it.each(normalSamples)('preserves normal math spans: %s', input => {
    const matches: string[] = []
    input.replace(scanner, span => {
      matches.push(span)
      return span
    })
    expect(matches).toEqual(
      [...input.matchAll(/\\\[[\s\S]*?\\\]|\\\([\s\S]*?\\\)|\$\$[\s\S]*?\$\$|\$(?!\s)(?:\\.|[^\\$\n])*?(?<!\s)\$/g)]
        .map(match => match[0])
    )
  })

  it.each(adversarial)('scans an unclosed span within 50 ms: %s', input => {
    const start = performance.now()
    input.replace(scanner, span => span)
    expect(performance.now() - start).toBeLessThan(50)
  })

  it('does not treat an escaped dollar as a closing delimiter', () => {
    const matches: string[] = []
    String.raw`$a\$`.replace(scanner, span => {
      matches.push(span)
      return span
    })
    expect(matches).toEqual([])
  })
})
