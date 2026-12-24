"use client";
// Modified by the Gradus project, 2026.

import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

export type ContextBudgetSegment = { key: string; tokens: number };

export type ContextBudget = {
  window: number;
  window_estimated?: boolean;
  used_tokens: number;
  free_tokens: number;
  model?: string;
  counter?: string;
  deferred_tool_count?: number;
  segments: ContextBudgetSegment[];
};

/**
 * Categorical series from the theme's --chart-1…16 tokens, one per segment
 * key so no two rows share a hue. Each palette sets values that stay readable
 * on its own --popover, --background and --card (near-white or near-black), so
 * a swatch never vanishes when the theme flips. `capability` is the neutral
 * remainder and uses --muted-foreground. Red is deliberately absent: a segment
 * being large is information, not an error.
 */
const SEGMENT_COLORS: Record<string, string> = {
  messages: "var(--chart-1)",
  system_prompt: "var(--chart-2)",
  system_tools: "var(--chart-3)",
  mcp_tools: "var(--chart-4)",
  tool_manifest: "var(--chart-5)",
  extended_tools: "var(--chart-6)",
  persona_style: "var(--chart-7)",
  knowledge_base_note: "var(--chart-11)",
  skills: "var(--chart-12)",
  sources: "var(--chart-13)",
  workspace: "var(--chart-15)",
  workspace_instructions: "var(--chart-16)",
  capability: "var(--muted-foreground)",
};

const FALLBACK_COLORS = [
  "var(--chart-1)",
  "var(--chart-2)",
  "var(--chart-3)",
  "var(--chart-4)",
  "var(--chart-5)",
  "var(--chart-6)",
  "var(--chart-7)",
  "var(--chart-8)",
  "var(--chart-9)",
  "var(--chart-10)",
  "var(--chart-11)",
  "var(--chart-12)",
  "var(--chart-13)",
  "var(--chart-14)",
  "var(--chart-15)",
  "var(--chart-16)",
];

function segmentColor(key: string): string {
  const known = SEGMENT_COLORS[key];
  if (known) return known;
  // An unrecognized key means the backend grew a segment this build doesn't
  // know about; hash it to a stable colour instead of dropping the row.
  let hash = 0;
  for (let i = 0; i < key.length; i += 1) {
    hash = (hash * 31 + key.charCodeAt(i)) >>> 0;
  }
  return FALLBACK_COLORS[hash % FALLBACK_COLORS.length];
}

/**
 * Mirrors formatCompactTokens in components/settings/ServiceConfigEditor.tsx,
 * but keeps one decimal and a lowercase "k" so the header reads like a budget
 * ("895.3k / 1M") rather than a spec sheet. Copied rather than shared because
 * that helper is module-private over there.
 */
function formatTokens(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "0";
  const compact = (scaled: number) => scaled.toFixed(1).replace(/\.0$/, "");
  if (value >= 1_000_000) return `${compact(value / 1_000_000)}M`;
  if (value >= 1_000) return `${compact(value / 1_000)}k`;
  return String(Math.round(value));
}

function formatPercent(share: number): string {
  if (!Number.isFinite(share) || share <= 0) return "0%";
  if (share < 1) return "<1%";
  if (share < 10) return `${share.toFixed(1).replace(/\.0$/, "")}%`;
  return `${Math.round(share)}%`;
}

/**
 * Tiny ring gauge; inherits the chip's colour so tone changes carry over.
 * Sized 16 to sit level with the lucide icons the neighbouring composer
 * selectors render at `size={16}`.
 */
function UsageRing({ share }: { share: number }) {
  const radius = 6.5;
  const circumference = 2 * Math.PI * radius;
  const filled = Math.min(100, Math.max(0, share)) / 100;
  return (
    <svg
      width="16"
      height="16"
      viewBox="0 0 16 16"
      aria-hidden="true"
      className="-rotate-90 shrink-0"
    >
      <circle
        cx="8"
        cy="8"
        r={radius}
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        className="opacity-25"
      />
      <circle
        cx="8"
        cy="8"
        r={radius}
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeDasharray={circumference}
        strokeDashoffset={circumference * (1 - filled)}
      />
    </svg>
  );
}

function SegmentRow({
  color,
  label,
  tokens,
  share,
  bordered = false,
}: {
  color: string;
  label: string;
  tokens: number;
  share: number;
  bordered?: boolean;
}) {
  return (
    <div className="flex items-center gap-2">
      <span
        className={`h-2 w-2 shrink-0 rounded-[2px] ${
          bordered ? "border border-[var(--border)]" : ""
        }`}
        style={{ backgroundColor: color }}
      />
      <span className="min-w-0 flex-1 truncate text-[11.5px] text-[var(--foreground)]">
        {label}
      </span>
      <span className="shrink-0 text-[11.5px] tabular-nums text-[var(--muted-foreground)]">
        {formatTokens(tokens)}
      </span>
      <span className="w-9 shrink-0 text-right text-[11px] tabular-nums text-[var(--muted-foreground)]">
        {formatPercent(share)}
      </span>
    </div>
  );
}

/**
 * Context-window breakdown for the just-finished turn (composer toolbar).
 *
 * Pure presentation: the numbers are measured server-side from the request
 * that was actually sent, so this component only formats what it is handed.
 * Every number here is an estimate — the footnotes say so explicitly rather
 * than letting a confident-looking bar imply precision we don't have.
 */
