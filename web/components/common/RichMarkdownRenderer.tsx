"use client";
// Modified by the Gradus project, 2026.

import React, { memo, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { useTranslation } from "react-i18next";
import "katex/dist/katex.min.css";
import {
  convertFlowFenceToMermaid,
  convertSequenceFenceToMermaid,
  processMarkdownContent,
} from "@/core/answer/latex";
import { CitationAnchor } from "@/lib/markdown-anchors";
import {
  citationAnchorIdFor,
  splitCitationLabel,
  escapeUnknownHtmlTagsForDisplay,
  markdownUrlTransform,
  normalizeMarkdownForDisplay,
  safeDecodeURIComponent,
  stripHtmlCommentsForDisplay,
} from "@/core/answer/markdown-display";
import {
  InlineFileCard,
  InlineWorkspaceImage,
  makeFileLinkRemarkPlugin,
  parseAttachmentHref,
  useInlineFileCardContext,
} from "@/components/common/InlineFileCard";
import { ChatImageView } from "@/components/chat/ChatImageGallery";
import {
  FormulaBlock,
  FormulaClickCopy,
} from "@/components/common/FormulaCopy";
import type { MarkdownRendererProps } from "./markdown-renderer-types";
import { rehypeDirAuto } from "@/core/answer/rehype-dir-auto";
import { rehypeCaptions } from "@/lib/rehype-captions";
import {
  extractMarkdownText as extractText,
  hasRenderableDetailsBody,
  hasRenderableMarkdownChildren as hasRenderableChildren,
  markdownHeadingId as headingId,
  stripLeadingMarkdownHashes as stripLeadingHashes,
} from "./markdown-renderer-core";

function MermaidLoading() {
  const { t } = useTranslation();
  return (
    <div className="my-4 rounded-xl border border-[var(--border)] bg-[var(--muted)]/50 px-4 py-3 text-sm text-[var(--muted-foreground)]">
      {t("Rendering diagram...")}
    </div>
  );
}

const LazyMermaid = dynamic(() => import("@/components/Mermaid"), {
  ssr: false,
  loading: () => <MermaidLoading />,
});

const LazyCodeBlock = dynamic(() => import("./RichCodeBlock"), {
  ssr: false,
  loading: () => null,
});

const GeogebraOpenCTA = dynamic(
  () => import("@/components/common/GeogebraOpenCTA"),
  { ssr: false, loading: () => null },
);

type PluginBundle = {
  remarkMath?: unknown;
  rehypeKatex?: unknown;
  rehypeRaw?: unknown;
};

// Module-level preprocessing cache so repeated content skips regex preprocessing.
// Bounded by both entry count and total character budget (~512 KB UTF-16) so
// long messages or large pastes cannot grow memory unboundedly.
const PROCESSED_MARKDOWN_CACHE_LIMIT = 500;
const PROCESSED_MARKDOWN_CACHE_MAX_CHARS = 512 * 1024;
const PROCESSED_MARKDOWN_CACHE_MAX_ENTRY_CHARS = 64 * 1024;
const processedMarkdownCache = new Map<string, string>();
let processedMarkdownCacheChars = 0;

function getProcessedMarkdown(
  content: string,
  trackSourceLines: boolean,
  enableMath: boolean,
  enableMermaid: boolean,
): string {
  const key = `${trackSourceLines ? 1 : 0}:${enableMath || enableMermaid ? 1 : 0}:${content}`;
  const hit = processedMarkdownCache.get(key);
  if (hit !== undefined) {
    // Refresh LRU order on hit.
    processedMarkdownCache.delete(key);
    processedMarkdownCache.set(key, hit);
    return hit;
  }
  const normalized = trackSourceLines
    ? escapeUnknownHtmlTagsForDisplay(stripHtmlCommentsForDisplay(content, true))
    : normalizeMarkdownForDisplay(content);
  const processed =
    trackSourceLines || !(enableMath || enableMermaid)
      ? normalized
      : processMarkdownContent(normalized);
  const entryChars = key.length + processed.length;
  if (entryChars <= PROCESSED_MARKDOWN_CACHE_MAX_ENTRY_CHARS) {
    while (
      processedMarkdownCache.size > 0 &&
      (processedMarkdownCache.size >= PROCESSED_MARKDOWN_CACHE_LIMIT ||
        processedMarkdownCacheChars + entryChars > PROCESSED_MARKDOWN_CACHE_MAX_CHARS)
    ) {
      const oldest = processedMarkdownCache.entries().next().value;
      if (!oldest) break;
      const [oldestKey, oldestValue] = oldest;
      processedMarkdownCache.delete(oldestKey);
      processedMarkdownCacheChars = Math.max(
        0,
        processedMarkdownCacheChars - (oldestKey.length + oldestValue.length),
      );
    }
    processedMarkdownCache.set(key, processed);
    processedMarkdownCacheChars += entryChars;
  }
  return processed;
}

function sourceLineAttr(node: any): { "data-source-line"?: number } {
  const line = node?.position?.start?.line;
  if (typeof line === "number" && Number.isFinite(line)) {
    return { "data-source-line": line };
  }
  return {};
}

// Scrolls only the nearest scrollable ancestor instead of every scrollable
// ancestor up to the viewport. Using `Element.scrollIntoView` here walks the
// ancestor chain and can shift outer panes that happen to be scrollable
// (e.g. when the preview container sits inside a flex layout that briefly
// gains scroll height), which manifests as the whole page jumping after a
// citation click.
function scrollAnchorIntoView(target: HTMLElement): void {
  let container: HTMLElement | null = target.parentElement;
  while (container) {
    const style = window.getComputedStyle(container);
    const overflowY = style.overflowY;
    if (
      (overflowY === "auto" || overflowY === "scroll") &&
      container.scrollHeight > container.clientHeight
    ) {
      break;
    }
    container = container.parentElement;
  }
  if (!container) {
    target.scrollIntoView?.({ block: "start", behavior: "smooth" });
    return;
  }
  const containerRect = container.getBoundingClientRect();
  const targetRect = target.getBoundingClientRect();
  const top = targetRect.top - containerRect.top + container.scrollTop;
  container.scrollTo({ top, behavior: "smooth" });
}

function RichMarkdownRenderer({
  content,
  learningTextSize,
  className = "",
  variant = "default",
  enableMath = false,
  enableCode = false,
  enableMermaid = false,
  enableImages = true,
  allowHtml = false,
  trackSourceLines = false,
  readinessMarkers = false,
  onCitationClick,
  citationLinkFor,
  citationVersion,
}: MarkdownRendererProps) {
  // The markdown component map is memoised so a streamed token does not
  // rebuild it, which also freezes whatever the map closed over. Citation
  // callbacks are therefore read through refs: a click always uses the
  // current resolver, and `citationVersion` — not the callback identity —
  // decides when the markers themselves are rebuilt with new hrefs.
  const citationClickRef = useRef(onCitationClick);
  citationClickRef.current = onCitationClick;
  const citationLinkRef = useRef(citationLinkFor);
  citationLinkRef.current = citationLinkFor;
  const [plugins, setPlugins] = useState<PluginBundle>({});
  const rootRef = useRef<HTMLDivElement>(null);
  const isTrace = variant === "trace";
  const gap = isTrace ? "my-1" : variant === "compact" ? "my-2" : "my-4";
  const cellPad = isTrace
    ? "px-1.5 py-1"
    : variant === "compact"
      ? "px-2 py-1.5"
      : "px-3 py-2";
  const headingSpacing = variant === "compact" ? "mt-4 mb-2" : "mt-6 mb-3";
  const textColor = "text-[var(--foreground)]";

  useEffect(() => {
    let cancelled = false;

    async function loadPlugins() {
      const nextPlugins: PluginBundle = {};

      if (enableMath) {
        const [remarkMathModule, rehypeKatexModule] = await Promise.all([
          import("remark-math"),
          import("rehype-katex"),
        ]);
        nextPlugins.remarkMath = remarkMathModule.default;
        nextPlugins.rehypeKatex = rehypeKatexModule.default;
      }

      if (allowHtml) {
        const rehypeRawModule = await import("rehype-raw");
        nextPlugins.rehypeRaw = rehypeRawModule.default;
      }

      if (!cancelled) {
        setPlugins(nextPlugins);
      }
    }

    void loadPlugins();

    return () => {
      cancelled = true;
    };
  }, [allowHtml, enableMath]);

  const processedContent = useMemo(
    () => getProcessedMarkdown(content, trackSourceLines, enableMath, enableMermaid),
    [content, enableMath, enableMermaid, trackSourceLines],
  );

  const traceComponents: Record<string, React.ComponentType<any>> = {
    p: ({ node, ...props }: any) => (
      <p className="mb-1.5 last:mb-0" {...props} />
    ),
    h1: ({ node, children }: any) => (
      <p className="mb-1.5 font-semibold">{children}</p>
    ),
    h2: ({ node, children }: any) => (
      <p className="mb-1.5 font-semibold">{children}</p>
    ),
    h3: ({ node, children }: any) => (
      <p className="mb-1.5 font-semibold">{children}</p>
    ),
    h4: ({ node, children }: any) => (
      <p className="mb-1.5 font-semibold">{children}</p>
    ),
    h5: ({ node, children }: any) => (
      <p className="mb-1.5 font-semibold">{children}</p>
    ),
    h6: ({ node, children }: any) => (
      <p className="mb-1.5 font-semibold">{children}</p>
    ),
    strong: ({ node, children }: any) => (
      <strong className="font-semibold text-[var(--foreground)]">
        {children}
      </strong>
    ),
    em: ({ node, children }: any) => <em className="italic">{children}</em>,
    a: ({ node, children }: any) => (
      <span className="underline underline-offset-2">{children}</span>
    ),
    blockquote: ({ node, children }: any) => (
      <div className="border-l border-current/20 pl-3 opacity-80">
        {children}
      </div>
    ),
    pre: ({ children }: any) => <div dir="ltr">{children}</div>,
    code: ({ node, children }: any) => (
      <code className="rounded bg-[var(--muted)] px-1 py-0.5 font-mono text-[0.95em] text-[var(--foreground)]/90">
        {String(children).replace(/\n$/, "")}
      </code>
    ),
    img: () => null,
    hr: () => <div className="my-1 h-px bg-current opacity-10" />,
    ul: ({ node, ...props }: any) => (
      <ul className="my-1 ml-4 list-disc" {...props} />
    ),
    ol: ({ node, ...props }: any) => (
      <ol className="my-1 ml-4 list-decimal" {...props} />
    ),
    li: ({ node, ...props }: any) => <li className="my-0.5 pl-0" {...props} />,
    table: ({ node, children, ...props }: any) =>
      hasRenderableChildren(children) ? (
        <div className="my-1 overflow-x-auto rounded border border-[var(--border)]/50">
          <table className="min-w-full text-[inherit]" {...props}>
            {children}
          </table>
        </div>
      ) : null,
    thead: ({ node, ...props }: any) => (
      <thead className="bg-[var(--muted)]/50" {...props} />
    ),
    th: ({ node, ...props }: any) => (
      <th
        className="border-b border-[var(--border)]/50 px-1.5 py-0.5 text-left font-medium"
        {...props}
      />
    ),
    tbody: ({ node, ...props }: any) => <tbody {...props} />,
    td: ({ node, ...props }: any) => (
      <td
        className="border-b border-[var(--border)]/30 px-1.5 py-0.5"
        {...props}
      />
    ),
    tr: ({ node, ...props }: any) => <tr {...props} />,
    input: ({ node, type, ...props }: any) =>
      type === "checkbox" ? (
        <input
          type="checkbox"
          readOnly
          className="mr-1 align-middle"
          {...props}
        />
      ) : null,
    progress: () => null,
    meter: () => null,
    button: () => null,
    select: () => null,
    option: () => null,
    textarea: () => null,
    details: ({ node, children }: any) =>
      hasRenderableDetailsBody(children) ? <div>{children}</div> : null,
    summary: ({ node, children }: any) =>
      hasRenderableChildren(children) ? <span>{children}</span> : null,
  };

  const lineAttr = (node: any) =>
    trackSourceLines ? sourceLineAttr(node) : {};

  const headingComponents = {
    h1: ({ node, children, className: headingClassName, ...props }: any) => {
      const clean = stripLeadingHashes(children);
      return (
        <h1
          id={headingId(clean)}
          className={`scroll-mt-20 font-sans text-2xl font-bold tracking-tight ${textColor} ${
            variant === "compact" ? "mt-5 mb-2" : "mt-8 mb-4"
          } ${headingClassName || ""}`}
          {...lineAttr(node)}
          {...props}
        >
          {clean}
        </h1>
      );
    },
    h2: ({ node, children, className: headingClassName, ...props }: any) => {
      const clean = stripLeadingHashes(children);
      return (
        <h2
          id={headingId(clean)}
          className={`scroll-mt-20 font-sans text-xl font-semibold tracking-tight ${textColor} ${
            variant === "compact" ? "mt-4 mb-2" : "mt-7 mb-3"
          } ${headingClassName || ""}`}
          {...lineAttr(node)}
          {...props}
        >
          {clean}
        </h2>
      );
    },
    h3: ({ node, children, className: headingClassName, ...props }: any) => {
      const clean = stripLeadingHashes(children);
      return (
        <h3
          id={headingId(clean)}
          className={`scroll-mt-20 font-sans text-lg font-semibold tracking-tight ${textColor} ${
            variant === "compact" ? "mt-4 mb-1.5" : "mt-6 mb-2.5"
          } ${headingClassName || ""}`}
          {...lineAttr(node)}
          {...props}
        >
          {clean}
        </h3>
      );
    },
    h4: ({ node, children, className: headingClassName, ...props }: any) => {
      const clean = stripLeadingHashes(children);
      return (
        <h4
          id={headingId(clean)}
          className={`scroll-mt-20 font-sans text-base font-semibold ${textColor} ${
            variant === "compact" ? "mt-3 mb-1.5" : "mt-5 mb-2"
          } ${headingClassName || ""}`}
          {...lineAttr(node)}
          {...props}
        >
          {clean}
        </h4>
      );
    },
    h5: ({ node, children, className: headingClassName, ...props }: any) => {
      const clean = stripLeadingHashes(children);
      return (
        <h5
          id={headingId(clean)}
          className={`scroll-mt-20 font-sans text-sm font-semibold ${textColor} ${
            variant === "compact" ? "mt-3 mb-1.5" : "mt-4 mb-2"
          } ${headingClassName || ""}`}
          {...lineAttr(node)}
          {...props}
        >
          {clean}
        </h5>
      );
    },
    h6: ({ node, children, className: headingClassName, ...props }: any) => {
      const clean = stripLeadingHashes(children);
      return (
        <h6
          id={headingId(clean)}
          className={`scroll-mt-20 font-sans text-sm font-semibold uppercase tracking-wide text-[var(--muted-foreground)] ${
            variant === "compact" ? "mt-3 mb-1.5" : "mt-4 mb-2"
          } ${headingClassName || ""}`}
          {...lineAttr(node)}
          {...props}
        >
          {clean}
        </h6>
      );
    },
  };

  const normalComponents: Record<string, React.ComponentType<any>> = {
    ...headingComponents,
    // A display formula gets a copy button; every other span renders as is.
    span: ({ node, className: spanClassName, ...props }: any) => {
      const span = <span className={spanClassName} {...props} />;
      return isDisplayFormulaClass(spanClassName) ? (
        <FormulaBlock className="my-[1em]">{span}</FormulaBlock>
      ) : (
        span
      );
    },
    p: ({ node, ...props }: any) => <p {...lineAttr(node)} {...props} />,
    ul: ({ node, ...props }: any) => <ul {...lineAttr(node)} {...props} />,
    ol: ({ node, ...props }: any) => <ol {...lineAttr(node)} {...props} />,
    table: ({ node, children, ...props }: any) =>
      hasRenderableChildren(children) ? (
        <div
          className={`overflow-x-auto rounded-lg border border-[var(--border)] shadow-sm ${gap}`}
          {...lineAttr(node)}
        >
          <table
            className="min-w-full divide-y divide-[var(--border)] text-sm"
            {...props}
          >
            {children}
          </table>
        </div>
      ) : null,
    thead: ({ node, ...props }: any) => (
      <thead className="bg-[var(--muted)]" {...props} />
    ),
    th: ({ node, ...props }: any) => (
      <th
        className={`border-b border-[var(--border)] text-start font-semibold text-[var(--foreground)] ${cellPad}`}
        {...props}
      />
    ),
    tbody: ({ node, ...props }: any) => (
      <tbody
        className="divide-y divide-[var(--border)] bg-[var(--card)]"
        {...props}
      />
    ),
    td: ({ node, ...props }: any) => (
      <td
        className={`border-b border-[var(--border)] text-[var(--muted-foreground)] ${cellPad}`}
        {...props}
      />
    ),
    tr: ({ node, ...props }: any) => (
      <tr className="transition-colors hover:bg-[var(--muted)]/60" {...props} />
    ),
    pre: ({ children }: any) => <div dir="ltr">{children}</div>,
    code: ({ node, className: blockClassName, children, ...props }: any) => {
      const raw = String(children).replace(/\n$/, "");
      const langMatch = /language-([A-Za-z0-9_+#.-]+)/.exec(
        blockClassName || "",
      );
      const lang = langMatch?.[1]?.toLowerCase() || "";
      const isMultiline = raw.includes("\n");
      const lineProps = isMultiline ? lineAttr(node) : {};

      if (lang === "mermaid" && enableMermaid) {
        return (
          <div className="learning-text-excluded" data-md-figure="mermaid" {...lineProps}>
            <LazyMermaid chart={raw} className={gap} />
          </div>
        );
      }

      // editor.md style fences. With `trackSourceLines` the preprocess
      // pipeline is bypassed (it would shift line numbers), so the raw
      // fence reaches us here and we convert at render time instead.
      if (
        (lang === "flow" || lang === "seq" || lang === "sequence") &&
        enableMermaid
      ) {
        const converted =
          lang === "flow"
            ? convertFlowFenceToMermaid(raw)
            : convertSequenceFenceToMermaid(raw);
        if (converted) {
          return (
            <div className="learning-text-excluded" data-md-figure="mermaid" {...lineProps}>
              <LazyMermaid chart={converted} className={gap} />
            </div>
          );
        }
      }

      if (lang === "ggbscript" && enableCode) {
        // Backend emits ```ggbscript[page_id;title]. We don't render the
        // applet inline anymore — the chat answer stays text-only and we
        // surface a CTA card. Clicking it opens (or focuses) a GeoGebra
        // tab inside the right-hand SessionViewerPanel where the user can
        // interact with the figure without the chat scroll fighting it.
        const metaMatch = /language-ggbscript\[([^;\]]*)(?:;([^\]]*))?\]/.exec(
          blockClassName || "",
        );
        const ggbPayloadId = metaMatch?.[1]?.trim() || undefined;
        const ggbTitle = metaMatch?.[2]?.trim() || undefined;
        return (
          <div className="learning-text-excluded" {...lineProps}>
            <GeogebraOpenCTA
              script={raw}
              payloadId={ggbPayloadId}
              title={ggbTitle}
              className={gap}
            />
          </div>
        );
      }

      // Route every multi-line block through the rich code block so the
      // indented (no-language) variant still gets a polished, consistent
      // theme instead of the washed-out fallback panel.
      if (isMultiline && enableCode) {
        return (
          <div className="learning-text-excluded" data-md-figure="code" {...lineProps}>
            <LazyCodeBlock raw={raw} lang={lang || "text"} className={gap} />
          </div>
        );
      }

      if (lang && enableCode) {
        // Marked as a figure like the multi-line block, so whoever waits for
        // the render (the PDF export) also waits for this lazily loaded one.
        return (
          <div data-md-figure="code">
            <LazyCodeBlock raw={raw} lang={lang} className={gap} />
          </div>
        );
      }

      if (isMultiline) {
        // Code-block appearance settings apply only when rich code rendering is enabled.
        // This static fallback keeps disabled-code surfaces readable without
        // silently applying syntax theme, line-number, or wrapping preferences.
        return (
          <div
            className={`md-code-block ${gap} overflow-hidden rounded-xl border border-[var(--border)] bg-[#1f2937]`}
            {...lineProps}
          >
            <pre className="overflow-x-auto p-4 text-sm leading-relaxed text-[#e5e7eb]">
              <code className="md-code-block__code" {...props}>
                {raw}
              </code>
            </pre>
          </div>
        );
      }

      return (
        <code
          dir="ltr"
          className="md-inline-code rounded bg-[var(--muted)] px-1.5 py-0.5 font-mono text-[0.875em] text-[var(--foreground)]"
          {...props}
        >
          {children}
        </code>
      );
    },
    a: ({ node, href, children, title, ...props }: any) => {
      const attachmentName = parseAttachmentHref(href);
      if (attachmentName) {
        return <InlineFileCard name={attachmentName} fallback={children} />;
      }
      const isCitation = title === "citation";
      const isHashLink = href?.startsWith("#");
      const external =
        href?.startsWith("http://") || href?.startsWith("https://");

      if (isCitation) {
        const citationLinkFor = citationLinkRef.current;
        const label = extractText(children);
        // A trailing locator is plain text, not a link.
        const { ids, locator } = splitCitationLabel(label);
        const scrollToRef = (event: React.MouseEvent, id?: string) => {
          // A modified click belongs to the browser: the marker's own href is
          // the full reader route or the web source, so ctrl/cmd/shift-click
          // and middle click open it in a new tab. Browsers report the middle
          // button as `auxclick`, not `click`, so the same guard runs there.
          if (
            event.button !== 0 ||
            event.metaKey ||
            event.ctrlKey ||
            event.shiftKey ||
            event.altKey
          ) {
            return;
          }
          // Read the ref here, not when the marker painted: the click must
          // use the resolver that is current at tap time.
          if (citationClickRef.current?.(id ? [id] : ids, locator)) {
            event.preventDefault();
            return;
          }
          // Nothing intercepted the click but the marker names a destination
          // of its own — a web page or the full reader route. Let the browser
          // follow it rather than scrolling to a reference entry.
          if (id && citationLinkRef.current?.(id)?.href) return;
          event.preventDefault();
          const target = CitationAnchor.find(href, id);
          if (target) scrollAnchorIntoView(target);
        };
        return (
          <span
            className="citation-group mx-0.5 text-[0.78em] leading-snug text-[var(--muted-foreground)]"
            {...props}
          >
            [
            {ids.map((id, idx) => {
              const prefixMatch = id.match(/^(web|rag|code|src)-/);
              const prefix = prefixMatch?.[1] ?? "";
              const num =
                prefix && prefixMatch ? id.slice(prefixMatch[0].length) : id;
              const citationAnchor = citationAnchorIdFor(id);
              const resolved = citationLinkFor?.(id) ?? null;
              const externalTarget = resolved?.external === true;
              return (
                <React.Fragment key={`${id}-${idx}`}>
                  {idx > 0 && ", "}
                  <a
                    href={
                      resolved?.href ??
                      (citationAnchor ? `#${citationAnchor}` : href)
                    }
                    {...(externalTarget
                      ? { target: "_blank", rel: "noopener noreferrer" }
                      : {})}
                    onClick={(event) => scrollToRef(event, id)}
                    onAuxClick={(event) => scrollToRef(event, id)}
                    className="cursor-pointer text-[var(--primary)] no-underline transition-colors hover:text-[var(--primary)]/70 hover:underline"
                  >
                    {prefix ? (
                      <>
                        <span className="text-[0.85em] font-semibold uppercase tracking-wide">
                          {prefix}
                        </span>
                        {num}
                      </>
                    ) : (
                      num
                    )}
                  </a>
                </React.Fragment>
              );
            })}
            {locator ? `, ${locator}` : null}
            ]
          </span>
        );
      }

      return (
        <a
          href={href}
          {...(external
            ? { target: "_blank", rel: "noopener noreferrer" }
            : {})}
          onClick={(event) => {
            if (!isHashLink || !href) return;

            event.preventDefault();
            const targetId = safeDecodeURIComponent(href.slice(1));
            const target = document.getElementById(targetId);
            if (target) scrollAnchorIntoView(target);
          }}
          className="text-[var(--primary)] underline decoration-[var(--primary)]/40 underline-offset-2 transition-colors hover:decoration-[var(--primary)]"
          {...props}
        >
          {children}
        </a>
      );
    },
    img: ({ node, src, alt, ...props }: any) => {
      if (!enableImages) return null;
      const attachmentName = parseAttachmentHref(src);
      const className = `${gap} inline-block max-w-full rounded-lg border border-[var(--border)]`;
      if (attachmentName) {
        return (
          <InlineWorkspaceImage
            name={attachmentName}
            alt={alt || ""}
            className={className}
          />
        );
      }
      if (!src) return null;
      const altText = typeof alt === "string" ? alt : "";
      return (
        <ChatImageView
          src={src}
          alt={altText}
          caption={altText || undefined}
          imgProps={{ ...lineAttr(node), ...props, className }}
        />
      );
    },
    blockquote: ({ node, ...props }: any) => (
      <blockquote
        className={`${gap} border-s-[3px] border-[var(--muted-foreground)] ps-4 text-[var(--muted-foreground)] [&>p]:mb-1`}
        {...lineAttr(node)}
        {...props}
      />
    ),
    hr: ({ node, ...props }: any) => (
      <hr
        className={`${gap} h-px border-none bg-[var(--border)]`}
        {...lineAttr(node)}
        {...props}
      />
    ),
    input: ({ node, type, checked, ...props }: any) =>
      type === "checkbox" ? (
        <input
          type="checkbox"
          checked={checked ?? false}
          readOnly
          className="mr-2 h-4 w-4 rounded border-[var(--border)] align-middle accent-[var(--primary)]"
          {...props}
        />
      ) : null,
    progress: () => null,
    meter: () => null,
    button: () => null,
    select: () => null,
    option: () => null,
    textarea: () => null,
    details: ({ node, children, ...props }: any) =>
      hasRenderableDetailsBody(children) ? (
        <details
          className={`${gap} rounded-lg border border-[var(--border)] bg-[var(--card)] px-4 py-2`}
          {...props}
        >
          {children}
        </details>
      ) : null,
    summary: ({ node, children, ...props }: any) =>
      hasRenderableChildren(children) ? (
        <summary
          className="cursor-pointer select-none font-medium text-[var(--foreground)]"
          {...props}
        >
          {children}
        </summary>
      ) : null,
  };

  const components = useMemo(
    () => (isTrace ? traceComponents : normalComponents),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- components only change with variant/feature flags or citation data
    [
      isTrace,
      variant,
      enableMermaid,
      enableCode,
      enableImages,
      trackSourceLines,
      citationVersion,
    ],
  );

  const rootClasses = isTrace
    ? "md-renderer max-w-none font-sans text-[11px] leading-[1.55] text-[var(--muted-foreground)]"
    : variant === "prose"
      ? "md-renderer prose max-w-none"
      : "md-renderer prose prose-sm max-w-none";

  // Linkify exact generated-filename mentions in the assistant's prose into
  // clickable file links (no-op outside a chat message — fileCtx is null).
  const fileCtx = useInlineFileCardContext();
  const fileLinkPlugin = useMemo(
    () =>
      makeFileLinkRemarkPlugin(
        fileCtx?.files ?? [],
        fileCtx?.unresolvedRelativeLinksAsText,
      ),
    [fileCtx?.files, fileCtx?.unresolvedRelativeLinksAsText],
  );
  const remarkPlugins = useMemo(() => {
    const p: Array<any> = [remarkGfm];
    if (plugins.remarkMath) p.push(plugins.remarkMath as never);
    if (fileLinkPlugin) p.push(fileLinkPlugin as never);
    return p;
  }, [plugins.remarkMath, fileLinkPlugin]);

  const rehypePlugins = useMemo(() => {
    const p: Array<any> = [];
    if (allowHtml && plugins.rehypeRaw) p.push(plugins.rehypeRaw as never);
    if (enableMath && plugins.rehypeKatex) p.push(plugins.rehypeKatex as never);
    p.push(rehypeCaptions);
    p.push(rehypeDirAuto);
    return p;
  }, [allowHtml, enableMath, plugins.rehypeRaw, plugins.rehypeKatex]);

  const renderedMarkdown = useMemo(
    () => (
      <ReactMarkdown
        remarkPlugins={remarkPlugins}
        rehypePlugins={rehypePlugins}
        components={components}
        urlTransform={markdownUrlTransform}
      >
        {processedContent}
      </ReactMarkdown>
    ),
    [remarkPlugins, rehypePlugins, components, processedContent],
  );

  const root = (
    <div
      ref={rootRef}
      className={`${rootClasses} ${className} ${learningTextSize && !isTrace ? "learning-text" : ""}`}
      // KaTeX arrives with a dynamically imported plugin: until it is in, the
      // formulas on screen are still their source text. Only the export stage
      // opts in — the marker flips when the plugin lands, so it must not leak
      // into ordinary DOM snapshots.
      data-md-math={
        readinessMarkers
          ? enableMath && !plugins.rehypeKatex
            ? "pending"
            : "ready"
          : undefined
      }
      style={
        learningTextSize && !isTrace
          ? ({
              "--learning-text-base": `${learningTextSize}px`,
            } as React.CSSProperties)
          : undefined
      }
    >
      {renderedMarkdown}
    </div>
  );
  // The menu sits beside the root, not in it, so the rendered answer holds only the answer.
  return (
    <>
      {root}
      {enableMath && !isTrace ? <FormulaClickCopy scopeRef={rootRef} /> : null}
    </>
  );
}

function isDisplayFormulaClass(value: unknown): boolean {
  return (
    typeof value === "string" && /(?:^|\s)katex-display(?:\s|$)/.test(value)
  );
}

export default memo(RichMarkdownRenderer);
