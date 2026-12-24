// MIT-licensed project file (not derived from DeepTutor sources).
// This plugin runs after Tailwind, including its @apply expansion. Do not reset
// child margins: a reset would erase explicit margins on the first/hidden child.
const selectorParser = require('postcss-selector-parser')
const transform =
  'translate(var(--tw-translate-x, 0), var(--tw-translate-y, 0)) rotate(var(--tw-rotate, 0)) skewX(var(--tw-skew-x, 0)) skewY(var(--tw-skew-y, 0)) scaleX(var(--tw-scale-x, 1)) scaleY(var(--tw-scale-y, 1))'
const siblings = selectorParser()
  .astSync('x > :not([hidden]) ~ :not([hidden])')
  .first.nodes.slice(1)
const hiddenSelector = selectorParser().astSync(
  '[hidden]:where(:not([hidden="until-found"]))'
).first

// Compare decoded selector nodes, independent of CSS escapes, quoting and spacing.
const structure = node =>
  JSON.stringify([
    node.type,
    node.value,
    node.attribute,
    node.operator,
    node.nodes?.map(child => structure(child)),
  ])
const deadClass = value =>
  /(?:^|:)(?:bg|border|divide|text|decoration|ring|from|via|to)-\[var\(--[^)]+\)\]\/(?:\[[^\]]+\]|[\d.]+)$/.test(
    value
  ) || /(?:^|:)(?:[hw]-4\.5|bg-amber-500\/8|bg-emerald-500\/12|border-current\/20)$/.test(value)

// Colons inside [...] or (...) belong to a value, not to a variant.
const hasVariant = value => value.replace(/\[[^\]]*\](?!:)|\([^)]*\)/g, '').includes(':')

/** Drop from a stylesheet every utility that is not a variant, or every one that is. */
function keepUtilities(container, variants) {
  for (const node of [...container.nodes]) {
    if (node.type === 'rule') {
      const selectors = selectorParser().astSync(node.selector)
      selectors.each(selector => {
        let variant = false
        selector.walkClasses(cls => {
          if (hasVariant(cls.value)) variant = true
        })
        if (variant !== variants) selector.remove()
      })
      if (selectors.nodes.length) node.selector = selectors.toString()
      else node.remove()
    } else if (node.type === 'atrule' && node.nodes && !node.name.endsWith('keyframes')) {
      keepUtilities(node, variants)
      if (!node.nodes.length) node.remove()
    } else if (variants) {
      node.remove()
    }
  }
}

// Styles outside a cascade layer beat every layered one whatever their
// specificity: inside Tailwind's layers, `[&>p]:mb-1` would lose to `.prose p`.
// Unwrap the layers so that specificity and order decide, in the order Tailwind 3
// used: theme, base, components and plain utilities where Tailwind is imported,
// variants after the rest of the stylesheet. `@layer properties` stays, since it
// only holds fallback values.
function unwrapLayers(root) {
  const layers = { theme: [], base: [], components: [], utilities: [] }
  let first
  root.walkAtRules('layer', layer => {
    if (!layer.nodes || !Object.hasOwn(layers, layer.params)) return
    layers[layer.params].push(layer)
    first ??= layer
  })
  if (!first) return
  for (const layer of [...layers.theme, ...layers.base, ...layers.components]) {
    first.before(layer.clone().nodes)
  }
  for (const layer of layers.utilities) {
    const variants = layer.clone()
    keepUtilities(variants, true)
    root.append(variants.nodes)
    const plain = layer.clone()
    keepUtilities(plain, false)
    first.before(plain.nodes)
  }
  Object.values(layers)
    .flat()
    .forEach(layer => layer.remove())
}

