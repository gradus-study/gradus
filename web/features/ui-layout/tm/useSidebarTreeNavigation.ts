// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FocusEvent,
  type KeyboardEvent,
  type RefObject,
} from "react";

/** A visible node in the sidebar tree, in DOM order. */
export type SidebarTreeNode =
  | { kind: "course"; id: string; planning?: boolean }
  | { kind: "session"; id: string; parentId: string };

/**
 * Roving-focus keyboard handling for the sidebar's course tree (ARIA APG
 * tree view): each treeitem is one tab stop, with its row's "⋯" menu button
 * (and, on a course, its "+") as extra stops inside it; ↑/↓ move through courses and their
 * expanded conversations, →/← expand, collapse and enter or leave a course,
 * Space toggles a course or opens a conversation, and Enter opens the course
 * page or the conversation. The row's link is not a tab stop of its own, so
 * the arrows and Tab never land on two controls for the same conversation.
 * Nodes are addressed by their `data-tree-key`, so focus follows values
 * rather than DOM positions.
 */
export interface SidebarTreeNavigation {
  treeRef: RefObject<HTMLUListElement | null>;
  /** The node that owns the tree's roving tab stop. */
  tabIndexFor: (node: SidebarTreeNode) => 0 | -1;
  onItemFocus: (event: FocusEvent<HTMLElement>) => void;
  onItemKeyDown: (event: KeyboardEvent<HTMLElement>, node: SidebarTreeNode) => void;
}

/**
 * The node the tree last held, with the neighbours to fall back to when it
 * leaves the list: the sibling above it, then the course that held it.
 */
interface TreeAnchor {
  key: string;
  above?: string;
  parent?: string;
}

