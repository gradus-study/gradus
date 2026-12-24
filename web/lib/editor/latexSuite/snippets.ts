// Ported from obsidian-latex-suite (MIT).
//
// Source: https://github.com/artisticat1/obsidian-latex-suite
// Path:   src/snippets/snippets.ts (StringSnippet.process, RegexSnippet.process,
//         parse.ts snippet normalisation), src/default_snippets.js (subset)
// Commit: 734110a4cee5ced5d253395ff2e31703a608eb21 (v1.14.5)
// Copyright (c) 2022 artisticat1 — see THIRD_PARTY_NOTICES.md.
// MIT-licensed project file (not derived from DeepTutor sources).
//
// Local changes, keeping the engine and dropping the plugin:
//  - no snippet files, no `require("latex-suite")`, no function replacements —
//    every replacement is a static template, so no user-supplied JavaScript can
//    run;
//  - no trigger keys, visual (selection) snippets, `triggerAfter`, environment
//    exclusion lists, snippet variables or per-snippet options: the caller only
//    feeds snippets text typed inside a formula;
//  - the built-in list is a fixed subset of upstream's default snippets.

import { expandSnippetTemplate } from "./template";
import type { SnippetExpansion } from "./types";

export interface SnippetDefinition {
  /**
   * A string matched at the end of the text before the cursor, or a regex
   * anchored there. Groups in a regex trigger feed `[[0]]`, `[[1]]`… in the
   * replacement.
   */
  trigger: string | RegExp;
  /** Template: `$0`–`$9` and `${n:default}` are tabstops, `[[n]]` captures. */
  replacement: string;
  description?: string;
}

export interface CompiledSnippet {
  regex: RegExp;
  replacement: string;
  description?: string;
}

export interface SnippetMatch {
  /** Index in the matched text where the trigger starts. */
  from: number;
  expansion: SnippetExpansion;
}

/**
 * Greek letters, as upstream writes them (`@a` for `\alpha`, and `:` for the
 * variant forms). Kept as a list so the mapping is readable and reviewable.
 */
const GREEK_SNIPPETS: readonly SnippetDefinition[] = [
  { trigger: "@a", replacement: "\\alpha" },
  { trigger: "@b", replacement: "\\beta" },
  { trigger: "@g", replacement: "\\gamma" },
  { trigger: "@G", replacement: "\\Gamma" },
  { trigger: "@d", replacement: "\\delta" },
  { trigger: "@D", replacement: "\\Delta" },
  { trigger: "@e", replacement: "\\epsilon" },
  { trigger: ":e", replacement: "\\varepsilon" },
  { trigger: "@z", replacement: "\\zeta" },
  { trigger: "@t", replacement: "\\theta" },
  { trigger: "@T", replacement: "\\Theta" },
  { trigger: ":t", replacement: "\\vartheta" },
  { trigger: "@i", replacement: "\\iota" },
  { trigger: "@k", replacement: "\\kappa" },
  { trigger: "@l", replacement: "\\lambda" },
  { trigger: "@L", replacement: "\\Lambda" },
  { trigger: "@m", replacement: "\\mu" },
  { trigger: "@n", replacement: "\\nu" },
  { trigger: "@x", replacement: "\\xi" },
  { trigger: "@X", replacement: "\\Xi" },
  { trigger: "@p", replacement: "\\pi" },
  { trigger: "@P", replacement: "\\Pi" },
  { trigger: "@r", replacement: "\\rho" },
  { trigger: "@s", replacement: "\\sigma" },
  { trigger: "@S", replacement: "\\Sigma" },
  { trigger: "@u", replacement: "\\upsilon" },
  { trigger: "@U", replacement: "\\Upsilon" },
  { trigger: "@f", replacement: "\\phi" },
  { trigger: "@F", replacement: "\\Phi" },
  { trigger: "@c", replacement: "\\chi" },
  { trigger: "@y", replacement: "\\psi" },
  { trigger: "@Y", replacement: "\\Psi" },
  { trigger: "@o", replacement: "\\omega" },
  { trigger: "@O", replacement: "\\Omega" },
];

/**
 * The fixed built-in list. Ordered: regex triggers that would otherwise be
 * shadowed by a shorter string trigger come first.
 */
