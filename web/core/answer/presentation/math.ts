// MIT-licensed project file (not derived from DeepTutor sources).
import katex from 'katex'
import 'katex/contrib/mhchem'

/** Failed formulas remain readable without KaTeX's technical error titles. */
export function renderPresentationMath(value: string, display = false): string | undefined {
  try {
    return katex.renderToString(value, {
      throwOnError: true,
      trust: false,
      displayMode: display,
    })
  } catch {
    if (process.env.NODE_ENV === 'development')
      console.debug('[presentation]', 'Could not render formula')
    return undefined
  }
}
