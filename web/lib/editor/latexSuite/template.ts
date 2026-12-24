// Ported from obsidian-latex-suite (MIT).
//
// Source: https://github.com/artisticat1/obsidian-latex-suite
// Path:   src/snippets/luasnip_api/node.ts (SnippetStringNode.expandCaptures,
//         SnippetStringNode.expandTabstops, BaseNode.applyInsert)
// Commit: 734110a4cee5ced5d253395ff2e31703a608eb21 (v1.14.5)
// Copyright (c) 2022 artisticat1 — see THIRD_PARTY_NOTICES.md.
// MIT-licensed project file (not derived from DeepTutor sources).
//
// Local change: upstream builds a small node tree and then walks it to compute
// offsets; this port computes the same offsets in a single pass over the
// template, because nothing else here needs the tree.

import type { SnippetExpansion, TabstopSpec } from "./types";

/**
 * Values a regex trigger's capture groups contribute to its template.
 *
 * `match[n]` is capture group `n + 1` (upstream's indexing, which is why a
 * template says `[[0]]` for the first group). `groups` holds named captures.
 */
export interface SnippetCaptures {
  match: string[];
  groups: Record<string, string>;
}

export const EMPTY_CAPTURES: SnippetCaptures = { match: [], groups: {} };

/** `[[0]]` — replaced by capture group 1 before tabstops are resolved. */
const CAPTURE_PLACEHOLDER_RE = /\[\[(\d+)\]\]/g;
/** `$1`, or `${1:default}` — a tabstop and its selected placeholder text. */
const TABSTOP_RE = /\$(\d)|\$\{(\d+):([^}]*)\}/g;

/**
 * Expand a snippet template into the string to insert and its tabstops.
 *
 * Unknown capture references are left verbatim (upstream behaviour: a template
 * may be shared between a string trigger and a regex trigger).
 */
export function expandSnippetTemplate(
  template: string,
  captures: SnippetCaptures = EMPTY_CAPTURES,
): SnippetExpansion {
  const expanded = expandCaptures(template, captures);
  const tabstops: TabstopSpec[] = [];
  let insert = "";
  let last = 0;

  for (const match of expanded.matchAll(TABSTOP_RE)) {
    const start = match.index ?? 0;
    insert += expanded.slice(last, start);

    const index = Number(match[1] ?? match[2]);
    const placeholder = match[3] ?? "";
    tabstops.push({
      index: [index],
      from: insert.length,
      to: insert.length + placeholder.length,
    });
    insert += placeholder;
    last = start + match[0].length;
  }

  insert += expanded.slice(last);
  return { insert, tabstops };
}

function expandCaptures(template: string, captures: SnippetCaptures): string {
  return template.replace(
    CAPTURE_PLACEHOLDER_RE,
    (placeholder: string, index: string) => {
      const group = captures.match[Number(index)];
      return group === undefined ? placeholder : group;
    },
  );
}
