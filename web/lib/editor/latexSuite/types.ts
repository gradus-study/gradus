// Ported from obsidian-latex-suite (MIT).
//
// Source: https://github.com/artisticat1/obsidian-latex-suite
// Path:   src/snippets/snippets.ts, src/snippets/tabstop.ts
// Commit: 734110a4cee5ced5d253395ff2e31703a608eb21 (v1.14.5)
// Copyright (c) 2022 artisticat1 — see THIRD_PARTY_NOTICES.md.
// MIT-licensed project file (not derived from DeepTutor sources).
//
// Trimmed to the string/regex snippet engine and
// tabstop jumping. See ./index.ts for the list of what was dropped.

/**
 * One tabstop inside a snippet expansion, relative to the start of the
 * inserted text.
 *
 * `index` is an array for parity with upstream, where a tabstop can be nested
 * inside another (`${1:outer ${2:inner}}`). This port flattens nesting, so the
 * array always has one element and `$0` is the *first* stop — upstream's
 * convention, which differs from LSP's `$0`-is-last.
 */
export interface TabstopSpec {
  index: number[];
  from: number;
  to: number;
}

/** A template after tabstop expansion: the text to insert, plus its stops. */
export interface SnippetExpansion {
  insert: string;
  tabstops: readonly TabstopSpec[];
}