module.exports = () => ({
  postcssPlugin: 'gradus-tailwind-compat',
  OnceExit(root, { result }) {
    // Next caches compiled CSS; without this an edit here would not reach a rebuild.
    result.messages.push({ type: 'dependency', plugin: 'gradus-tailwind-compat', file: __filename })
    root.walkRules(rule => {
      const selectors = selectorParser().astSync(rule.selector)
      selectors.each(selector => {
        let dead = false
        selector.walkClasses(node => {
          if (deadClass(node.value)) dead = true
        })
        if (dead) selector.remove()
      })
      if (!selectors.nodes.length) {
        rule.remove()
        return
      }
      rule.selector = selectors.toString()
      const classes = []
      selectors.walkClasses(node => {
        classes.push(node.value)
      })
      // Keep utility transforms in the same cascade as inline/animated
      // transform declarations. Individual translate/scale/rotate would compose
      // with those declarations, changing motion and positioning.
      let utility = rule.parent
      while (
        utility &&
        !(utility.type === 'atrule' && utility.name === 'layer' && utility.params === 'utilities')
      )
        utility = utility.parent
      if (utility) {
        if (classes.some(value => /(?:^|:)outline-hidden$/.test(value))) {
          rule.walkDecls('outline-style', decl => {
            decl.value = 'solid'
          })
          rule.walkDecls('--tw-outline-style', decl => {
            decl.value = 'solid'
          })
          rule.append({ prop: 'outline', value: '2px solid transparent' })
          rule.append({ prop: 'outline-offset', value: '2px' })
        }
        for (const decl of [...rule.nodes].filter(node => node.type === 'decl')) {
          if (decl.prop === 'translate' || decl.prop === 'scale' || decl.prop === 'rotate') {
            if (decl.prop === 'rotate') rule.append({ prop: '--tw-rotate', value: decl.value })
            if (decl.prop === 'scale' && !decl.value.includes('--tw-scale-')) {
              rule.append({ prop: '--tw-scale-x', value: decl.value })
              rule.append({ prop: '--tw-scale-y', value: decl.value })
            }
            decl.remove()
            rule.append({ prop: 'transform', value: transform })
          } else if (decl.prop === 'transform' && decl.value.includes('--tw-rotate-x')) {
            decl.value = transform
          }
        }
      }
      let rewritten = false
      selectors.walkPseudos(node => {
        if (node.value !== ':where' || node.nodes.length !== 1) return
        const children = node.first.nodes
        // Tailwind 3 counted the marker class, so `group-hover:` beat `disabled:`.
        if (
          children.length === 1 &&
          children[0].type === 'class' &&
          /^(?:group|peer)(?:\/|$)/.test(children[0].value)
        ) {
          node.value = ':is'
          rule.selector = selectors.toString()
          return
        }
        const child = children.at(-1)
        const combinator = children.at(-2)
        if (
          combinator?.type !== 'combinator' ||
          combinator.value.trim() !== '>' ||
          child?.type !== 'pseudo' ||
          child.value !== ':not' ||
          child.nodes.length !== 1 ||
          child.first.nodes.length !== 1 ||
          child.first.first.type !== 'pseudo' ||
          child.first.first.value !== ':last-child'
        )
          return
        let spacing = false
        node.walkClasses(cls => {
          if (/(?:^|:)-?(?:space-[xy]-|divide-)/.test(cls.value)) spacing = true
        })
        if (!spacing) return
        node.replaceWith(
          ...children.slice(0, -2).map(child => child.clone()),
          ...siblings.map(child => child.clone())
        )
        rewritten = true
      })
      if (!rewritten) return
      rule.selector = selectors.toString()
      const space = rule.nodes.some(node => node.prop?.startsWith('--tw-space-'))
      const axis = rule.nodes.find(node =>
        /^--tw-(space|divide)-[xy]-reverse$/.test(node.prop ?? '')
      )?.prop
      const properties = space
        ? {
            'margin-block-start': 'margin-bottom',
            'margin-block-end': 'margin-top',
            'margin-inline-start': 'margin-right',
            'margin-inline-end': 'margin-left',
          }
        : {
            'border-inline-start-width': 'border-right-width',
            'border-inline-end-width': 'border-left-width',
            ...(axis === '--tw-divide-y-reverse'
              ? {
                  'border-top-width': 'border-bottom-width',
                  'border-bottom-width': 'border-top-width',
                }
              : {}),
          }
      rule.walkDecls(decl => {
        if (properties[decl.prop]) decl.prop = properties[decl.prop]
      })
    })
    root.walkDecls(decl => {
      if (/^--tw-scale-[xy]$/.test(decl.prop)) {
        decl.value = decl.value.replace(/([\d.]+)%/g, (_, number) => String(Number(number) / 100))
      }
      if (decl.prop.startsWith('border-') && decl.prop.endsWith('radius')) {
        decl.value = decl.value.replace(/calc\(infinity \* 1px\)|2147483647px/g, '9999px')
      }
      if (
        decl.prop === 'display' &&
        decl.parent.type === 'rule' &&
        selectorParser()
          .astSync(decl.parent.selector)
          .nodes.some(selector => structure(selector) === structure(hiddenSelector))
      ) {
        decl.important = false
      }
      if (
        decl.prop === 'transition-property' &&
        (decl.value.includes('--tw-gradient-from') ||
          decl.value.replace(/\s/g, '') === 'transform,translate,scale,rotate')
      ) {
        decl.value = decl.value
          .split(',')
          .map(value => value.trim())
          .filter(
            value =>
              ![
                'outline-color',
                '--tw-gradient-from',
                '--tw-gradient-via',
                '--tw-gradient-to',
                'translate',
                'scale',
                'rotate',
                '-webkit-backdrop-filter',
                'display',
                'content-visibility',
                'overlay',
                'pointer-events',
              ].includes(value)
          )
          .join(', ')
      }
    })
    unwrapLayers(root)
  },
})
module.exports.postcss = true
