"use client";

// MIT-licensed project file (not derived from DeepTutor sources).
//
// The sidebar's Compose tab is shared by the chat page's composer and by
// composers rendered inside the panel itself (quiz follow-ups and side chats).
// This context lets the in-panel composer open that tab without importing
// SessionViewerPanel, which renders it and would create a cycle.

import { createContext, useContext } from "react";

/** The chat page's inline composer. Other composers name themselves. */
export const mainComposeOwner = "main";

/**
 * The panel's one Compose tab, reported without collapsing it to a boolean.
 *
 * ``open`` says a tab exists, ``owner`` whose draft it carries, and
 * ``active`` whether the panel is showing it right now. The distinction
 * matters: a composer whose tab merely stopped being the visible one (or
 * was claimed by another composer) still owns the draft and must not pull
 * the caret back into a hidden inline editor.
 */
export interface ComposeTabState {
  open: boolean;
  owner: string | null;
  active: boolean;
}

export const noComposeTab: ComposeTabState = {
  open: false,
  owner: null,
  active: false,
};

/** The composer identity for a composer rendered inside a follow-up tab. */
export function composeOwnerForQuestion(questionKey: string): string {
  return `followup:${questionKey}`;
}

/** This composer's draft lives in the tab (whether or not it is visible). */
export function composeTabOwnedBy(
  tab: ComposeTabState,
  owner: string,
): boolean {
  return tab.open && tab.owner === owner;
}

/** The panel is displaying this composer's draft right now. */
export function composeTabShowing(
  tab: ComposeTabState,
  owner: string,
): boolean {
  return composeTabOwnedBy(tab, owner) && tab.active;
}

export interface ComposeTabContextValue {
  /** A Compose tab exists in this panel (whatever tab is visible). */
  open: boolean;
  /** Which composer owns the draft, when the tab exists. */
  owner: string | null;
  /** The Compose tab is the panel's visible tab. */
  active: boolean;
  /** The tab body a composer portals its editor into. */
  host: HTMLDivElement | null;
  openComposeTab: (owner: string) => void;
  closeComposeTab: () => void;
  /** Close the whole panel (phones show it as a full-screen sheet). */
  closePanel: () => void;
}

export const ComposeTabContext = createContext<ComposeTabContextValue | null>(
  null,
);

/** Read the panel's Compose tab from a composer rendered inside one of its
 *  tabs. Null outside a panel, which keeps full-page surfaces free of the
 *  expand control. */
export function useComposeTab(): ComposeTabContextValue | null {
  return useContext(ComposeTabContext);
}
