"use client";
// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The rendering half of "Export as PDF".
 *
 * The reply's Markdown is rendered through the shared pipeline — the same
 * KaTeX, highlighting and mermaid the reply shows — in a stage that is laid
 * out at the printed column's width but never shown, never read by a screen
 * reader and never found by find-in-page. Once its asynchronous pieces are
 * in, the markup goes to {@link ReplyPdfExporter}.
 *
 * It mounts inside the reply's own React tree so the stage renders with the
 * conversation's plugins, code theme and attachment context. Unmounting it —
 * the reader left the page, the reply went away — aborts the export, so no
 * dialog opens for a document nobody is looking at any more.
 */
import { useEffect, useRef, type CSSProperties } from "react";

import RichMarkdownRenderer from "@/components/common/RichMarkdownRenderer";

import type { ReplyTurn } from "./message-export";
import { PAGE, PAPER_TOKENS, ReplyPdfExporter, ReplyStage } from "./reply-pdf";

export interface ReplyPdfStageProps {
  turn: ReplyTurn;
  title: string;
  exportedAt: Date;
  language: string;
  questionLabel: string;
  /** Called once the browser has been handed the document. */
  onSettled: () => void;
}

/**
 * Off-screen but laid out at the width the reply will print at, and in paper
 * colours: mermaid reads its palette from this scope, so a diagram drawn for
 * the PDF keeps dark lines and text on white.
 */
const STAGE_STYLE = {
  position: "fixed",
  top: 0,
  left: "-20000px",
  width: `${PAGE.widthPx}px`,
  ...PAPER_TOKENS,
} as CSSProperties;

export function ReplyPdfStage({
  turn,
  title,
  exportedAt,
  language,
  questionLabel,
  onSettled,
}: ReplyPdfStageProps) {
  const hostRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const host = hostRef.current;
    const body = host?.querySelector<HTMLElement>("[data-reply-pdf-body]");
    if (!body) return;
    const controller = new AbortController();
    const stage = new ReplyStage(body);
    const exporter = new ReplyPdfExporter({
      title,
      question: turn.question,
      questionLabel,
      exportedAt,
      language,
    });
    void (async () => {
      try {
        await stage.settled(controller.signal);
        if (controller.signal.aborted) return;
        await exporter.print(stage.markup(), controller.signal);
      } catch {
        // A failed export leaves the reply exactly as it was.
      } finally {
        if (!controller.signal.aborted) onSettled();
      }
    })();
    return () => controller.abort();
  }, [turn.answer, turn.question, title, exportedAt, language, questionLabel, onSettled]);

  return (
    <div ref={hostRef} aria-hidden="true" inert data-diagram-palette="light" style={STAGE_STYLE}>
      <div data-reply-pdf-body>
        <RichMarkdownRenderer
          content={turn.answer}
          variant="prose"
          enableMath
          enableCode
          enableMermaid
          enableImages
          readinessMarkers
        />
      </div>
    </div>
  );
}
