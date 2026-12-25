// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/message-branches.ts.
/**
 * Edit-branching tree helpers.
 *
 * The server stores all messages as a flat list per session, with
 * ``parent_message_id`` pointers — siblings share the same parent and
 * represent alternative continuations created by editing a user message.
 *
 * The UI shows a single linear path at a time. ``buildVisiblePath`` picks
 * that path from the flat list: starting at the root (parent = null), at
 * every branch point it follows ``selectedBranches[parent_id]`` if set,
 * otherwise it falls back to the child with the longest continuation. That
 * keeps an accidental short branch at an old node from hiding the rest of a
 * long conversation while still treating equally deep siblings as it did
 * before: the latest-created child wins, including an in-flight optimistic
 * message.
 */

export interface BranchMessage {
  id?: number
  parentMessageId?: number | null
}

const ROOT_KEY = 'null'

function parentKey(id: number | null | undefined): string {
  return id == null ? ROOT_KEY : String(id)
}

// Large offset that pushes every optimistic (negative-id) sibling above
// every persisted (positive-id) sibling without overflowing safe-integer
// arithmetic. ``Date.now()`` lives around 1.7e12 today, so 1e15 leaves
// ample headroom and stays well under ``Number.MAX_SAFE_INTEGER``.
const OPTIMISTIC_RANK_OFFSET = 1e15

function siblingRank(message: BranchMessage): number {
  // Optimistic, in-flight messages get a negative ``id`` on the client
  // (``-Date.now()``) and must be treated as the freshest sibling so the
  // bubble the user just submitted stays visible. Among optimistic rows,
  // the *more recent* one (more negative id) must rank higher so that a
  // second optimistic send doesn't get hidden by the first. Persisted
  // messages keep their natural id-ordered rank.
  const id = message.id ?? 0
  return id < 0 ? OPTIMISTIC_RANK_OFFSET - id : id
}

/** Parent key the visible-path walk should start from.
 *
 *  Normally that is the session root. A session can also arrive with no root
 *  message at all — legacy rows whose parent was deleted before turn deletion
 *  re-parented descendants, or local state in the instant after DELETE_TURN.
 *  Those rows are still real history, so the walk starts from the dangling
 *  parent of the oldest orphan rather than rendering a blank page (#912).
 */
function walkStartKey<T extends BranchMessage>(
  allMessages: T[],
  childrenByParent: Map<string, T[]>
): string {
  if ((childrenByParent.get(ROOT_KEY)?.length ?? 0) > 0) return ROOT_KEY

  const known = new Set<number>()
  for (const msg of allMessages) {
    if (msg.id !== undefined) known.add(msg.id)
  }
  const orphans = allMessages.filter(
    m => m.id !== undefined && m.parentMessageId != null && !known.has(m.parentMessageId)
  )
  // A pure cycle has no orphan entry point; fall back to the oldest message.
  const seeds = orphans.length > 0 ? orphans : allMessages.filter(m => m.id !== undefined)
  if (seeds.length === 0) return ROOT_KEY

  const oldest = seeds.reduce((a, b) => (siblingRank(b) < siblingRank(a) ? b : a))
  return parentKey(oldest.parentMessageId)
}

export interface SiblingInfo {
  /** Number of alternative branches at this point, including this one. */
  total: number
  /** 1-based index of the current branch in chronological order. */
  index: number
  /** All sibling message ids in chronological (creation) order. */
  siblingIds: number[]
  /** Parent message id (``null`` if at the session root). */
  parentId: number | null
}

export interface VisiblePathResult<T extends BranchMessage> {
  /** The flat message list to render, in chronological order. */
  messages: T[]
  /** Sibling info keyed by message id. Only present for messages whose
   *  parent has more than one child (i.e. branching points). */
  siblingsByMessageId: Map<number, SiblingInfo>
}

