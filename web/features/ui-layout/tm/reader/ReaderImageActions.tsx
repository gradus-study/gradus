// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

// Copy and save the enlarged picture as PNG, in the lightbox
// toolbar. A picture in the page has no buttons over it: the browser's own menu
// copies and saves it.

import { useState, type CSSProperties } from "react";
import { Copy, Download, Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import { ReaderImagePng } from "@/lib/reader";

export interface ReaderImageActionsProps {
  /** The picture on screen; the export redraws exactly this element. */
  image: HTMLImageElement | null;
  /** The saved file's name, from `ReaderImagePng.fileName`. */
  fileName: string;
  /** The reader turns this into its short toast. */
  onMessage: (message: string) => void;
  className?: string;
  style?: CSSProperties;
}

export function ReaderImageActions({
  image,
  fileName,
  onMessage,
  className = "",
  style,
}: ReaderImageActionsProps) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState<"copy" | "save" | null>(null);

  const copy = async () => {
    if (!image || busy) return;
    setBusy("copy");
    try {
      await ReaderImagePng.copy(image);
      onMessage(t("Image copied"));
    } catch {
      onMessage(t("Could not copy the image"));
    } finally {
      setBusy(null);
    }
  };

  const save = async () => {
    if (!image || busy) return;
    setBusy("save");
    try {
      await ReaderImagePng.save(image, fileName);
      onMessage(t("Image saved"));
    } catch {
      onMessage(t("Could not save the image"));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div
      className={`tm-reader-image-actions flex items-center gap-1 rounded-lg border border-[var(--border)] bg-[var(--card)] p-1 shadow-sm ${className}`}
      style={style}
      role="group"
      aria-label={t("Image actions")}
    >
      <button
        type="button"
        onClick={copy}
        disabled={!image || busy !== null}
        aria-label={t("Copy image")}
        className="inline-flex h-8 w-8 items-center justify-center rounded-md text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--ring)] disabled:opacity-40"
      >
        {busy === "copy" ? (
          <Loader2 size={15} className="animate-spin" aria-hidden />
        ) : (
          <Copy size={15} strokeWidth={1.8} aria-hidden />
        )}
      </button>
      <button
        type="button"
        onClick={save}
        disabled={!image || busy !== null}
        aria-label={t("Save image")}
        className="inline-flex h-8 w-8 items-center justify-center rounded-md text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--ring)] disabled:opacity-40"
      >
        {busy === "save" ? (
          <Loader2 size={15} className="animate-spin" aria-hidden />
        ) : (
          <Download size={15} strokeWidth={1.8} aria-hidden />
        )}
      </button>
    </div>
  );
}
