"use client";
// Modified by the Gradus project, 2026.

import React, { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { subscribeToThemeChanges } from "@/lib/theme";

interface MermaidProps {
  chart: string;
  className?: string;
}

let mermaidLoader: Promise<(typeof import("mermaid"))["default"]> | null = null;

// Read a CSS custom property from the palette scope. We re-derive these on
// every render so the diagram colors track the active theme rather than
// freezing to the first-render palette.
function cssVar(scope: Element, name: string, fallback: string): string {
  if (typeof window === "undefined") return fallback;
  const value = getComputedStyle(scope).getPropertyValue(name).trim();
  return value || fallback;
}

/**
 * Where the diagram's colours come from: the app's theme on <html>, unless an
 * ancestor asks for another palette — the off-screen print stage asks for
 * paper, because a dark diagram is unreadable on a white sheet.
 */
function paletteScope(node: Element | null): Element {
  return node?.closest("[data-diagram-palette]") ?? document.documentElement;
}

function themeVariablesFromCss(scope: Element) {
  // Mermaid expects opaque colors; we pull from the theme's --foreground /
  // --card / --border / --primary tokens so diagrams blend with the chat
  // surface in every theme (light, dark, snow, glass).
  return {
    primaryColor: cssVar(scope, "--card", "#ffffff"),
    primaryTextColor: cssVar(scope, "--foreground", "#1f1d1b"),
    primaryBorderColor: cssVar(scope, "--border", "#dbd4c8"),
    lineColor: cssVar(scope, "--muted-foreground", "#6b655f"),
    secondaryColor: cssVar(scope, "--muted", "#ece7dd"),
    tertiaryColor: cssVar(scope, "--background", "#faf9f6"),
    textColor: cssVar(scope, "--foreground", "#1f1d1b"),
    mainBkg: cssVar(scope, "--card", "#ffffff"),
  };
}

async function loadMermaid() {
  if (!mermaidLoader) {
    mermaidLoader = import("mermaid").then((module) => module.default);
  }
  return mermaidLoader;
}

// Re-applied on every render so theme changes pick up. mermaid.initialize()
// is idempotent and cheap; the heavy work is the dynamic import which the
// loader above only runs once.
function applyMermaidTheme(mermaid: (typeof import("mermaid"))["default"], scope: Element) {
  mermaid.initialize({
    startOnLoad: false,
    theme: "base",
    securityLevel: "strict",
    fontFamily: "ui-sans-serif, system-ui, sans-serif",
    flowchart: {
      useMaxWidth: true,
      htmlLabels: false,
      curve: "basis",
    },
    themeVariables: themeVariablesFromCss(scope),
  });
}

function cleanupMermaidOrphans(id: string) {
  try {
    document.getElementById(id)?.remove();
    document.getElementById(`d${id}`)?.remove();
  } catch {
    /* ignore */
  }
}

let mermaidIdCounter = 0;

const DEBOUNCE_MS = 600;

/**
 * How long one drawing may take. An import or a render that never settles must
 * not leave the reply spinning: past this the chart ends in its error card,
 * which shows the source. Longer than the PDF export's own 5 s cap.
 */
export const MERMAID_RENDER_TIMEOUT_MS = 10_000;

/** The last finished drawing, and which chart it was drawn from. */
type Drawing =
  | { chart: string; svg: string; error: null }
  | { chart: string; svg: null; error: string };

const sameDrawing = (a: Drawing, b: Drawing) =>
  a.chart === b.chart && a.svg === b.svg && a.error === b.error;

export const Mermaid: React.FC<MermaidProps> = ({ chart, className = "" }) => {
  const { t } = useTranslation();
  const containerRef = useRef<HTMLDivElement>(null);
  const [drawing, setDrawing] = useState<Drawing | null>(null);
  const [stable, setStable] = useState(false);
  const [id] = useState(() => `mermaid-${++mermaidIdCounter}`);
  const [themeToken, setThemeToken] = useState(0);
  const lastChartRef = useRef(chart);

  useEffect(() => {
    lastChartRef.current = chart;
    setStable(false);

    const timer = window.setTimeout(() => {
      if (lastChartRef.current === chart) setStable(true);
    }, DEBOUNCE_MS);

    return () => window.clearTimeout(timer);
  }, [chart]);

  // Bump a token whenever the app's theme changes so the render effect below
  // re-runs with fresh theme variables. Without this the diagram would keep
  // its initial palette across light/dark/glass/snow switches.
  useEffect(() => {
    return subscribeToThemeChanges(() => setThemeToken((t) => t + 1));
  }, []);

  useEffect(() => {
    if (!stable) return;

    let cancelled = false;
    let timer: number | undefined;
    const source = chart.trim();
    // The same drawing again changes nothing, so it must not cost a re-render.
    const keep = (next: Drawing) =>
      setDrawing((prev) => (prev && sameDrawing(prev, next) ? prev : next));
    const renderChart = async () => {
      // The error view has no SVG container. A corrected chart must still
      // reach the renderer so success can mount that container again.
      if (!source) return;

      const draw = async () => {
        const mermaid = await loadMermaid();
        applyMermaidTheme(mermaid, paletteScope(containerRef.current));
        cleanupMermaidOrphans(id);
        return mermaid.render(id, source);
      };
      const tooSlow = new Promise<never>((_, reject) => {
        timer = window.setTimeout(
          () => reject(new Error(t("Diagram took too long to render"))),
          MERMAID_RENDER_TIMEOUT_MS,
        );
      });
      try {
        const { svg: renderedSvg } = await Promise.race([draw(), tooSlow]);
        if (!cancelled) keep({ chart: source, svg: renderedSvg, error: null });
      } catch (err) {
        cleanupMermaidOrphans(id);
        if (!cancelled) {
          keep({
            chart: source,
            svg: null,
            error: err instanceof Error ? err.message : t("Failed to render diagram"),
          });
        }
      } finally {
        window.clearTimeout(timer);
      }
    };

    void renderChart();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [stable, chart, id, t, themeToken]);

  // Only a drawing of the chart as it is now counts: while a changed chart is
  // still being drawn the old picture may stay on screen, but it is not ready,
  // so the PDF export never prints a diagram the reply no longer contains.
  const current = drawing?.chart === chart.trim() ? drawing : null;

  const error = current?.error ?? null;
  if (error !== null) {
    return (
      <div
        ref={containerRef}
        data-mermaid-state="error"
        className={`my-4 p-4 bg-red-50 border border-red-200 rounded-lg ${className}`}
      >
        <p className="text-red-600 text-sm font-medium mb-2">
          {t("Diagram rendering error")}
        </p>
        <pre className="text-xs text-red-500 whitespace-pre-wrap">{error}</pre>
        <details className="mt-2">
          <summary className="text-xs text-[var(--muted-foreground)] cursor-pointer">
            {t("Show source")}
          </summary>
          <pre className="mt-2 p-2 bg-[var(--muted)] rounded text-xs overflow-x-auto text-[var(--foreground)]">
            {chart}
          </pre>
        </details>
      </div>
    );
  }

  if (!current && chart.trim()) {
    if (drawing?.svg) {
      return (
        <div
          ref={containerRef}
          data-mermaid-state="loading"
          aria-busy="true"
          className={`my-6 flex justify-center overflow-x-auto ${className}`}
          dangerouslySetInnerHTML={{ __html: drawing.svg }}
        />
      );
    }
    return (
      <div
        ref={containerRef}
        data-mermaid-state="loading"
        className={`my-4 rounded-xl border border-[var(--border)] bg-[var(--muted)]/50 px-4 py-3 text-sm text-[var(--muted-foreground)] ${className}`}
      >
        {t("Rendering diagram...")}
      </div>
    );
  }

  return (
    <div
      ref={containerRef}
      data-mermaid-state="ready"
      className={`my-6 flex justify-center overflow-x-auto ${className}`}
      dangerouslySetInnerHTML={{ __html: current?.svg ?? "" }}
    />
  );
};

export default Mermaid;
