"use client";
// Modified by the Gradus project, 2026.

import { Fragment, memo, useCallback, useMemo } from "react";
import dynamic from "next/dynamic";
import { useTutorPresentation } from "./presentation/PresentationContext";
import { isPlainPresentationText } from "@/core/answer/presentation/types";

import MarkdownRenderer from "@/components/common/MarkdownRenderer";
import ModelThinkingCard from "@/components/common/ModelThinkingCard";
import { useReaderTabOpener } from "@/context/ReaderTabContext";
import type { StreamEvent } from "@/core/turn/protocol";
import {
  hasVisibleMarkdownContent,
  repairChineseEmphasis,
  repairMalformedStrongEmphasis,
  stripArtifactAnnotations,
} from "@/core/answer/markdown-display";
import { CitationResolver } from "@/lib/reader";
import { parseModelThinkingSegments } from "@/lib/think-segments";
import { useSmoothStreamText } from "@/hooks/useSmoothStreamText";
import type { CitationLinkTarget } from "@/components/common/markdown-renderer-types";

const PresentationRenderer = dynamic(
  () =>
    import("./presentation/PresentationRenderer").then(
      (module) => module.PresentationRenderer,
    ),
  { ssr: false },
);

interface AssistantResponseProps {
  content: string;
  className?: string;
  /**
   * When true, the renderer drives the visible text through a rAF
   * typewriter (``useSmoothStreamText``) so the markdown grows at a
   * steady, frame-aligned pace even when the upstream LLM emits
   * uneven chunks. Pass ``false`` for completed turns and any non-
   * streaming surface — the hook short-circuits to a pass-through
   * in that case.
   */
  isStreaming?: boolean;
  events?: StreamEvent[];
  language?: string;
}

function AssistantResponseImpl({
  content,
  className = "text-[16px] leading-[1.75]",
  isStreaming = false,
  events,
  language,
}: AssistantResponseProps) {
  const presentation = useTutorPresentation();
  const explicitNumbersOnly = Boolean(presentation);
  const displayContent = useSmoothStreamText(content, isStreaming);
  const readerTab = useReaderTabOpener();
  const citations = useMemo(
    () => CitationResolver.fromEvents(events, { explicitNumbersOnly }),
    [events, explicitNumbersOnly],
  );
  const onCitationClick = useCallback(
    (ids: string[]) => {
      if (!readerTab) return false;
      for (const id of ids) {
        const resolved = citations.resolve(id);
        if (!resolved) continue;
        // A web result has no book page; it belongs in the panel's web tab,
        // which keeps the panel's own "Open in browser" fallback.
        return resolved.kind === "web"
          ? readerTab.openWeb(resolved.href)
          : readerTab.open(resolved.target);
      }
      return false;
    },
    [citations, readerTab],
  );
  // The marker's own destination, so the browser can honour ctrl/middle-click
  // and the reference list still works when no side reader is mounted.
  const citationLinkFor = useCallback(
    (id: string): CitationLinkTarget | null => {
      const resolved = citations.resolve(id);
      if (!resolved) return null;
      return resolved.kind === "web"
        ? { href: resolved.href, external: true }
        : { href: resolved.href, page: resolved.target.citedPageId ?? resolved.target.pageId };
    },
    [citations],
  );
  // The identifiers the resolver actually read, and what each row says. A
  // new `events` array per streamed token must not repaint the markdown
  // component map, but the first `sources` event for the turn must: the
  // markers painted before it still carry `#references`. This signature
  // changes only when a resolver-relevant row changes.
  const citationVersion = useMemo(() => {
    const parts: string[] = [];
    for (const event of events ?? []) {
      if (event.type !== "sources") continue;
      const rows = event.metadata?.sources;
      if (!Array.isArray(rows)) continue;
      for (const row of rows) {
        const source = (row ?? {}) as Record<string, unknown>;
        parts.push(
          [
            event.turn_id ?? "",
            event.seq ?? 0,
            source.n ?? "",
            source.type ?? "",
            source.url ?? "",
            source.kb_name ?? "",
            source.document_key ?? source.documentKey ?? "",
            source.source_path ?? source.source ?? "",
            source.page ?? source.page_number ?? source.page_index ?? "",
            source.file_name ?? "",
            source.attachment ? JSON.stringify(source.attachment) : "",
          ].join("\u0000"),
        );
      }
    }
    return parts.join("\u0001");
  }, [events]);
  const citedContent = displayContent;
  const segments = useMemo(
    () =>
      parseModelThinkingSegments(stripArtifactAnnotations(citedContent)),
    [citedContent],
  );

  // Decide whether the message has anything worth rendering. We consider both
  // ordinary markdown segments and model-thinking blocks: a turn that only
  // ever produced a <think> scratchpad should still render the collapsed card
  // instead of dropping the assistant bubble entirely.
  const hasRenderableSegment = useMemo(() => {
    return segments.some((segment) => {
      if (segment.kind === "think") return segment.content.trim().length > 0;
      if (presentation) return segment.content.trim().length > 0;
      return hasVisibleMarkdownContent(segment.content);
    });
  }, [segments, presentation]);

  if (!hasRenderableSegment) return null;

  // role="article" lets screen-reader users locate each assistant turn as a
  // structured landmark. aria-live="polite" + aria-atomic="false" announces
  // streamed-in content as the user pauses, without re-reading the whole
  // bubble each token. Together this is the minimal pattern that turns a
  // silent stream into an audible one.
  return (
    <div
      role="article"
      aria-live="polite"
      aria-atomic="false"
      className={className}
    >
      {segments.map((segment, index) => {
        if (segment.kind === "think") {
          return (
            <ModelThinkingCard
              key={`think-${index}`}
              content={segment.content}
              closed={segment.closed}
            />
          );
        }
        if (presentation) {
          if (isPlainPresentationText(segment.content)) {
            return (
              <div
                key={`text-${index}`}
                className="md-renderer presentation-renderer prose max-w-none"
                data-presentation-mode={presentation.mode}
              >
                <p dir="auto" className="my-4 leading-relaxed">
                  {segment.content}
                </p>
              </div>
            );
          }
          return (
            <PresentationRenderer
              key={`text-${index}`}
              scope={presentation.scope}
              turnContent={presentation.turnContent}
              content={segment.content}
              language={language}
              streaming={isStreaming}
              onCitationClick={onCitationClick}
              citationLinkFor={citationLinkFor}
              citationVersion={citationVersion}
            />
          );
        }
        const repairedContent = isStreaming
          ? repairMalformedStrongEmphasis(segment.content)
          : repairChineseEmphasis(
              repairMalformedStrongEmphasis(segment.content),
              language,
            );

        if (!hasVisibleMarkdownContent(repairedContent)) {
          return <Fragment key={`text-${index}`} />;
        }

        return (
          <MarkdownRenderer
            key={`text-${index}`}
            content={repairedContent}
            variant="prose"
            learningTextSize={16}
            className="text-[var(--foreground)]"
            onCitationClick={onCitationClick}
            citationLinkFor={citationLinkFor}
            citationVersion={citationVersion}
          />
        );
      })}
    </div>
  );
}

// Memoize so completed messages don't re-parse markdown when an
// unrelated streaming sibling updates the parent — the streaming
// message gets a fresh ``msg.content`` per delta and re-renders
// naturally, but every other bubble keeps its previous render output.
const AssistantResponse = memo(AssistantResponseImpl);
AssistantResponse.displayName = "AssistantResponse";
export default AssistantResponse;
