"use client";
// Modified by the Gradus project, 2026.

/**
 * What a passage selected in a reply can become.
 *
 * Two actions, kept apart because they go to different places: "Add to chat"
 * quotes the passage into the main composer (it rides the next message as an
 * attachment), and "Ask" opens a side chat with Dito about it. Either way the
 * passage arrives as a quote; nothing is sent
 * until the learner writes their question.
 */

import { useEffect } from "react";
import { MessagesSquare, TextQuote } from "lucide-react";
import { useTranslation } from "react-i18next";

export interface SelectionAnchor {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

const BAR_WIDTH = 232;
const BAR_HEIGHT = 36;
const EDGE = 12;
const GAP = 8;

/** Below the selection's last line, or above it when the bottom is near. */
function place(anchor: SelectionAnchor) {
  const left = Math.max(
    EDGE,
    Math.min(anchor.right - BAR_WIDTH, window.innerWidth - BAR_WIDTH - EDGE),
  );
  const below = anchor.bottom + GAP;
  const fitsBelow = below + BAR_HEIGHT <= window.innerHeight - EDGE;
  const top = fitsBelow ? below : Math.max(EDGE, anchor.top - BAR_HEIGHT - GAP);
  return { left, top };
}

export default function SelectionActions({
  anchor,
  onAddToChat,
  onAsk,
  onDismiss,
}: {
  anchor: SelectionAnchor;
  onAddToChat: () => void;
  onAsk: () => void;
  onDismiss: () => void;
}) {
  const { t } = useTranslation();
  const { left, top } = place(anchor);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      onDismiss();
    };
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, [onDismiss]);

  const segment =
    "inline-flex h-full items-center gap-1.5 px-2.5 text-[12.5px] font-medium transition-colors hover:bg-[color-mix(in_srgb,var(--background)_14%,transparent)] focus-visible:outline-hidden focus-visible:bg-[color-mix(in_srgb,var(--background)_18%,transparent)]";

  return (
    <div
      role="toolbar"
      aria-label={t("Selected text")}
      // Keep the selection: a press here must not collapse it before the click.
      onPointerDown={(event) => event.preventDefault()}
      className="fixed z-[45]"
      style={{ left, top, width: BAR_WIDTH }}
    >
      <div
        className="flex items-stretch overflow-hidden rounded-xl bg-[var(--foreground)] text-[var(--background)] shadow-lg"
        style={{ height: BAR_HEIGHT }}
      >
        <button
          type="button"
          onClick={onAddToChat}
          className={`${segment} flex-1 justify-center`}
        >
          <TextQuote size={14} strokeWidth={1.8} aria-hidden="true" />
          {t("Add to chat")}
        </button>
        <span
          aria-hidden="true"
          className="my-2 w-px bg-[color-mix(in_srgb,var(--background)_22%,transparent)]"
        />
        <button
          type="button"
          onClick={onAsk}
          className={`${segment} flex-1 justify-center`}
        >
          <MessagesSquare size={14} strokeWidth={1.8} aria-hidden="true" />
          {t("Ask Dito")}
        </button>
      </div>
    </div>
  );
}
