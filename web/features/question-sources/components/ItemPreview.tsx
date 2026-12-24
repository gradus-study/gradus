"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  getItemPreview,
  listSourceItems,
  type DisplayMode,
  type PreviewItem,
  type PreviewSolution,
  type SourceStats,
} from "@/lib/question-sources-api";
import {
  ANSWER_STATUS_LABEL,
  ORIGIN_LABEL,
  QTYPE_LABEL,
  STATUS_LABEL,
  VERIFICATION_LABEL,
  VERIFIABILITY_INFO,
  stemsForMode,
} from "@/lib/question-sources";

const PAGE = 10;
// Select values for "every chapter" and "no chapter"; real chapter keys do not look like these.
const ALL = "::all";
const NONE = "::none";

function Badge({ children, tone }: { children: React.ReactNode; tone?: "warning" | "success" | "destructive" }) {
  const cls =
    tone === "warning"
      ? "border-warning/40 bg-warning-surface text-warning-foreground"
      : tone === "success"
        ? "border-success/40 bg-success-surface text-success-foreground"
        : tone === "destructive"
          ? "border-destructive/40 bg-destructive/10 text-destructive"
          : "border-border bg-muted text-muted-foreground";
  return <span className={`rounded-full border px-2 py-0.5 text-xs ${cls}`}>{children}</span>;
}

function Stems({ item, mode }: { item: PreviewItem; mode: DisplayMode }) {
  const { t } = useTranslation();
  return (
    <span className="block space-y-2">
      {stemsForMode(mode, item.stem, item.stem_translated).map((s, i) => (
        <span key={i} className="block whitespace-pre-wrap break-words text-sm text-foreground">
          {s.machineTranslated && (
            <span className="mr-1.5 rounded border border-border bg-muted px-1 text-xs text-muted-foreground">
              {t("Machine translation")}
            </span>
          )}
          {s.text}
        </span>
      ))}
    </span>
  );
}

function SolutionBlock({ solutions }: { solutions: PreviewSolution[] }) {
  const { t } = useTranslation();
  if (solutions.length === 0) {
    return <p className="text-sm text-muted-foreground">{t("No solution stored")}</p>;
  }
  return (
    <ul className="space-y-3">
      {solutions.map((s) => (
        <li key={`${s.origin}:${s.solution_ref}`} className="rounded-lg border border-border bg-background p-3 text-sm">
          <div className="mb-2 flex flex-wrap items-center gap-1.5">
            <Badge>{t(ORIGIN_LABEL[s.origin] ?? s.origin)}</Badge>
            <Badge
              tone={s.verification_status === "verified" ? "success" : s.verification_status === "failed" ? "destructive" : undefined}
            >
              {t(VERIFICATION_LABEL[s.verification_status])}
            </Badge>
          </div>
          {s.final_answer && (
            <p className="mb-1 text-foreground">{t("Final answer: {{answer}}", { answer: s.final_answer })}</p>
          )}
          {s.text && <p className="whitespace-pre-wrap break-words text-foreground">{s.text}</p>}
        </li>
      ))}
    </ul>
  );
}

/**
 * Preview of a source's items. The solution is fetched only when an
 * administrator expands it, from the one route that returns solutions.
 */