export function useSidebarTreeNavigation({
  nodes,
  isExpanded,
  onToggle,
  onActivateCourse,
  onActivateSession,
}: {
  nodes: readonly SidebarTreeNode[];
  isExpanded: (courseId: string) => boolean;
  onToggle: (courseId: string, open: boolean) => void;
  onActivateCourse: (courseId: string) => void;
  onActivateSession: (sessionId: string) => void;
}): SidebarTreeNavigation {
  const treeRef = useRef<HTMLUListElement>(null);
  const [anchor, setAnchor] = useState<TreeAnchor | null>(null);
  const keyOf = useCallback((node: SidebarTreeNode) => `${node.kind}:${node.id}`, []);
  const keys = useMemo(() => nodes.map(keyOf), [nodes, keyOf]);
  // Set once the focus lost with a node has been handed on, so a later render
  // does not pull it back while the abandoned node is still gone.
  const restored = useRef<string | null>(null);

  const focusKey = useCallback((key: string) => {
    const rows = treeRef.current?.querySelectorAll<HTMLElement>('[role="treeitem"]') ?? [];
    for (const row of rows) {
      if (row.dataset.treeKey === key) {
        row.focus();
        return;
      }
    }
  }, []);

  // The tab stop is the last node the tree held, or – once that node is gone
  // (its course folded, the conversation was deleted) – the sibling above it,
  // then the course that held it, then the first node.
  const currentKey = !anchor
    ? keys[0] ?? null
    : keys.includes(anchor.key)
      ? anchor.key
      : [anchor.above, anchor.parent].find((key) => key !== undefined && keys.includes(key)) ??
        keys[0] ??
        null;

  useEffect(() => {
    if (!anchor || keys.includes(anchor.key)) {
      restored.current = null;
      return;
    }
    if (restored.current === anchor.key) return;
    restored.current = anchor.key;
    if (!currentKey) return;
    // The folded row took the focus with it (the browser drops it to the page
    // body); hand that focus on with the tab stop. Focus elsewhere stays put.
    const focused = document.activeElement;
    const fromTree = focused === null || focused === document.body || Boolean(treeRef.current?.contains(focused));
    if (fromTree) focusKey(currentKey);
  }, [anchor, keys, currentKey, focusKey]);

  const onItemFocus = useCallback(
    (event: FocusEvent<HTMLElement>) => {
      // Focus on anything inside a row (its link, its "⋯") is the row's.
      const item =
        event.target instanceof Element ? event.target.closest<HTMLElement>('[role="treeitem"]') : null;
      const key = item?.dataset.treeKey;
      if (!key) return;
      const at = nodes.findIndex((node) => keyOf(node) === key);
      if (at < 0) return;
      const node = nodes[at];
      let above: string | undefined;
      for (let index = at - 1; index >= 0; index -= 1) {
        const candidate = nodes[index];
        if (node.kind === "session") {
          if (candidate.kind === "course") break;
          if (candidate.parentId === node.parentId) {
            above = keyOf(candidate);
            break;
          }
        } else if (candidate.kind === "course") {
          above = keyOf(candidate);
          break;
        }
      }
      setAnchor({
        key,
        above,
        parent: node.kind === "session" ? `course:${node.parentId}` : undefined,
      });
    },
    [nodes, keyOf],
  );

  const onItemKeyDown = useCallback(
    (event: KeyboardEvent<HTMLElement>, node: SidebarTreeNode) => {
      // Keys typed in a rename field or a menu belong to them; the row's link
      // leaves the tree's arrows alone, and Space/Enter on a button activate
      // that button. A keydown from a nested conversation row has already been
      // handled by that row.
      const target = event.target instanceof Element ? event.target : null;
      if (target?.closest('input, textarea, [role="menu"], [role="menuitem"]')) return;
      if (target?.closest('[role="treeitem"]') !== event.currentTarget) return;
      const fromButton = Boolean(target?.closest("button"));
      const at = nodes.findIndex((candidate) => keyOf(candidate) === keyOf(node));
      if (at < 0) return;
      switch (event.key) {
        case "ArrowDown":
          event.preventDefault();
          if (keys[at + 1]) focusKey(keys[at + 1]);
          return;
        case "ArrowUp":
          event.preventDefault();
          if (keys[at - 1]) focusKey(keys[at - 1]);
          return;
        case "Home":
          event.preventDefault();
          if (keys[0]) focusKey(keys[0]);
          return;
        case "End":
          event.preventDefault();
          if (keys[keys.length - 1]) focusKey(keys[keys.length - 1]);
          return;
        case "ArrowRight": {
          event.preventDefault();
          if (node.kind !== "course") return;
          if (!isExpanded(node.id)) {
            onToggle(node.id, true);
            return;
          }
          const firstChild = nodes[at + 1];
          if (firstChild?.kind === "session" && firstChild.parentId === node.id) {
            focusKey(keyOf(firstChild));
          }
          return;
        }
        case "ArrowLeft": {
          event.preventDefault();
          if (node.kind === "session") {
            const parentAt = nodes.findIndex(
              (candidate) => candidate.kind === "course" && candidate.id === node.parentId,
            );
            if (parentAt >= 0) focusKey(keys[parentAt]);
            return;
          }
          if (isExpanded(node.id)) {
            onToggle(node.id, false);
          }
          return;
        }
        case " ":
          if (fromButton) return;
          event.preventDefault();
          if (node.kind === "course") onToggle(node.id, !isExpanded(node.id));
          else onActivateSession(node.id);
          return;
        case "Enter":
          if (fromButton) return;
          event.preventDefault();
          if (node.kind === "course") {
            // A course still being planned has no page yet; Enter folds it like Space.
            if (node.planning) onToggle(node.id, !isExpanded(node.id));
            else onActivateCourse(node.id);
          } else onActivateSession(node.id);
          return;
        default:
      }
    },
    [nodes, keys, keyOf, focusKey, isExpanded, onToggle, onActivateCourse, onActivateSession],
  );

  const tabIndexFor = useCallback(
    (node: SidebarTreeNode) => (keyOf(node) === currentKey ? 0 : -1),
    [keyOf, currentKey],
  );

  return { treeRef, tabIndexFor, onItemFocus, onItemKeyDown };
}
