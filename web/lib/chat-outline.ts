// Modified by the Gradus project, 2026.
/**
 * Turn-navigator model — "where did I ask that?" for long transcripts.
 *
 * A chat outline is one entry per *user* turn on the currently-visible
 * branch, carrying just enough to render a rail tick plus its hover
 * preview: the question text, the opening of the reply it produced, and
 * a relative weight used to size the tick.
 *
 * Everything here is pure so the navigator's behaviour is testable
 * without a DOM: the only coupling to the rendered transcript is
 * ``turnAnchorKey``, which this module and the transcript use to agree on
 * a stable ``data-turn-key`` per row.
 */

import type { MessageItem } from "@/features/chat/ChatStateAdapter";
import type { StreamEvent } from "@/features/chat/model/protocol";
import { buildVisiblePath } from "@/lib/message-branches";
import { toolResultPayload } from "@/lib/tool-event";

/**
 * Backend grounding the user never typed (quiz scoring hand-off). It is
 * filtered from the bubble list in ``UserMessage``, so it must not earn
 * a tick either.
 */
const SYNTHETIC_USER_PREFIX = "[Quiz Performance]";

/**
 * A backend-synthesised quiz hand-off. ``UserMessage`` renders nothing for
 * it, so it has no ``data-turn-key`` row anchor and must stay out of both the
 * outline and search — otherwise a match points at a row that cannot be
 * scrolled to.
 */
export function isSyntheticUserMessage(
  message: Pick<MessageItem, "role" | "content">,
): boolean {
  return (
    message.role === "user" &&
    message.content.startsWith(SYNTHETIC_USER_PREFIX)
  );
}

export interface ChatOutlineEntry {
  /**
   * Unique entry identity. A question is the row anchor itself; a card
   * tick appends its kind. Jump targets are `anchorOfTick(key)`.
   */
  key: string;
  /** Unique rail identity, falling back to ``key``. */
  tickKey?: string;
  messageId?: number;
  /** Position in the visible path (the ``index`` prop of ``UserMessage``). */
  index: number;
  /** 1-based question number, as counted by the user. */
  ordinal: number;
  /** The question, flattened to a single line. */
  title: string;
  /** Opening of the assistant reply this question produced ("" if none). */
  reply: string;
  capability?: string;
  /** 0..1, question length relative to the longest one in this session. */
  weight: number;
  /**
   * What the rail tick stands for. A card marks an assistant row that
   * carried practice or a grade review. Defaults to ``question``.
   */
  kind?: "question" | "card";
}

export interface ChatOutlineOptions {
  /**
   * Drop practice/grade ticks, leaving one entry per question.
   * The question navigator's "Jump to a question" list numbers its rows,
   * so a card (ordinal 0) would otherwise render as "0".
   */
  questionsOnly?: boolean;
}

/** Unique rail identity; the anchor it scrolls to is the id without suffix. */
export function tickKeyOf(
  entry: Pick<ChatOutlineEntry, "key" | "tickKey">,
): string {
  return entry.tickKey ?? entry.key;
}

/** The message anchor a rail tick points at. */
export function anchorOfTick(tick: string): string {
  return tick.replace(/:card$/, "");
}

/** Questions are the only ticks Alt+↑/↓ walks. */
export function isQuestionTick(tick: string): boolean {
  return !tick.endsWith(":card");
}

/**
 * The question anchor an Alt+arrow step should land on.
 *
 * ``null`` means "there is no next question, go to the live end". The active
 * tick may be a practice card in the middle of a turn; in that case stepping
 * walks to the question on the requested side rather than treating the
 * non-question tick as "not found" and jumping to the last question.
 */