export function ItemPreview({
  sourceId,
  mode,
  stats,
}: {
  sourceId: string;
  mode: DisplayMode;
  stats: SourceStats | null;
}) {
  const { t } = useTranslation();
  // null = every chapter, "" = items that have no chapter.
  const [chapter, setChapter] = useState<string | null>(null);
  const [offset, setOffset] = useState(0);
  const [items, setItems] = useState<PreviewItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [openId, setOpenId] = useState<string | null>(null);
  const [detail, setDetail] = useState<{ item: PreviewItem; solutions: PreviewSolution[] } | null>(null);
  const [detailError, setDetailError] = useState("");
  const [showSolution, setShowSolution] = useState(false);
  // Request tokens: a response is applied only if no newer request of its kind started meanwhile.
  const listToken = useRef(0);
  const openToken = useRef(0);

  const load = useCallback(async () => {
    const token = ++listToken.current;
    setLoading(true);
    setError("");
    try {
      const page = await listSourceItems(sourceId, { chapterKey: chapter, limit: PAGE, offset });
      if (token !== listToken.current) return;
      setItems(page.items);
      setTotal(page.total);
    } catch (e) {
      if (token !== listToken.current) return;
      setError(e instanceof Error ? e.message : t("Failed to load questions"));
    } finally {
      if (token === listToken.current) setLoading(false);
    }
  }, [sourceId, chapter, offset, t]);

  useEffect(() => {
    void load();
  }, [load]);

  async function open(item: PreviewItem) {
    const token = ++openToken.current;
    if (openId === item.item_id) {
      setOpenId(null);
      return;
    }
    setOpenId(item.item_id);
    setDetail(null);
    setDetailError("");
    setShowSolution(false);
    try {
      const loaded = await getItemPreview(item.item_id);
      if (token !== openToken.current) return;
      setDetail(loaded);
    } catch (e) {
      if (token !== openToken.current) return;
      setDetailError(e instanceof Error ? e.message : t("Failed to load the question"));
    }
  }

  return (
    <section data-testid="item-preview">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-semibold text-foreground">{t("Question preview")}</h2>
        <select
          aria-label={t("Chapter")}
          value={chapter === null ? ALL : chapter === "" ? NONE : chapter}
          onChange={(e) => {
            const v = e.target.value;
            setChapter(v === ALL ? null : v === NONE ? "" : v);
            setOffset(0);
            openToken.current++;
            setOpenId(null);
          }}
          className="min-h-8 max-w-full rounded-lg border border-border bg-card px-2 py-1 text-sm text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
        >
          <option value={ALL}>{t("All chapters")}</option>
          {(stats?.chapters ?? []).map((c) => (
            <option key={c.chapter_key || NONE} value={c.chapter_key || NONE}>
              {c.chapter_label || c.chapter_key || t("(no chapter)")}
            </option>
          ))}
        </select>
      </div>

      {error && <p role="alert" className="mb-2 text-sm text-destructive">{error}</p>}
      {!loading && items.length === 0 && !error && (
        <p className="rounded-lg border border-dashed border-border px-3 py-4 text-center text-sm text-muted-foreground">
          {t("No questions yet")}
        </p>
      )}

      <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border">
        {items.map((item) => {
          const expanded = openId === item.item_id;
          return (
            <li key={item.item_id} className="bg-card">
              <button
                type="button"
                onClick={() => void open(item)}
                aria-expanded={expanded}
                className="flex w-full items-start gap-2 px-3 py-2.5 text-left hover:bg-muted focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
              >
                {expanded ? <ChevronDown size={14} className="mt-1 shrink-0" /> : <ChevronRight size={14} className="mt-1 shrink-0" />}
                <span className="w-12 shrink-0 text-sm font-medium tabular-nums text-foreground">{item.number_label}</span>
                <span className="min-w-0 flex-1">
                  {expanded ? (
                    <Stems item={item} mode={mode} />
                  ) : (
                    <span className="line-clamp-2 break-words text-sm text-foreground">
                      {stemsForMode(mode, item.stem, item.stem_translated)[0].text}
                    </span>
                  )}
                  <span className="mt-1 flex flex-wrap gap-1">
                    <Badge>{t(QTYPE_LABEL[item.qtype] ?? item.qtype)}</Badge>
                    {item.status !== "active" && (
                      <Badge tone={item.status === "stale" ? "warning" : undefined}>{t(STATUS_LABEL[item.status])}</Badge>
                    )}
                    {item.gradable && <Badge tone="success">{t("Scorable")}</Badge>}
                  </span>
                </span>
              </button>
              {expanded && (
                <div className="space-y-3 border-t border-border bg-background px-4 py-3">
                  {item.options.length > 0 && (
                    <ul className="space-y-1 text-sm text-foreground">
                      {item.options.map((o) => (
                        <li key={o.label}>
                          <span className="mr-1.5 font-medium">{o.label}.</span>
                          {o.body}
                        </li>
                      ))}
                    </ul>
                  )}
                  <p className="text-xs text-muted-foreground">
                    {[
                      item.chapter_label || item.chapter_key,
                      item.page != null ? t("Book page {{n}}", { n: item.page }) : "",
                      t(VERIFIABILITY_INFO[item.verifiability].label),
                      t(ANSWER_STATUS_LABEL[item.answer_status]),
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                    {detail && detail.item.kp_labels && detail.item.kp_labels.length > 0 && ` · ${detail.item.kp_labels.join(", ")}`}
                  </p>
                  {detailError && (
                    <p role="alert" className="text-sm text-destructive">
                      {detailError}
                    </p>
                  )}
                  <div>
                    <button
                      type="button"
                      onClick={() => setShowSolution((v) => !v)}
                      aria-expanded={showSolution}
                      disabled={!detail}
                      className="inline-flex min-h-8 items-center gap-1 rounded-lg border border-border bg-card px-3 py-1 text-sm text-foreground hover:bg-muted focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
                    >
                      {showSolution ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                      {showSolution ? t("Hide solution") : t("Show solution")}
                    </button>
                    {showSolution && detail && (
                      <div className="mt-2" data-testid="solution">
                        <SolutionBlock solutions={detail.solutions} />
                      </div>
                    )}
                  </div>
                </div>
              )}
            </li>
          );
        })}
      </ul>

      {total > PAGE && (
        <div className="mt-3 flex items-center justify-between text-sm text-muted-foreground">
          <button
            type="button"
            disabled={offset === 0}
            onClick={() => setOffset(Math.max(0, offset - PAGE))}
            className="min-h-8 rounded-lg border border-border px-3 py-1 text-foreground hover:bg-muted focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-40"
          >
            {t("Previous page")}
          </button>
          <span className="tabular-nums">
            {t("Page {{page}} of {{pages}}", { page: Math.floor(offset / PAGE) + 1, pages: Math.ceil(total / PAGE) })}
          </span>
          <button
            type="button"
            disabled={offset + PAGE >= total}
            onClick={() => setOffset(offset + PAGE)}
            className="min-h-8 rounded-lg border border-border px-3 py-1 text-foreground hover:bg-muted focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-40"
          >
            {t("Next page")}
          </button>
        </div>
      )}
    </section>
  );
}
