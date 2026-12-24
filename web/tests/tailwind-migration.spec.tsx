// MIT-licensed project file (not derived from DeepTutor sources).
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import path from 'node:path'
import postcss, { type Root, type Rule } from 'postcss'
import tailwindcss from '@tailwindcss/postcss'
import selectorParser, { type Node as SelectorNode } from 'postcss-selector-parser'
import { beforeAll, describe, expect, it } from 'vitest'

const require = createRequire(import.meta.url)
const compat = require('../postcss.tailwind-compat.cjs')

function structure(node: SelectorNode): string {
  return JSON.stringify([
    node.type,
    node.type === 'pseudo' ? node.value.replace(/^::(before|after)$/, ':$1') : node.value,
    node.type === 'attribute' ? [node.attribute, node.operator] : undefined,
    'nodes' in node ? node.nodes?.map(structure) : undefined,
  ])
}

describe.each([
  { mode: 'development', optimize: false },
  { mode: 'production', optimize: true },
])('$mode CSS', ({ optimize }) => {
  let css: Root

  beforeAll(async () => {
    // Next's CLI sets NODE_ENV=production for build; @tailwindcss/postcss
    // defaults optimize to that check and enables Lightning CSS minification.
    const result = await postcss([tailwindcss({ optimize }), compat()]).process(
      readFileSync('app/globals.css', 'utf8') +
        '\n@source inline("bg-primary rounded-sm rounded-full shadow-sm ring -mt-2 translate-x-4 rotate-90 scale-105 transition-transform transition-colors text-muted-foreground border-border rounded shadow hover:bg-muted [&>p]:mb-1 group-hover:opacity-100 space-y-2 space-y-3 -space-x-1 space-x-2 -space-y-1 divide-y divide-x bg-linear-to-b/srgb bg-[var(--primary)] bg-[var(--primary)]/10 text-[var(--primary)] text-[var(--primary)]/20 border-[var(--primary)] border-[var(--primary)]/20 focus:ring-[var(--primary)] focus:ring-[var(--primary)]/30 h-4.5 w-4.5");',
      { from: path.resolve('app/globals.css') }
    )
    css = result.root
  })

  function rule(selector: string): Rule {
    let found: Rule | undefined
    const expected = selectorParser().astSync(selector).nodes.map(structure)
    css.walkRules(node => {
      const actual = selectorParser().astSync(node.selector).nodes.map(structure)
      if (!found && expected.every(item => actual.includes(item))) found = node
    })
    expect(found, selector).toBeDefined()
    return found!
  }

  function value(selector: string, property: string): string | undefined {
    let found: string | undefined
    const expected = selectorParser().astSync(selector).nodes.map(structure)
    css.walkRules(node => {
      const actual = selectorParser().astSync(node.selector).nodes.map(structure)
      if (expected.every(item => actual.includes(item))) {
        node.walkDecls(property, decl => {
          found = decl.value
        })
      }
    })
    return found
  }

  it('keeps semantic colors, radii and shadows bound to the existing skin tokens', () => {
    expect(value('.bg-primary', 'background-color')).toContain('var(--primary)')
    expect(value('.text-muted-foreground', 'color')).toContain('var(--muted-foreground)')
    expect(value('.border-border', 'border-color')).toContain('var(--border)')
    expect(value('.rounded-sm', 'border-radius')).toMatch(/var\(--radius-sm,\s*0?\.125rem\)/)
    expect(value('.rounded', 'border-radius')).toMatch(/var\(--radius-base,\s*0?\.25rem\)/)
    expect(value('.shadow-sm', '--tw-shadow')).toContain('var(--shadow-sm,')
    expect(value('.shadow', '--tw-shadow')).toContain('var(--shadow-base,')
    expect(value('.rounded-full', 'border-radius')).toBe('9999px')
  })

  it('preserves border, placeholder, cursor and ring defaults', () => {
    expect(value('::before', 'border-color')).toBe('#e5e7eb')
    expect(value('::after', 'border-color')).toBe('#e5e7eb')
    expect(value('::backdrop', 'border-color')).toBe('#e5e7eb')
    expect(value('::file-selector-button', 'border-color')).toBe('#e5e7eb')
    expect(value('input::placeholder, textarea::placeholder', 'color')).toBe('#9ca3af')
    expect(value('button, [role="button"]', 'cursor')).toBe('pointer')
    expect(value(':disabled', 'cursor')).toBe('default')
    expect(value('.ring', '--tw-ring-shadow')).toContain('calc(3px +')
    expect(value('.ring', '--tw-ring-shadow')).toMatch(/rgb\(59 130 246 \/ 0.5\)|#3b82f680/)
  })

  it('leaves table cell, option and form field defaults to the browser, as v3 did', () => {
    expect(value('option, mfrac, mtd', 'padding')).toBe('revert')
    expect(value('td, th', 'padding')).toBe('1px')
    expect(value('input, select, textarea', 'background-color')).toBe('revert')
    expect(value('input, select, textarea', 'border-radius')).toBe('revert')
    expect(value('::file-selector-button', 'border')).toBe('revert')
    expect(value('::file-selector-button', 'padding')).toBe('revert')
  })

  it('spaces and divides following visible siblings, including reversed and negative spacing', () => {
    const siblings = ' > :not([hidden]) ~ :not([hidden])'
    expect(value('.space-y-2' + siblings, 'margin-top')).toContain(
      'calc(1 - var(--tw-space-y-reverse))'
    )
    expect(value('.space-y-2' + siblings, 'margin-bottom')).toContain('* var(--tw-space-y-reverse)')
    expect(value('.-space-x-1' + siblings, 'margin-left')).toContain(
      'calc(1 - var(--tw-space-x-reverse))'
    )
    expect(value('.space-x-2' + siblings, 'margin-left')).toContain(
      'calc(1 - var(--tw-space-x-reverse))'
    )
    expect(value('.-space-y-1' + siblings, 'margin-top')).toContain(
      'calc(1 - var(--tw-space-y-reverse))'
    )
    expect(value('.divide-y' + siblings, 'border-top-width')).toContain(
      'calc(1 - var(--tw-divide-y-reverse))'
    )
    expect(value('.divide-x' + siblings, 'border-left-width')).toContain(
      'calc(1 - var(--tw-divide-x-reverse))'
    )
    css.walkRules(node => {
      const selectors = selectorParser().astSync(node.selector)
      selectors.walkClasses(cls => {
        if (/^-?(space-[xy]-|divide-)/.test(cls.value)) {
          expect(node.selector).not.toContain(':last-child')
        }
      })
    })
  })

  it('keeps base var-colour utilities when opacity variants share their declarations', () => {
    expect(value('.bg-\\[var\\(--primary\\)\\]', 'background-color')).toBe('var(--primary)')
    expect(value('.text-\\[var\\(--primary\\)\\]', 'color')).toBe('var(--primary)')
    expect(value('.border-\\[var\\(--primary\\)\\]', 'border-color')).toBe('var(--primary)')
    expect(value('.focus\\:ring-\\[var\\(--primary\\)\\]:focus', '--tw-ring-color')).toBe(
      'var(--primary)'
    )
    css.walkRules(node => {
      selectorParser()
        .astSync(node.selector)
        .walkClasses(cls => {
          expect(cls.value).not.toMatch(/(?:bg|text|border|ring)-\[var\(--primary\)\]\//)
        })
    })
  })

  it('gives the CreateKbModal saved-key hint the v3 sibling margin over -mt-2', () => {
    const modal = readFileSync('components/knowledge/CreateKbModal.tsx', 'utf8')
    expect(modal).toContain('<div className="space-y-3">')
    expect(modal).toMatch(/<p className="-mt-2[^"]*">[\s\S]*?The saved API key will be used/)
    const form = document.createElement('div')
    form.className = 'space-y-3'
    form.innerHTML = '<div></div><div hidden></div><p class="-mt-2"></p>'
    const hint = form.lastElementChild!
    const siblingRule = rule('.space-y-3 > :not([hidden]) ~ :not([hidden])')
    const negativeMargin = rule('.-mt-2')
    expect(hint.matches(siblingRule.selector)).toBe(true)
    expect(form.firstElementChild!.matches(siblingRule.selector)).toBe(false)
    expect(form.children[1].matches(siblingRule.selector)).toBe(false)
    // These selectors have only classes and attributes contributing specificity.
    const specificity = (selector: string) => {
      let count = 0
      const ast = selectorParser().astSync(selector)
      ast.walkClasses(() => {
        count++
      })
      ast.walkAttributes(() => {
        count++
      })
      return count
    }
    expect(specificity(siblingRule.selector)).toBe(3)
    expect(specificity(negativeMargin.selector)).toBe(1)
    expect(value('.space-y-3 > :not([hidden]) ~ :not([hidden])', 'margin-top')).toContain(
      '--tw-space-y-reverse'
    )
    expect(value('.-mt-2', 'margin-top')).toContain('* -2')
  })

  it('keeps gradients in sRGB', () => {
    expect(value('.bg-linear-to-b\\/srgb', '--tw-gradient-position')).toBe('to bottom in srgb')
  })

  it('lets a group variant win over a state variant on the same element', () => {
    // An unavailable row's checkbox stays readable while its row is hovered.
    expect(rule(':is(:is(.group):hover .group-hover\\:opacity-100)')).toBeDefined()
  })

  it('leaves the cascade to specificity and order, with variants after the page styles', () => {
    css.walkAtRules('layer', layer => {
      expect(layer.params).toMatch(/^(properties|theme, base, components, utilities)$/)
    })
    const order: string[] = []
    css.walkRules(node => {
      order.push(...node.selectors)
    })
    const at = (selector: string) => {
      const index = order.lastIndexOf(selector)
      expect(index, selector).toBeGreaterThan(-1)
      return index
    }
    expect(at('.theme-glass body')).toBeLessThan(at('.bg-primary'))
    expect(at('.bg-primary')).toBeLessThan(at('.prose p'))
    const variant = order.findIndex(selector => selector.startsWith('.\\[\\&\\>p\\]\\:mb-1'))
    expect(variant).toBeGreaterThan(at('.prose p'))
    expect(at('.hover\\:bg-muted:hover')).toBeGreaterThan(at('.prose p'))
  })

  it('retains inline-transform precedence and the existing transition property set', () => {
    expect(value('.translate-x-4', 'translate')).toBeUndefined()
    expect(value('.translate-x-4', 'transform')).toContain('translate(var(--tw-translate-x, 0)')
    expect(value('.rotate-90', '--tw-rotate')).toBe('90deg')
    expect(value('.scale-105', 'scale')).toBeUndefined()
    expect(value('.transition-transform', 'transition-property')).toBe('transform')
    expect(
      value('.transition-colors', 'transition-property')
        ?.split(',')
        .map(item => item.trim())
    ).toEqual([
      'color',
      'background-color',
      'border-color',
      'text-decoration-color',
      'fill',
      'stroke',
    ])
  })

  it('does not activate candidates that had no generated styles in Tailwind 3', () => {
    const selectors: string[] = []
    css.walkRules(node => {
      selectors.push(node.selector)
    })
    expect(selectors).not.toContain('.bg-\\[var\\(--primary\\)\\]\\/10')
    expect(selectors).not.toContain('.focus\\:ring-\\[var\\(--primary\\)\\]\\/30:focus')
    expect(selectors).not.toContain('.h-4\\.5')
    expect(selectors).not.toContain('.w-4\\.5')
  })
})

it('matches escaped classes and compact selectors without losing merged base utilities', async () => {
  const result = await postcss([compat()]).process(
    String.raw`
    @layer utilities {
      .bg-\[var\(--primary\)\],.\62 g-\[var\(--primary\)\]\/10 { background-color: var(--primary) }
      .\68 -4\2e 5 { height: 1.125rem }
      .focus\3a outline-hidden:focus { outline-style: none }
      :where(.\73 pace-y-3>:not(:last-child)) {
        --tw-space-y-reverse: 0;
        margin-block-end: calc(1rem * (1 - var(--tw-space-y-reverse)));
      }
    }
    [hidden]:where(:not([hidden=until-found])) { display: none !important }
  `,
    { from: undefined }
  )
  const output = result.css
  expect(output).toContain('.bg-\\[var\\(--primary\\)\\]')
  expect(output).not.toContain('\\/10')
  expect(output).not.toContain('height:')
  expect(output).toContain('outline-style: solid')
  expect(output).toContain('> :not([hidden]) ~ :not([hidden])')
  expect(output).toContain('margin-top:')
  expect(output).not.toContain('!important')
})

it('keeps the unprefixed blur on glass cards in the production stylesheet', async () => {
  const result = await postcss([tailwindcss({ optimize: true }), compat()]).process(
    readFileSync('app/globals.css', 'utf8'),
    { from: path.resolve('app/globals.css') }
  )
  const blurs: string[] = []
  result.root.walkRules('.theme-glass .surface-card', card => {
    card.walkDecls('backdrop-filter', decl => {
      blurs.push(decl.value)
    })
  })
  expect(blurs).toEqual(['blur(8px)', 'blur(12px)'])
})
