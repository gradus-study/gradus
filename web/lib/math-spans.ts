// MIT-licensed project file (not derived from DeepTutor sources).

type Options = {
  tight?: boolean
  inline?: boolean
  display?: boolean
  escapedDisplay?: boolean
  escapedDisplayClose?: boolean
  escapedInline?: boolean
  slashDelimiters?: boolean
  surroundingNewlines?: boolean
}

/** Closing positions for each possible inline body start, computed only once. */
export function inlineMathEnds(text: string, tight = false): Int32Array {
  const ends = new Int32Array(text.length + 2).fill(-1)
  for (let i = text.length - 1; i >= 0; i--) {
    const char = text[i]
    if (char === '$') {
      if (!tight || !/\s/.test(text[i - 1] ?? '')) ends[i] = i
    } else if (char === '\\') {
      // JavaScript's dot excludes all four line terminators.
      if (i + 1 < text.length && !/[\n\r\u2028\u2029]/.test(text[i + 1])) {
        ends[i] = ends[i + 2]
      }
    } else if (char !== '\n') {
      ends[i] = ends[i + 1]
    }
  }
  return ends
}

/**
 * A String.replace-compatible scanner. Suffix tables prevent failed openers
 * from rescanning the same body; each pass uses O(n) time and space.
 */
export function mathSpanMatcher(options: Options = {}) {
  return {
    [Symbol.replace](text: string, transform: (span: string, offset: number) => string): string {
      const inlineEnds = options.inline === false ? null : inlineMathEnds(text, options.tight)
      const displayEnds =
        options.display === false ? null : new Int32Array(text.length + 2).fill(-1)
      const bracketEnds = options.slashDelimiters ? new Int32Array(text.length + 2).fill(-1) : null
      const parenEnds = options.slashDelimiters ? new Int32Array(text.length + 2).fill(-1) : null
      for (let i = text.length - 1; i >= 0; i--) {
        if (displayEnds)
          displayEnds[i] =
            text.startsWith('$$', i) && (!options.escapedDisplayClose || text[i - 1] !== '\\')
              ? i
              : displayEnds[i + 1]
        if (bracketEnds) bracketEnds[i] = text.startsWith('\\]', i) ? i : bracketEnds[i + 1]
        if (parenEnds) parenEnds[i] = text.startsWith('\\)', i) ? i : parenEnds[i + 1]
      }
      const parts: string[] = []
      let cursor = 0
      for (let i = 0; i < text.length; i++) {
        let end = -1
        if (bracketEnds && parenEnds && text[i] === '\\') {
          const close =
            text[i + 1] === '[' ? bracketEnds[i + 2] : text[i + 1] === '(' ? parenEnds[i + 2] : -1
          if (close >= 0) end = close + 2
        }
        if (text[i] === '$') {
          if (
            displayEnds &&
            text[i + 1] === '$' &&
            (!options.escapedDisplay || text[i - 1] !== '\\')
          ) {
            const close = displayEnds[i + 2]
            if (close >= 0) end = close + 2
          }
          if (
            end < 0 &&
            inlineEnds &&
            (!options.escapedInline || (text[i - 1] !== '\\' && text[i - 1] !== '$'))
          ) {
            const start = i + 1
            const close = inlineEnds[start]
            if (close >= 0 && (options.tight ? !/\s/.test(text[start] ?? '') : close > start))
              end = close + 1
          }
        }
        if (end < 0) continue
        let start = i
        if (options.surroundingNewlines) {
          while (start > cursor && text[start - 1] === '\n') start--
          while (text[end] === '\n') end++
        }
        parts.push(text.slice(cursor, start), transform(text.slice(start, end), start))
        cursor = end
        i = end - 1
      }
      parts.push(text.slice(cursor))
      return parts.join('')
    },
  }
}

export const tightMathSpans = mathSpanMatcher({ tight: true })
