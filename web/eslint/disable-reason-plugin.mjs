// MIT-licensed project file (not derived from DeepTutor sources).
// Parsed comments keep strings and template literals out of exemption validation.
const plugin = {
  rules: {
    'require-disable-reason': {
      meta: {
        type: 'problem',
        schema: [],
        messages: {
          reason:
            'Use // eslint-disable-next-line <rule> -- <reason>; explain why this test needs a real clock, wait or random value.',
        },
      },
      create(context) {
        return {
          Program() {
            for (const comment of context.sourceCode.getAllComments()) {
              const directive = /^\s*eslint-disable(?:-next-line|-line)?\b([\s\S]*)$/.exec(
                comment.value
              )
              if (!directive) continue
              const [rules, ...reason] = directive[1].split(/\s--\s/)
              if (rules.trim() && !/\bno-restricted-(?:syntax|properties)\b/.test(rules)) continue
              if (!reason.join(' -- ').trim()) {
                context.report({ loc: comment.loc, messageId: 'reason' })
              }
            }
          },
        }
      },
    },
  },
}

export default plugin
