"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useTranslation } from "react-i18next";
import { BookPlus, Library, SearchX } from "lucide-react";
import { fetchAuthStatus } from "@/lib/auth";
import { Button } from "@/shared/ui/Button";
import { EmptyState } from "@/shared/ui/EmptyState";
import { InlineAlert } from "@/shared/ui/InlineAlert";
import { BackToSources, SourceDetail } from "@/features/question-sources/components/SourceDetail";
import { SourceFormDialog } from "@/features/question-sources/components/SourceFormDialog";
import { SourceList, sourceHref } from "@/features/question-sources/components/SourceList";
import {
  createSource,
  listSources,
  setSourceEnabled,
  updateSource,
  type QuestionSource,
  type SourceInput,
} from "@/lib/question-sources-api";

export default function QuestionSourcesPage() {
  return (
    <Suspense fallback={null}>
      <QuestionSourcesInner />
    </Suspense>
  );
}

/**
 * Administrator page for question sources. The overview lists them; `?source=<id>` shows one source's
 * numbers and questions, so the browser's back button returns to the list.
 */
function QuestionSourcesInner() {
  const router = useRouter();
  const selectedId = useSearchParams().get("source");
  const { t } = useTranslation();
  const [sources, setSources] = useState<QuestionSource[]>([]);
  const [loading, setLoading] = useState(true);
  // An error belongs to the view it happened in, so it does not follow the administrator into another source.
  const [errorState, setErrorState] = useState<{ message: string; view: string | null } | null>(null);
  const [listFailed, setListFailed] = useState(false);
  const viewRef = useRef(selectedId);
  useEffect(() => {
    viewRef.current = selectedId;
  }, [selectedId]);
  const setError = useCallback((message: string) => {
    setErrorState(message ? { message, view: viewRef.current } : null);
  }, []);
  // A failed list load stays visible everywhere until a retry succeeds.
  const error = errorState && (listFailed || errorState.view === selectedId) ? errorState.message : "";
  const [busyId, setBusyId] = useState<string | null>(null);
  const [dialog, setDialog] = useState<{ source: QuestionSource | null; expandRanges?: boolean } | null>(null);
  const [dialogBusy, setDialogBusy] = useState(false);
  const [dialogError, setDialogError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      setSources(await listSources());
      setListFailed(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Failed to load question sources"));
      setListFailed(true);
    } finally {
      setLoading(false);
    }
  }, [t, setError]);

  useEffect(() => {
    fetchAuthStatus()
      .then((status) => {
        if (!status?.authenticated) {
          router.replace("/login");
          return;
        }
        if (status.role !== "admin") {
          router.replace("/");
          return;
        }
        void load();
      })
      .catch((e) => {
        setError(e instanceof Error ? e.message : t("Failed to load question sources"));
        setListFailed(true);
        setLoading(false);
      });
  }, [router, load, t, setError]);

  const replace = (next: QuestionSource) =>
    setSources((rows) => rows.map((r) => (r.source_id === next.source_id ? { ...r, ...next } : r)));

  const openForm = (source: QuestionSource | null, expandRanges = false) => {
    setDialogError("");
    setDialog({ source, expandRanges });
  };

  async function submitDialog(input: SourceInput) {
    setDialogBusy(true);
    setDialogError("");
    try {
      if (dialog?.source) {
        replace(await updateSource(dialog.source.source_id, input));
      } else {
        // A new source opens straight away: that is where the administrator looks next.
        // Kept in the list even if the reload below fails, so its detail never says it does not exist.
        const created = await createSource(input);
        setSources((rows) => (rows.some((r) => r.source_id === created.source_id) ? rows : [...rows, created]));
        void load();
        router.push(sourceHref(created.source_id));
      }
      setDialog(null);
    } catch (e) {
      setDialogError(e instanceof Error ? e.message : t("Failed to save"));
    } finally {
      setDialogBusy(false);
    }
  }

  async function toggleEnabled(source: QuestionSource) {
    setBusyId(source.source_id);
    setError("");
    try {
      replace(await setSourceEnabled(source.source_id, !source.enabled));
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Failed to update"));
    } finally {
      setBusyId(null);
    }
  }

  const requestToggle = (source: QuestionSource) => void toggleEnabled(source);

  const selected = selectedId ? sources.find((s) => s.source_id === selectedId) ?? null : null;
  const errorBanner = error ? (
    <InlineAlert
      tone="danger"
      className="mb-4"
      action={
        listFailed ? (
          <Button variant="secondary" size="sm" onClick={() => void load()}>
            {t("Retry")}
          </Button>
        ) : undefined
      }
    >
      {error}
    </InlineAlert>
  ) : null;

  let body: React.ReactNode;
  if (loading && sources.length === 0) {
    body = (
      <div className="space-y-px overflow-hidden rounded-xl" aria-hidden>
        {[0, 1, 2].map((i) => (
          <div key={i} className="h-16 animate-pulse bg-muted motion-reduce:animate-none" />
        ))}
      </div>
    );
  } else if (selectedId) {
    body = selected ? (
      <>
        {errorBanner}
        <SourceDetail
          key={selected.source_id}
          source={selected}
          busy={busyId === selected.source_id}
          onToggleEnabled={() => requestToggle(selected)}
          onEdit={() => openForm(selected)}
        />
      </>
    ) : (
      <>
        <BackToSources />
        {listFailed && errorBanner ? errorBanner : (
          <div className="rounded-xl border border-border bg-card">
            <EmptyState icon={<SearchX aria-hidden size={20} />} title={t("This source does not exist")} />
          </div>
        )}
      </>
    );
  } else {
    body = (
      <>
        <header className="mb-6 flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="min-w-0">
            <h1 className="font-sans text-xl font-semibold text-foreground">{t("Question sources")}</h1>
          </div>
          {sources.length > 0 && (
            <Button size="sm" className="self-start" icon={<BookPlus aria-hidden size={14} />} onClick={() => openForm(null)}>
              {t("Register source")}
            </Button>
          )}
        </header>
        {errorBanner}
        {sources.length > 0 ? (
          <SourceList
            sources={sources}
            busyId={busyId}
            onToggleEnabled={requestToggle}
            onCheckRanges={(source) => openForm(source, true)}
          />
        ) : (
          !error && (
            <div className="rounded-xl border border-border bg-card" data-testid="empty-state">
              <EmptyState
                icon={<Library aria-hidden size={20} />}
                title={t("No question sources yet")}
                action={
                  <Button icon={<BookPlus aria-hidden size={16} />} onClick={() => openForm(null)}>
                    {t("Register your first source")}
                  </Button>
                }
              />
            </div>
          )
        )}
      </>
    );
  }

  return (
    <div data-admin-question-sources>
      <main>{body}</main>

      <SourceFormDialog
        open={dialog !== null}
        source={dialog?.source ?? null}
        expandPageRanges={dialog?.expandRanges}
        busy={dialogBusy}
        error={dialogError}
        onSubmit={(input) => void submitDialog(input)}
        onCancel={() => setDialog(null)}
      />
    </div>
  );
}