function downstreamDepth<T extends BranchMessage>(
  parentKey: string,
  childrenByParent: Map<string, T[]>,
  depthByParent: Map<string, number>,
  activeParents: Set<string>
): number {
  const cached = depthByParent.get(parentKey)
  if (cached !== undefined) return cached
  if (activeParents.has(parentKey)) return 0

  // A long transcript must not consume the JavaScript call stack. Compute
  // depths in postorder while retaining the same cycle guard and memoization.
  const frame = (key: string) => ({ key, children: childrenByParent.get(key) ?? [], index: 0, depth: 0 })
  const stack = [frame(parentKey)]
  activeParents.add(parentKey)
  while (stack.length) {
    const current = stack[stack.length - 1]
    const child = current.children[current.index++]
    if (!child) {
      stack.pop()
      activeParents.delete(current.key)
      depthByParent.set(current.key, current.depth)
      if (!stack.length) return current.depth
      const parent = stack[stack.length - 1]
      parent.depth = Math.max(parent.depth, 1 + current.depth)
      continue
    }
    if (child.id === undefined) {
      current.depth = Math.max(current.depth, 1)
      continue
    }
    const key = String(child.id)
    const depth = depthByParent.get(key)
    if (depth !== undefined || activeParents.has(key)) {
      current.depth = Math.max(current.depth, 1 + (depth ?? 0))
    } else {
      activeParents.add(key)
      stack.push(frame(key))
    }
  }
  return 0
}

export function buildVisiblePath<T extends BranchMessage>(
  allMessages: T[],
  selectedBranches: Record<string, number> | undefined
): VisiblePathResult<T> {
  // Group by parent.
  const childrenByParent = new Map<string, T[]>()
  for (const msg of allMessages) {
    if (msg.id === undefined) continue
    const key = parentKey(msg.parentMessageId)
    const arr = childrenByParent.get(key)
    if (arr) arr.push(msg)
    else childrenByParent.set(key, [msg])
  }
  for (const arr of childrenByParent.values()) {
    arr.sort((a, b) => siblingRank(a) - siblingRank(b))
  }

  const selection = selectedBranches ?? {}
  const visible: T[] = []
  const siblingsByMessageId = new Map<number, SiblingInfo>()
  const depthByParent = new Map<string, number>()
  const guard = new Set<string>()
  let currentParent = walkStartKey(allMessages, childrenByParent)
  // Bound the walk defensively against pathological data (loops).
  let safety = 10_000
  while (safety > 0) {
    safety -= 1
    if (guard.has(currentParent)) break
    guard.add(currentParent)
    const children = childrenByParent.get(currentParent)
    if (!children || children.length === 0) break

    let chosen: T
    if (children.length === 1) {
      chosen = children[0]
    } else {
      const selectedId = selection[currentParent]
      const selected =
        selectedId !== undefined ? children.find(c => c.id === selectedId) : undefined
      if (selected) {
        chosen = selected
      } else {
        chosen = children[0]
        let chosenDepth = -1
        for (const child of children) {
          const depth =
            child.id === undefined
              ? 1
              : 1 + downstreamDepth(String(child.id), childrenByParent, depthByParent, new Set())
          if (depth >= chosenDepth) {
            chosen = child
            chosenDepth = depth
          }
        }
      }
    }
    visible.push(chosen)

    if (children.length > 1 && chosen.id !== undefined) {
      const idx = children.findIndex(c => c.id === chosen.id)
      siblingsByMessageId.set(chosen.id, {
        total: children.length,
        index: idx + 1,
        siblingIds: children.map(c => c.id!).filter(id => id !== undefined),
        parentId: chosen.parentMessageId ?? null,
      })
    }

    if (chosen.id === undefined) break
    currentParent = String(chosen.id)
  }

  return { messages: visible, siblingsByMessageId }
}

/** Branch picks safe to persist — optimistic (negative) ids are client-only. */
export function persistedBranchSelections(
  selections: Record<string, number>
): Record<string, number> {
  const result: Record<string, number> = {}
  for (const [key, id] of Object.entries(selections)) {
    if (Number.isInteger(id) && id > 0) result[key] = id
  }
  return result
}

/** Selections that put ``leafId`` on the visible path. A choice is recorded
 *  only where its ancestors have siblings; every other choice is kept. */