export default function ContextBudgetChip({
  budget,
}: {
  budget: ContextBudget;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (rootRef.current && !rootRef.current.contains(target)) setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  // The caller's guard is `typeof === "number"`, which NaN also satisfies, so
  // clamp here rather than let a NaN reach the divisor and print "NaN%".
  const used = Number.isFinite(budget.used_tokens)
    ? Math.max(0, budget.used_tokens)
    : 0;
  // A zero/absent window would make every share NaN; fall back to what we
  // measured so the popover still says something true.
  const total =
    Number.isFinite(budget.window) && budget.window > 0
      ? budget.window
      : Math.max(used, 1);
  const free = Number.isFinite(budget.free_tokens)
    ? Math.max(0, budget.free_tokens)
    : Math.max(0, total - used);
  const usedShare = (used / total) * 100;
  const usedPercentLabel = `${Math.round(usedShare)}%`;
  // Backend already sorts descending and drops empties; filter defensively
  // and keep its order. The key is required for the colour hash and the label
  // lookup, so a row without a usable one is dropped rather than thrown on.
  const segments = (budget.segments ?? []).filter(
    (segment) =>
      segment &&
      typeof segment.key === "string" &&
      segment.key.length > 0 &&
      Number.isFinite(segment.tokens) &&
      segment.tokens > 0,
  );

  const estimatedWindow = budget.window_estimated === true;
  const heuristicCounter = budget.counter === "heuristic";
  const deferredCount = budget.deferred_tool_count ?? 0;
  const hasNotes = estimatedWindow || heuristicCounter || deferredCount > 0;
  const nearFull = usedShare >= 90;

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        onClick={() => setOpen((current) => !current)}
        aria-label={t("contextBudget.chipAria", { percent: usedPercentLabel })}
        aria-expanded={open}
        aria-haspopup="dialog"
        className={`inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg px-2 text-[14px] font-medium tabular-nums transition-[background-color,color,transform] duration-150 active:scale-[0.97] ${
          open
            ? "bg-[var(--muted)] text-[var(--foreground)]"
            : nearFull
              ? "text-warning hover:bg-warning/10"
              : "text-[var(--muted-foreground)] hover:bg-[var(--muted)]/55 hover:text-[var(--foreground)]"
        }`}
      >
        <UsageRing share={usedShare} />
        <span>{usedPercentLabel}</span>
      </button>

      {open && (
        <div
          role="dialog"
          aria-label={t("contextBudget.title")}
          style={{ transformOrigin: "bottom right" }}
          className="dt-popup-up absolute bottom-full right-0 z-50 mb-1.5 w-[min(300px,calc(100vw-32px))] overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--popover)] shadow-lg backdrop-blur-md"
        >
          <div className="px-3 pb-2.5 pt-2.5">
            <div className="flex items-baseline justify-between gap-2">
              <span className="shrink-0 text-[10.5px] font-semibold uppercase tracking-wide text-[var(--muted-foreground)]">
                {t("contextBudget.title")}
              </span>
              {budget.model ? (
                <span className="min-w-0 truncate text-[10.5px] text-[var(--muted-foreground)]">
                  {budget.model}
                </span>
              ) : null}
            </div>
            <div className="mt-1 flex items-baseline gap-1.5">
              <span className="text-[12.5px] font-semibold tabular-nums text-[var(--foreground)]">
                {t("contextBudget.usage", {
                  used: formatTokens(used),
                  total: formatTokens(total),
                  percent: usedPercentLabel,
                })}
              </span>
              {estimatedWindow ? (
                <span className="shrink-0 rounded-full bg-[var(--muted)] px-1.5 py-px text-[9px] font-semibold uppercase tracking-wide text-[var(--muted-foreground)]">
                  {t("contextBudget.estimated")}
                </span>
              ) : null}
            </div>
            <div className="mt-2 flex h-1.5 w-full overflow-hidden rounded-full bg-[var(--muted)]">
              {segments.map((segment) => (
                <div
                  key={segment.key}
                  style={{
                    width: `${Math.min(100, (segment.tokens / total) * 100)}%`,
                    backgroundColor: segmentColor(segment.key),
                  }}
                />
              ))}
            </div>
          </div>

          <div className="max-h-[240px] space-y-1.5 overflow-y-auto px-3 pb-2.5">
            {segments.map((segment) => (
              <SegmentRow
                key={segment.key}
                color={segmentColor(segment.key)}
                label={t(`contextBudget.segment.${segment.key}`, {
                  defaultValue: segment.key.replace(/_/g, " "),
                })}
                tokens={segment.tokens}
                share={(segment.tokens / total) * 100}
              />
            ))}
            <SegmentRow
              bordered
              color="var(--muted)"
              label={t("contextBudget.freeSpace")}
              tokens={free}
              share={(free / total) * 100}
            />
          </div>

          {hasNotes && (
            <div className="space-y-1 border-t border-[var(--border)]/60 px-3 py-2 text-[10.5px] leading-[1.5] text-[var(--muted-foreground)]">
              {estimatedWindow && (
                <p>{t("contextBudget.note.estimatedWindow")}</p>
              )}
              {heuristicCounter && (
                <p>{t("contextBudget.note.heuristicCounter")}</p>
              )}
              {deferredCount > 0 && (
                <p>
                  {t("contextBudget.note.deferredTools", {
                    count: deferredCount,
                  })}
                </p>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
