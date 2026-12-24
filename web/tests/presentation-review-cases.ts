// MIT-licensed project file (not derived from DeepTutor sources).
export const COLON_MATH_CASES: [string, string[]][] = [
  ['比例 $x:y$ 和 $a:b$。', ['x:y', 'a:b']],
  ['定义 $a:b = c:d$ 如下。', ['a:b = c:d']],
  [String.raw`集合 $\{x:x>0\}$ 与 $P(A:B)$。`, [String.raw`\{x:x>0\}`, 'P(A:B)']],
  [String.raw`\(a:b\)`, ['a:b']],
]

export const TABLE_PIPE_CASES = [
  '| A | B |\n|---|---|\n| $|x|$ | 1 |',
  '| A | B |\n|---|---|\n| $|x| + |y|$ | 1 |',
  '| A | B |\n|---|---|\n| $\\text{a|b} + |x|$ | 1 |',
]

export const ESCAPED_BRACKET_CASES = [
  String.raw`参考 \[UTF-8\] 和 \[第1-3章\] 的结论。`,
  String.raw`参考 \[a\] 的结论。`,
]

export const INLINE_CODE_DIRECTIVE_CASE = '示例 `:cite[1` 与公式 \\(x+y\\) 和 $a，b$'
