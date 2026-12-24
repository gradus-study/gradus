// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useEffectEvent, useRef, useState } from "react";

import { newerBuild, onPageRefused, reloadAfterRefusal, reloadForBuild } from "@/lib/page-build";

import { useLearnerTouch, type TouchedConversation } from "./useLearnerTouch";

const CHECK_MS = 5 * 60 * 1000;
const RETRY_MS = 5_000;
/** Away in another tab this long, with the reply's end on screen. */
const AWAY_MS = 10_000;
/** Several parts can fail at once; one notice is enough for them. */
const TELL_AGAIN_MS = 60_000;

const EDITORS = [
  "textarea",
  "[contenteditable='true']",
  // Elsewhere inputs hold settings or the reader's page number.
  "[data-chat-scroll-root] input:is(:not([type]), [type='text'], [type='number'])",
];
/** Set on whatever a reload would cut short, such as a recording. */
const KEEP_PAGE = "[data-keep-page], [role='dialog'][aria-modal='true']";

/** Text or activity a reload would lose. The main composer saves its own text. */
function hasUnsavedWork(): boolean {
  if (document.querySelector(KEEP_PAGE)) return true;
  return Array.from(document.querySelectorAll<HTMLElement>(EDITORS.join())).some((editor) => {
    if (editor.closest("[data-main-composer]")) return false;
    const text = "value" in editor ? String(editor.value) : editor.textContent;
    return Boolean(text?.trim());
  });
}

export interface FreshPageOptions {
  /** The conversation on screen, to tell what was touched since it was opened. */
  conversation: TouchedConversation;
  /** A reply is running, or something is open or attached that is not saved. */
  isBusy: () => boolean;
  /** The transcript shows its end, where a reload opens it. */
  atEnd: boolean;
  /** Whether a refused message survives a reload; null until that is known. */
  refusedMessageSaved: boolean | null;
  /** Reloading did not help or would lose something; tell the learner. */
  onOutdated: () => void;
}

/**
 * Moves an open page to a newly deployed build without disturbing the learner.
 *
 * Switching conversations asks the web server for nothing, so a page could
 * otherwise stay on its old build for days. It reloads only a page the learner
 * has not touched: while nobody looks, or at once when the server no longer
 * accepts its messages or no longer has a part of the old build. When one of
 * those two happens to a touched page, the learner is told instead. Call
 * `messageSent` when the composer sends: what was touched before is then saved.
 */
export function useFreshPage({
  conversation,
  isBusy,
  atEnd,
  refusedMessageSaved,
  onOutdated,
}: FreshPageOptions): { messageSent: () => void } {
  const { touch, messageSent } = useLearnerTouch(conversation);
  const [offered, setOffered] = useState<string | null>(null);
  const [refusals, setRefusals] = useState(0);
  const settledRef = useRef(0);
  const toldAtRef = useRef<number | null>(null);

  const nothingOpen = useEffectEvent(() => !isBusy() && !hasUnsavedWork());
  const nothingToLose = useEffectEvent(() => touch.current === "none" && nothingOpen());
  const tell = useEffectEvent(() => {
    const now = Date.now();
    if (toldAtRef.current !== null && now - toldAtRef.current < TELL_AGAIN_MS) return;
    toldAtRef.current = now;
    onOutdated();
  });

  useEffect(() => {
    let alive = true;
    const check = async () => {
      const build = await newerBuild();
      if (alive && build) setOffered(build);
    };
    const onVisibility = () => void check();
    const onLoadError = async ({ target }: Event) => {
      const url =
        target instanceof HTMLScriptElement
          ? target.src
          : target instanceof HTMLLinkElement
            ? target.href
            : "";
      if (!url.includes("/_next/static/")) return;
      // The missing part may take the page down before the answer arrives.
      const safeBefore = nothingToLose();
      const build = await newerBuild();
      if (!build) return;
      if ((alive ? nothingToLose() : safeBefore) && reloadForBuild(build)) return;
      if (alive) setOffered(build);
      tell();
    };
    const timer = setInterval(onVisibility, CHECK_MS);
    document.addEventListener("visibilitychange", onVisibility);
    // Load errors do not bubble.
    window.addEventListener("error", onLoadError, true);
    return () => {
      alive = false;
      window.removeEventListener("error", onLoadError, true);
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, []);

  const mayReload = useEffectEvent(() => atEnd && nothingToLose());

  useEffect(() => {
    if (!offered) return;
    let awaySince = document.hidden ? Date.now() : null;
    const onVisibility = () => {
      awaySince = document.hidden ? (awaySince ?? Date.now()) : null;
    };
    document.addEventListener("visibilitychange", onVisibility);
    const timer = setInterval(() => {
      if (awaySince === null || Date.now() - awaySince < AWAY_MS || !mayReload()) return;
      if (reloadForBuild(offered)) clearInterval(timer);
    }, RETRY_MS);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [offered]);

  useEffect(() => onPageRefused(() => setRefusals((count) => count + 1)), []);

  const settleRefusal = useEffectEvent((saved: boolean) => {
    // The refused message itself is stored and comes back after the reload.
    const onlyWrote = touch.current !== "other" && nothingOpen();
    if (saved && onlyWrote && reloadAfterRefusal()) return;
    tell();
  });
  useEffect(() => {
    if (refusals === settledRef.current || refusedMessageSaved === null) return;
    settledRef.current = refusals;
    settleRefusal(refusedMessageSaved);
  }, [refusals, refusedMessageSaved]);

  return { messageSent };
}
