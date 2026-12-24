// Ported from obsidian-latex-suite (MIT).
//
// Source: https://github.com/artisticat1/obsidian-latex-suite
// Path:   src/snippets/tabstop.ts (TabstopGroup, tabstopSpecsToTabstopGroups),
//         src/snippets/codemirror/tabstops_state_field.ts (state field,
//         decorations, next/previous tabstop)
// Commit: 734110a4cee5ced5d253395ff2e31703a608eb21 (v1.14.5)
// Copyright (c) 2022 artisticat1 — see THIRD_PARTY_NOTICES.md.
// MIT-licensed project file (not derived from DeepTutor sources).
//
// Local changes: one flat list of groups instead of nested tabstops, no
// per-group colouring, no undo-integration (`undidStartSnippet`), no embedding
// bookkeeping — the field is cleared as soon as the cursor leaves the snippet,
// which is all a composer needs.

import { StateEffect, StateField } from "@codemirror/state";
import {
  Decoration,
  EditorView,
  WidgetType,
  type DecorationSet,
} from "@codemirror/view";

import type { SnippetExpansion, TabstopSpec } from "./types";

export interface TabstopRange {
  from: number;
  to: number;
}

/** Tabstops sharing one index — `$1` may appear twice in a template. */
export interface TabstopGroup {
  ranges: TabstopRange[];
}

export const setTabstopsEffect = StateEffect.define<TabstopGroup[]>();
export const clearTabstopsEffect = StateEffect.define<null>();

const tabstopMark = Decoration.mark({ class: "cm-latex-tabstop" });

class EmptyTabstopWidget extends WidgetType {
  toDOM(): HTMLElement {
    const marker = document.createElement("span");
    marker.className = "cm-latex-tabstop-empty";
    return marker;
  }
}

const emptyTabstopMarker = Decoration.widget({
  widget: new EmptyTabstopWidget(),
  side: 1,
});

export const tabstopField = StateField.define<TabstopGroup[]>({
  create: () => [],

  update(groups, transaction) {
    let next = groups.map((group) => ({
      ranges: group.ranges.map((range) => ({
        // An insertion exactly at a stop's boundary belongs to that stop: the
        // start stays put and the end follows the typed text. With the default
        // association a character typed into an empty stop collapsed it to a
        // point behind the caret, which ended the snippet after one keystroke.
        from: transaction.changes.mapPos(range.from, -1),
        to: transaction.changes.mapPos(range.to, 1),
      })),
    }));

    for (const effect of transaction.effects) {
      if (effect.is(setTabstopsEffect)) next = effect.value;
      else if (effect.is(clearTabstopsEffect)) next = [];
    }

    // Moving the cursor out of the snippet ends it. The check is inclusive so
    // that typing the last character of a tabstop keeps the snippet alive.
    const selection = transaction.selection;
    if (selection && next.length > 0) {
      const stillInside = next.some((group) =>
        group.ranges.some(
          (range) =>
            selection.main.from <= range.to && selection.main.to >= range.from,
        ),
      );
      if (!stillInside) next = [];
    }

    return next;
  },

  provide: (field) =>
    EditorView.decorations.compute([field], (state) => {
      const ranges = state
        .field(field)
        .flatMap((group) => group.ranges)
        .sort((a, b) => a.from - b.from)
        .map((range) =>
          range.from === range.to
            ? emptyTabstopMarker.range(range.from)
            : tabstopMark.range(range.from, range.to),
        );
      return Decoration.set(ranges, true);
    }),
});

/**
 * Turn expansion-relative tabstops into ordered groups.
 *
 * Ordering is by index, so `$0` is the first stop — upstream's convention.
 */
export function groupTabstops(
  tabstops: readonly TabstopSpec[],
): TabstopRange[][] {
  const sorted = [...tabstops].sort(
    (a, b) => (a.index[0] ?? 0) - (b.index[0] ?? 0),
  );

  const groups: TabstopRange[][] = [];
  let currentIndex: number | null = null;

  for (const tabstop of sorted) {
    const index = tabstop.index[0] ?? 0;
    if (index !== currentIndex) {
      groups.push([]);
      currentIndex = index;
    }
    groups[groups.length - 1].push({ from: tabstop.from, to: tabstop.to });
  }

  return groups;
}

/**
 * Replace `from`–`to` with the expansion and put the cursor (or selection) on
 * its first tabstop.
 */
export function insertSnippet(
  view: EditorView,
  from: number,
  to: number,
  expansion: SnippetExpansion,
): void {
  const groups = groupTabstops(expansion.tabstops).map((ranges) => ({
    ranges: ranges.map((range) => ({
      from: from + range.from,
      to: from + range.to,
    })),
  }));

  view.dispatch({
    changes: { from, to, insert: expansion.insert },
    selection: groups.length
      ? selectionForGroup(groups[0])
      : { anchor: from + expansion.insert.length },
    effects: groups.length
      ? setTabstopsEffect.of(groups)
      : clearTabstopsEffect.of(null),
    userEvent: "input.complete",
  });
}

function selectionForGroup(group: TabstopGroup): { anchor: number; head: number } {
  const first = group.ranges[0];
  if (!first) return { anchor: 0, head: 0 };
  return { anchor: first.from, head: first.to };
}

/**
 * Move to the next (`direction` 1) or previous (-1) tabstop.
 *
 * Returns false when there is no snippet to navigate, so the caller can fall
 * through to tabout.
 */
export function moveToTabstop(
  view: EditorView,
  direction: 1 | -1,
): boolean {
  const groups = view.state.field(tabstopField);
  if (groups.length === 0) return false;

  const selection = view.state.selection.main;
  const current = groups.findIndex((group) =>
    group.ranges.some(
      (range) =>
        selection.from <= range.to && selection.to >= range.from,
    ),
  );

  const target = current === -1 ? 0 : current + direction;

  if (target < 0) {
    // Before the first stop: collapse the selection to the stop's start, end
    // the snippet, and let the caller's tabout step back over the delimiter.
    const first = groups[0]?.ranges[0];
    view.dispatch({
      selection: { anchor: first?.from ?? selection.from },
      effects: clearTabstopsEffect.of(null),
    });
    return false;
  }

  if (target >= groups.length) {
    // Past the last stop: put the caret at its end, end the snippet, and let
    // the caller's tabout step over the closing delimiter.
    const last = groups[groups.length - 1]?.ranges.at(-1);
    view.dispatch({
      selection: { anchor: last?.to ?? selection.to },
      effects: clearTabstopsEffect.of(null),
    });
    return false;
  }

  view.dispatch({ selection: selectionForGroup(groups[target]) });
  return true;
}