const BUILT_IN_DEFINITIONS: readonly SnippetDefinition[] = [
  // Accents applied to the letter just typed (`xhat` → `\hat{x}`).
  { trigger: /([a-zA-Z])ddot/, replacement: "\\ddot{[[0]]}" },
  { trigger: /([a-zA-Z])hat/, replacement: "\\hat{[[0]]}" },
  { trigger: /([a-zA-Z])bar/, replacement: "\\bar{[[0]]}" },
  { trigger: /([a-zA-Z])dot/, replacement: "\\dot{[[0]]}" },
  { trigger: /([a-zA-Z])tilde/, replacement: "\\tilde{[[0]]}" },
  { trigger: /([a-zA-Z])und/, replacement: "\\underline{[[0]]}" },
  { trigger: /([a-zA-Z])vec/, replacement: "\\vec{[[0]]}" },

  // Fractions, powers, subscripts.
  { trigger: "//", replacement: "\\frac{$0}{$1}$2" },
  { trigger: "sr", replacement: "^{2}" },
  { trigger: "cb", replacement: "^{3}" },
  { trigger: "rd", replacement: "^{$0}$1" },
  { trigger: "_", replacement: "_{$0}$1" },
  { trigger: "invs", replacement: "^{-1}" },
  { trigger: "sq", replacement: "\\sqrt{ $0 }$1" },

  // Sums, products, limits, integrals.
  { trigger: "sum", replacement: "\\sum" },
  { trigger: "prod", replacement: "\\prod" },
  { trigger: "lim", replacement: "\\lim_{ ${0:n} \\to ${1:\\infty} } $2" },
  { trigger: "dint", replacement: "\\int_{${0:0}}^{${1:1}} $2 \\, d${3:x} $4" },
  { trigger: "oinf", replacement: "\\int_{0}^{\\infty} $0 \\, d${1:x} $2" },
  { trigger: "infi", replacement: "\\int_{-\\infty}^{\\infty} $0 \\, d${1:x} $2" },
  { trigger: "ddt", replacement: "\\frac{d}{dt} " },
  { trigger: "par", replacement: "\\frac{ \\partial ${0:y} }{ \\partial ${1:x} } $2" },

  // Operators and relations.
  { trigger: "xx", replacement: "\\times" },
  { trigger: "**", replacement: "\\cdot" },
  { trigger: "+-", replacement: "\\pm" },
  { trigger: "-+", replacement: "\\mp" },
  { trigger: "...", replacement: "\\dots" },
  { trigger: "nabl", replacement: "\\nabla" },
  { trigger: "ooo", replacement: "\\infty" },
  { trigger: "===", replacement: "\\equiv" },
  { trigger: "!=", replacement: "\\neq" },
  { trigger: ">=", replacement: "\\geq" },
  { trigger: "<=", replacement: "\\leq" },
  { trigger: ">>", replacement: "\\gg" },
  { trigger: "<<", replacement: "\\ll" },
  { trigger: "simm", replacement: "\\sim" },
  { trigger: "prop", replacement: "\\propto" },
  { trigger: "->", replacement: "\\to" },
  { trigger: "!>", replacement: "\\mapsto" },
  { trigger: "=>", replacement: "\\implies" },
  { trigger: "=<", replacement: "\\impliedby" },

  // Sets, number systems, text.
  { trigger: "inn", replacement: "\\in" },
  { trigger: "notin", replacement: "\\not\\in" },
  { trigger: "sub=", replacement: "\\subseteq" },
  { trigger: "sup=", replacement: "\\supseteq" },
  { trigger: "eset", replacement: "\\emptyset" },
  { trigger: "RR", replacement: "\\mathbb{R}" },
  { trigger: "NN", replacement: "\\mathbb{N}" },
  { trigger: "ZZ", replacement: "\\mathbb{Z}" },
  { trigger: "QQ", replacement: "\\mathbb{Q}" },
  { trigger: "CC", replacement: "\\mathbb{C}" },

  { trigger: "pmod", replacement: "\\pmod{${0:n}}$1" },
  { trigger: "text", replacement: "\\text{$0}$1" },

  ...GREEK_SNIPPETS,
];

/** Trim a caller-supplied regex down to something `exec`-able in place. */
function anchoredEnd(trigger: RegExp): RegExp {
  const flags = trigger.flags.replace(/[gy]/g, "");
  return new RegExp(`(?:${trigger.source})$`, flags);
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export function compileSnippets(
  definitions: readonly SnippetDefinition[] = BUILT_IN_DEFINITIONS,
): CompiledSnippet[] {
  return definitions.map((definition) => ({
    regex:
      typeof definition.trigger === "string"
        ? new RegExp(`${escapeRegExp(definition.trigger)}$`)
        : anchoredEnd(definition.trigger),
    replacement: definition.replacement,
    description: definition.description,
  }));
}

export const BUILT_IN_SNIPPETS: readonly CompiledSnippet[] = compileSnippets();

/**
 * The first snippet whose trigger ends at the end of `text`, expanded.
 *
 * `text` is everything typed inside the current formula before the cursor plus
 * the character that triggered this call — the caller replaces from
 * `from` up to the cursor with the expansion.
 */
export function matchSnippet(
  text: string,
  snippets: readonly CompiledSnippet[] = BUILT_IN_SNIPPETS,
): SnippetMatch | null {
  for (const snippet of snippets) {
    snippet.regex.lastIndex = 0;
    const match = snippet.regex.exec(text);
    // An empty match would replace nothing and fire again on the next key.
    if (!match || match[0].length === 0) continue;

    return {
      from: match.index,
      expansion: expandSnippetTemplate(snippet.replacement, {
        match: match.slice(1),
        groups: { ...(match.groups ?? {}) },
      }),
    };
  }
  return null;
}