export function questionJumpAnchor(
  ticks: readonly string[],
  activeTick: string | null,
  direction: "up" | "down",
): string | null {
  const questionIndexes: number[] = [];
  ticks.forEach((tick, index) => {
    if (isQuestionTick(tick)) questionIndexes.push(index);
  });
  if (!questionIndexes.length) return null;

  const activeIndex = activeTick ? ticks.indexOf(activeTick) : -1;
  if (direction === "up") {
    if (activeIndex < 0) {
      return anchorOfTick(ticks[questionIndexes[questionIndexes.length - 1]]);
    }
    for (let index = questionIndexes.length - 1; index >= 0; index -= 1) {
      if (questionIndexes[index] < activeIndex) {
        return anchorOfTick(ticks[questionIndexes[index]]);
      }
    }
    return anchorOfTick(ticks[questionIndexes[0]]);
  }

  if (activeIndex < 0) return null;
  for (const index of questionIndexes) {
    if (index > activeIndex) return anchorOfTick(ticks[index]);
  }
  return null;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function eventCarries(event: StreamEvent, key: string): boolean {
  const metadata = asRecord(event.metadata);
  if (!metadata) return false;
  return (
    metadata[key] !== undefined ||
    asRecord(metadata.tool_metadata)?.[key] !== undefined ||
    toolResultPayload(metadata, key) !== undefined
  );
}

/**
 * Whether this assistant row carries a practice card or a grade review.
 *
 * Practice cards are the existing `mastery_question` tool payload; the grade
 * half may arrive as `grade_review` or the older `mastery_grade`. All three
 * are read through their event metadata, exactly where the cards themselves
 * are stored.
 */
export function messageHasPracticeOrGradeCard(
  message: Pick<MessageItem, "events">,
): boolean {
  return (message.events ?? []).some((event) => {
    const type = text(event.type).toLowerCase();
    const metadata = asRecord(event.metadata);
    return (
      type === "practice_card" ||
      type === "grade_review" ||
      type === "mastery_question" ||
      eventCarries(event, "practice_card") ||
      eventCarries(event, "grade_review") ||
      eventCarries(event, "mastery_question") ||
      eventCarries(event, "mastery_grade") ||
      text(metadata?.call_kind) === "practice_card_emitted" ||
      text(metadata?.call_kind) === "grade_review_emitted"
    );
  });
}

/**
 * Stable DOM key for a message bubble. Persisted rows key off their
 * server id; an optimistic (negative-id) or id-less row falls back to
 * its position, which is stable for as long as it is on screen.
 */
export function turnAnchorKey(
  message: Pick<MessageItem, "id">,
  index: number,
): string {
  return message.id != null ? `m${message.id}` : `i${index}`;
}

/**
 * Flatten markdown to a single line of readable prose.
 *
 * This is a preview, not a renderer: fenced code, images, tables and
 * link targets carry no signal at 12 px in a 300 px card, so they are
 * dropped rather than escaped. Search passes ``keepCode`` because code the
 * reader can see must be findable, even though it is noise in a preview.
 * Order matters — block constructs are removed before inline ones so their
 * markers don't survive as debris.
 */
export function plainTextPreview(
  markdown: string,
  maxLength = 160,
  options: { keepCode?: boolean } = {},
): string {
  if (!markdown) return "";
  let text = markdown;
  const codeBlocks: string[] = [];
  const stashCode = (code: string) => {
    codeBlocks.push(code);
    return `\u0000${codeBlocks.length - 1}\u0000`;
  };
  // Block level.
  if (options.keepCode) {
    // Keep the code itself, not the fence or its language hint. It is
    // stashed so the inline clean-up below cannot eat code punctuation.
    text = text.replace(
      /```[^\n]*\n?([\s\S]*?)(?:```|$)/g,
      (_match, code: string) => stashCode(code),
    );
    text = text.replace(
      /~~~[^\n]*\n?([\s\S]*?)(?:~~~|$)/g,
      (_match, code: string) => stashCode(code),
    );
  } else {
    text = text.replace(/```[\s\S]*?(?:```|$)/g, " ");
    text = text.replace(/~~~[\s\S]*?(?:~~~|$)/g, " ");
  }
  text = text.replace(/^\s{0,3}(?:[-*_]\s*){3,}$/gm, " ");
  text = text.replace(/^\s{0,3}>+\s?/gm, "");
  text = text.replace(/^\s{0,3}#{1,6}\s+/gm, "");
  text = text.replace(/^\s{0,3}(?:[-*+]|\d+[.)])\s+/gm, "");
  // Inline.
  text = text.replace(/!\[[^\]]*\]\([^)]*\)/g, " ");
  text = text.replace(/\[([^\]]*)\]\([^)]*\)/g, "$1");
  text = text.replace(/<[^>\n]{1,120}>/g, " ");
  text = text.replace(/`([^`]*)`/g, "$1");
  text = text.replace(/(\*\*|__|~~)(.*?)\1/g, "$2");
  text = text.replace(/(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])/g, "$1");
  // Artifact / citation annotations the renderer consumes invisibly.
  text = text.replace(/\[\^[^\]]*\]/g, " ");
  text = text.replace(/\{\{[^}]*\}\}/g, " ");
  if (codeBlocks.length) {
    text = text.replace(
      /\u0000(\d+)\u0000/g,
      (_match, index: string) => codeBlocks[Number(index)] ?? "",
    );
  }
  text = text.replace(/\s+/g, " ").trim();
  if (text.length <= maxLength) return text;
  return `${text.slice(0, maxLength).trimEnd()}…`;
}

/**
 * One entry per user turn on the visible branch, in reading order.
 *
 * The walk mirrors ``ChatMessageList``: it runs over the same
 * ``buildVisiblePath`` result, so switching an edit branch reshapes the
 * rail exactly the way it reshapes the transcript, and indices line up
 * with the ``index`` prop each bubble receives.
 */
export function buildChatOutline(
  messages: MessageItem[],
  selectedBranches?: Record<string, number>,
  options: ChatOutlineOptions = {},
): ChatOutlineEntry[] {
  const { messages: visible } = buildVisiblePath(messages, selectedBranches);
  const entries: ChatOutlineEntry[] = [];
  let questionOrdinal = 0;

  for (let index = 0; index < visible.length; index += 1) {
    const msg = visible[index];
    if (msg.role === "user") {
      if (isSyntheticUserMessage(msg)) continue;
      const title = plainTextPreview(msg.content, 160);
      if (!title) continue;

      // The reply is the first assistant row before the next question.
      // Deep Research splits one question across two assistant turns and
      // the planning turn can be content-free, hence the scan.
      let reply = "";
      for (let j = index + 1; j < visible.length; j += 1) {
        const next = visible[j];
        if (next.role === "user") break;
        if (next.role !== "assistant") continue;
        const preview = plainTextPreview(next.content, 160);
        if (preview) {
          reply = preview;
          break;
        }
      }

      entries.push({
        key: turnAnchorKey(msg, index),
        messageId: msg.id,
        index,
        ordinal: ++questionOrdinal,
        title,
        reply,
        capability: msg.capability,
        weight: 0,
      });
      continue;
    }

    if (msg.role !== "assistant") continue;
    if (options.questionsOnly) continue;

    if (messageHasPracticeOrGradeCard(msg)) {
      const anchor = turnAnchorKey(msg, index);
      entries.push({
        key: `${anchor}:card`,
        tickKey: `${anchor}:card`,
        messageId: msg.id,
        index,
        ordinal: 0,
        title: plainTextPreview(msg.content, 160),
        reply: "",
        capability: msg.capability,
        weight: 0,
        kind: "card",
      });
    }
  }

  // Weight is relative *within the session* so the rail reads as a
  // fingerprint of this conversation rather than of some absolute scale.
  // Square-root compression keeps one long paste from flattening every
  // other tick to the minimum.
  const questions = entries.filter(
    (entry) => (entry.kind ?? "question") === "question",
  );
  const longest = questions.reduce(
    (max, entry) => Math.max(max, entry.title.length),
    0,
  );
  if (longest > 0) {
    for (const entry of questions) {
      entry.weight = Math.sqrt(entry.title.length / longest);
    }
  }
  for (const entry of entries) {
    if (entry.kind === "card") entry.weight = 0.45;
  }
  return entries;
}

/** Consecutive still frames that mean the smooth scroll has stopped. */
const SCROLL_CORRECTION_SETTLE_FRAMES = 2;
/** Give the smooth scroll time to begin before trusting a still scrollTop. */
const SCROLL_CORRECTION_MIN_FRAMES = 6;
/** Bounded watch window (~2s at 60fps) for a jump that never settles. */
const SCROLL_CORRECTION_MAX_FRAMES = 120;
/** Re-measure passes; containing blocks can settle more than once. */
const SCROLL_CORRECTION_MAX_PASSES = 3;
/** A later jump supersedes an earlier correction loop. */
const scrollCorrections = new WeakMap<HTMLElement, number>();
/** Fired when the app takes ownership of the scroll position again. */
export const CHAT_SCROLL_CANCEL_EVENT = "gradus:chat-scroll-cancel";

/**
 * Scroll a transcript to the user bubble represented by an outline entry.
 * Workspace shells own the auto-scroll pin, but the DOM lookup, offset, and
 * optional arrival flash must stay identical wherever the outline appears.
 */
export function scrollToChatTurn(
  container: HTMLElement | null,
  key: string,
  options: { topOffset?: number; flash?: boolean } = {},
): boolean {
  const target = container?.querySelector<HTMLElement>(
    `[data-turn-key="${key}"]`,
  );
  if (!container || !target) return false;
  // Keep the non-null form for the nested correction callbacks; TypeScript
  // does not carry a parameter narrowing into functions declared below.
  const root = container;

  const topOffset = options.topOffset ?? 0;
  const alignedTop = () => {
    const offset =
      target.getBoundingClientRect().top -
      root.getBoundingClientRect().top;
    return root.scrollTop + offset - topOffset;
  };

  const token = (scrollCorrections.get(root) ?? 0) + 1;
  scrollCorrections.set(root, token);
  const initialTop = root.scrollTop;
  const firstTarget = alignedTop();
  root.scrollTo({
    top: firstTarget,
    behavior: "smooth",
  });

  // Rows before the target use `content-visibility: auto`, so their heights
  // are estimates until they have been rendered once. The first pixel target
  // is therefore approximate, and the error grows with distance. Once the
  // smooth scroll stops, measure the target again and snap the remainder;
  // without this, a jump to an early turn in a long session lands short.
  if (typeof requestAnimationFrame === "function") {
    let frame = 0;
    let passes = 0;
    let stillFrames = 0;
    let lastTop = root.scrollTop;
    let previousTop = lastTop;
    let lastProgrammaticTop = firstTarget;
    let smoothTarget = firstTarget;
    const smoothDirection = Math.sign(firstTarget - initialTop);
    let smoothActive = true;
    let finished = false;
    const navigationKeys = new Set([
      "ArrowUp",
      "ArrowDown",
      "ArrowLeft",
      "ArrowRight",
      "PageUp",
      "PageDown",
      "Home",
      "End",
      " ",
      "Spacebar",
    ]);
    function removeListeners() {
      root.removeEventListener("wheel", cancel);
      root.removeEventListener("touchmove", cancel);
      root.removeEventListener("pointerdown", cancel);
      root.removeEventListener(CHAT_SCROLL_CANCEL_EVENT, cancel);
      root.removeEventListener("scroll", onScroll);
      window.removeEventListener("keydown", onKeyDown);
    }
    function finish() {
      if (finished) return;
      finished = true;
      removeListeners();
      if (scrollCorrections.get(root) === token) {
        scrollCorrections.delete(root);
      }
    }
    function cancel() {
      finish();
    }
    // A scrollbar drag fires `scroll` without the pointer events a click in
    // the content gets. Our own smooth pass moves toward ``smoothTarget``;
    // our own corrections land on ``lastProgrammaticTop``. Anything else is
    // the reader taking the scroll position back.
    function onScroll() {
      const top = root.scrollTop;
      if (Math.abs(top - lastProgrammaticTop) <= 1) {
        previousTop = top;
        return;
      }
      if (!smoothActive) {
        cancel();
        return;
      }
      const step = top - previousTop;
      previousTop = top;
      if (step === 0) return;
      const towardTarget =
        smoothDirection === 0 || Math.sign(step) === smoothDirection;
      const overshot =
        smoothDirection > 0
          ? top > smoothTarget + 1
          : smoothDirection < 0
            ? top < smoothTarget - 1
            : false;
      if (!towardTarget || overshot) cancel();
    }
    // Page/arrow/Home/End scrolling owns the position from the keypress on.
    // Keys typed into a field are navigation, not transcript scrolling.
    function onKeyDown(event: KeyboardEvent) {
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      if (!navigationKeys.has(event.key)) return;
      const target = event.target as HTMLElement | null;
      if (
        target?.isContentEditable ||
        target?.tagName === "INPUT" ||
        target?.tagName === "TEXTAREA" ||
        target?.tagName === "SELECT"
      ) {
        return;
      }
      cancel();
    }
    function tick() {
      if (finished || scrollCorrections.get(root) !== token) {
        finish();
        return;
      }
      frame += 1;
      const top = root.scrollTop;
      if (Math.abs(top - lastTop) < 1) stillFrames += 1;
      else {
        stillFrames = 0;
        lastTop = top;
      }
      if (
        frame >= SCROLL_CORRECTION_MIN_FRAMES &&
        stillFrames >= SCROLL_CORRECTION_SETTLE_FRAMES
      ) {
        const desired = alignedTop();
        if (passes >= SCROLL_CORRECTION_MAX_PASSES) {
          finish();
          return;
        }
        if (Math.abs(desired - top) <= 1) {
          finish();
          return;
        }
        passes += 1;
        smoothActive = false;
        smoothTarget = desired;
        lastProgrammaticTop = desired;
        previousTop = desired;
        root.scrollTo({ top: desired, behavior: "auto" });
        lastTop = desired;
        stillFrames = 0;
      }
      if (frame < SCROLL_CORRECTION_MAX_FRAMES) {
        requestAnimationFrame(tick);
      } else {
        finish();
      }
    }
    // A deliberate wheel/touch/pointer gesture owns the scroll position from
    // that moment on; never snap it back under the reader.
    root.addEventListener("wheel", cancel, { passive: true });
    root.addEventListener("touchmove", cancel, { passive: true });
    root.addEventListener("pointerdown", cancel);
    root.addEventListener(CHAT_SCROLL_CANCEL_EVENT, cancel);
    root.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("keydown", onKeyDown);
    requestAnimationFrame(tick);
  }

  if (options.flash) {
    const bubble =
      target.querySelector<HTMLElement>("[data-turn-bubble]") ?? target;
    bubble.classList.remove("turn-flash");
    // Force a reflow so choosing the same entry twice replays the animation.
    void bubble.offsetWidth;
    bubble.classList.add("turn-flash");
    window.setTimeout(() => bubble.classList.remove("turn-flash"), 1300);
  }
  return true;
}