export function selectPathTo(
  allMessages: BranchMessage[],
  selectedBranches: Record<string, number>,
  leafId: number
): Record<string, number> {
  const byId = new Map<number, BranchMessage>()
  const childCount = new Map<string, number>()
  for (const message of allMessages) {
    if (message.id === undefined) continue
    byId.set(message.id, message)
    const key = parentKey(message.parentMessageId)
    childCount.set(key, (childCount.get(key) ?? 0) + 1)
  }
  const result = { ...selectedBranches }
  const visited = new Set<number>()
  let current = byId.get(leafId)
  while (current?.id !== undefined && !visited.has(current.id)) {
    visited.add(current.id)
    const key = parentKey(current.parentMessageId)
    if ((childCount.get(key) ?? 0) > 1) result[key] = current.id
    current = current.parentMessageId == null ? undefined : byId.get(current.parentMessageId)
  }
  return result
}

/** The nearest message at or above ``id`` that the server has saved. */
export function nearestSavedId(
  allMessages: BranchMessage[],
  id: number | null | undefined
): number | null {
  const byId = new Map(allMessages.map(message => [message.id, message]))
  const visited = new Set<number>()
  let current = id ?? null
  while (current !== null && current < 0 && !visited.has(current)) {
    visited.add(current)
    current = byId.get(current)?.parentMessageId ?? null
  }
  return current !== null && current > 0 ? current : null
}

/** The newest of the ``seen`` messages below ``parentId``, in every version. */
export function newestSeenBelow(
  allMessages: BranchMessage[],
  seen: ReadonlySet<number>,
  parentId: number | null | undefined
): number {
  const below = new Set([parentKey(parentId)])
  let newest = 0
  let grew = true
  // Rows are normally in tree order, so one pass and a check are enough.
  while (grew) {
    grew = false
    for (const { id, parentMessageId } of allMessages) {
      if (id === undefined || below.has(String(id)) || !below.has(parentKey(parentMessageId))) continue
      below.add(String(id))
      grew = true
      if (seen.has(id)) newest = Math.max(newest, id)
    }
  }
  return newest
}

/** Whether the server saved this page's message under a parent the page did
 *  not expect, which means the page is missing turns sent from elsewhere. */
export function missedEarlierTurns(
  allMessages: (BranchMessage & { role: string })[],
  userMessageId: number,
  savedParentId: number | null
): boolean {
  if (savedParentId !== null && !allMessages.some(message => message.id === savedParentId)) {
    return true
  }
  const sent = [...allMessages]
    .reverse()
    .find(
      message =>
        message.role === 'user' &&
        message.id !== undefined &&
        (message.id === userMessageId || message.id < 0)
    )
  return sent !== undefined && nearestSavedId(allMessages, sent.parentMessageId) !== savedParentId
}

/** Select a freshly-created child at a branch point.
 *
 * Sending a message can create a sibling even when the parent previously had
 * only one visible child (notably message edits). Persisting that choice with
 * the optimistic id also lets reconcileTurnIds remap it to the server id.
 */
export function selectChildBranch(
  selectedBranches: Record<string, number>,
  parentId: number | null,
  childId: number
): Record<string, number> {
  return {
    ...selectedBranches,
    [parentKey(parentId)]: childId,
  }
}

/**
 * Find the most recent child id under ``parentId`` from a flat message
 * list. Used after an edit to auto-select the freshly persisted sibling.
 * Persisted (positive-id) rows only — optimistic in-flight rows aren't
 * useful as a persisted selection target.
 */
export function latestChildId(
  allMessages: BranchMessage[],
  parentId: number | null
): number | null {
  const key = parentKey(parentId)
  let best: number | null = null
  let bestId = 0
  for (const m of allMessages) {
    if (parentKey(m.parentMessageId) !== key) continue
    if (m.id === undefined || m.id <= 0) continue
    if (m.id > bestId) {
      bestId = m.id
      best = m.id
    }
  }
  return best
}

/**
 * Compute the parent id of the next message a user would send right now
 * given the currently-visible path. Returns the last visible message's
 * id (incl. optimistic in-flight rows whose ``id`` is a negative client
 * sentinel) so a follow-up message chains under the active branch even
 * when no server reload has reconciled real ids yet. ``null`` for an
 * empty session.
 */
export function tipMessageId(visible: BranchMessage[]): number | null {
  for (let i = visible.length - 1; i >= 0; i -= 1) {
    const id = visible[i].id
    if (id !== undefined) return id
  }
  return null
}
