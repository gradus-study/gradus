// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import { Plus } from "lucide-react";
import { useTranslation } from "react-i18next";

import { deleteKbFile } from "@/features/knowledge/api/client";
import { OcrQueueClient } from "@/features/knowledge/api/ocrQueue";
import { useAuthStatus } from "@/hooks/useAuthStatus";
import { readerPageRoute } from "@/lib/learning-routes";
import { decodeResourceSegment } from "@/lib/resource-routes";

import { TmPageHead } from "../learning/TmPageHead";
import { KnowledgeCatalogClient } from "./catalog-api";
import {
  CatalogQuery,
  LibraryPermissions,
  type CatalogBook,
  type CatalogBookRow,
} from "./catalog-model";
import { KnowledgeBookDetail } from "./KnowledgeBookDetail";
import { KnowledgeBookList } from "./KnowledgeBookList";
import { KnowledgeLibraryMenu } from "./KnowledgeLibraryMenu";
import { KnowledgeSearchBar } from "./KnowledgeSearchBar";
import { KnowledgeTabs } from "./KnowledgeTabs";
import { KnowledgeBookRows } from "./ocr-queue-model";
import { TmNewLibraryDialog } from "./TmNewLibraryDialog";
import { TmUploadDialog } from "./TmUploadDialog";
import { useCatalogPolling } from "./useCatalogPolling";
import {
  useDebouncedSearch,
  useKnowledgeCatalog,
} from "./useKnowledgeCatalog";
import { useKnowledgePermissions } from "./useKnowledgePermissions";
import { useOcrQueue } from "./useOcrQueue";
import { useTextlessFiles } from "./useTextlessFiles";
import "./knowledge.css";

const CATALOGUE_PATH = "/knowledge-bases";
/** The endpoint's maximum page size; deep links use it so the named book is listed. */
const BOOK_DEEP_LINK_LIMIT = 200;
/** A failed presence lookup backs off exponentially, then waits for a snapshot. */
const PRESENCE_MAX_ATTEMPTS = 3;
const PRESENCE_RETRY_BASE_MS = 1_000;

/**
 * The knowledge-base page in Gradus: find a book by library, title,
 * author or ISBN, check whether it is readable, and — when the account may
 * write — put a file into a library or maintain one. The catalogue endpoint
 * is the only read model; this page never invents an OCR percentage.
 */
export function TmKnowledgePage() {
  const { t } = useTranslation();
  const router = useRouter();
  const pathname = usePathname() ?? "";
  const searchParams = useSearchParams();
  const routeParams = useParams<{ kbName?: string }>();
  const auth = useAuthStatus();
  const idPrefix = useId().replace(/[^A-Za-z0-9_-]/g, "");
  const search = useDebouncedSearch();

  const legacyName = decodeResourceSegment(routeParams.kbName);
  const kbParam = searchParams.get("kb");
  // `book` is the catalogue's document key, the same identity the reader
  // encodes, so a reader link and a catalogue link name the same book.
  const bookParam = searchParams.get("book")?.trim() || null;
  const section = searchParams.get("section");
  const engine = searchParams.get("engine");
  const redirecting = section === "engines" || Boolean(engine);

  const [discipline, setDiscipline] = useState<string | null>(null);
  const [selectedBookId, setSelectedBookId] = useState<string | null>(null);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [uploadTargetId, setUploadTargetId] = useState<string | null>(null);
  const [newLibraryOpen, setNewLibraryOpen] = useState(false);
  const [newLibraryName, setNewLibraryName] = useState("");
  const [uploadedCount, setUploadedCount] = useState<number | null>(null);
  const [staleLink, setStaleLink] = useState(false);
  // Books whose failed OCR upload was deleted but whose catalogue row is
  // still in the last snapshot. The stable id and its library, not the
  // object, name the book: a later snapshot carries a new object for the
  // same row and must stay hidden. A complete, unnarrowed snapshot can clear
  // a tombstone, and so does a server-confirmed answer for this one book, so
  // a large library never has to be paged through in full.
  const [dismissedBooks, setDismissedBooks] = useState<
    Array<{
      bookId: string;
      kbId: string;
      documentKey: string | null;
      /** The server said the book is gone; the next snapshot may drop this. */
      confirmed?: boolean;
    }>
  >([]);
  // Libraries whose tab or detail has been shown once. Their OCR queue is
  // read from then on; the ones never opened stay unread.
  const [shownKbIds, setShownKbIds] = useState<string[]>([]);
  const rowFocusRef = useRef<HTMLElement | null>(null);
  const uploadFocusRef = useRef<HTMLElement | null>(null);
  const newLibraryFocusRef = useRef<HTMLElement | null>(null);
  // The `book=` value already mirrored into local selection. Closing the
  // detail clears the selection and the address bar; this guard keeps the
  // effect from reopening it on the render before the URL catches up.
  const appliedBookParamRef = useRef<string | null>(null);
  // Per-tombstone presence attempts. A retry has to survive catalogue
  // changes without re-sending the lookups still in flight or backing off.
  const presenceRetriesRef = useRef(
    new Map<
      string,
      { attempts: number; nextAt: number; token: number }
    >(),
  );
  const presenceTokenRef = useRef(0);
  const presenceAbortRef = useRef<AbortController | null>(null);
  const [presenceTick, setPresenceTick] = useState(0);

  useEffect(() => {
    const retries = presenceRetriesRef.current;
    return () => {
      presenceAbortRef.current?.abort();
      presenceAbortRef.current = null;
      retries.clear();
    };
  }, []);

  const query = useMemo(
    () =>
      new CatalogQuery({
        kbId: kbParam,
        search: search.term,
        discipline,
        // A deep link may point past the first page of a large library; ask
        // for the endpoint's maximum so the named book is actually present.
        limit: bookParam ? BOOK_DEEP_LINK_LIMIT : undefined,
      }),
    [kbParam, bookParam, search.term, discipline],
  );
  const {
    status,
    catalog: snapshot,
    snapshotQuery,
    loadingMore,
    refresh,
    loadMore,
  } = useKnowledgeCatalog(query, { isAdmin: auth.isAdmin });
  const catalog = useTextlessFiles(snapshot, kbParam);

  const tabs = useMemo(() => catalog?.tabs() ?? [], [catalog]);
  const activeLibrary = catalog?.library(kbParam) ?? null;
  const selectedBook = catalog?.book(selectedBookId) ?? null;
  // Queue state is read for the library on screen plus every library whose
  // tab or detail was shown.
  const ocrSources = useMemo(
    () => {
      const shown = [...shownKbIds];
      if (selectedBook?.kbId && !shown.includes(selectedBook.kbId)) {
        shown.push(selectedBook.kbId);
      }
      return (
        catalog?.ocrQueueLibraries(activeLibrary?.kbId ?? null, shown) ?? []
      ).map((library) => ({ kbId: library.kbId }));
    },
    [catalog, activeLibrary, selectedBook, shownKbIds],
  );
  // A library opened from a link is on screen even when its tab was never
  // clicked. Keeping it in `shownKbIds` means switching to "all libraries"
  // does not drop the queue rows the page has just read.
  useEffect(() => {
    const opened = [activeLibrary?.kbId, selectedBook?.kbId].filter(
      (kbId): kbId is string => Boolean(kbId),
    );
    if (!opened.length) return;
    // The opened library is a URL fact mirrored into the page's own queue
    // state; this effect exists to persist it, not to derive a render value.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setShownKbIds((previous) => {
      const missing = opened.filter((kbId) => !previous.includes(kbId));
      return missing.length ? [...previous, ...missing] : previous;
    });
  }, [activeLibrary, selectedBook]);
  // A complete, unnarrowed snapshot can still catch the catalogue up: once
  // such a snapshot of the book's library omits it, the delete has landed on
  // both sides and the entry is forgotten. A snapshot for another library, a
  // search, a discipline or a truncated page proves nothing.
  // A server-confirmed tombstone can clear without a complete snapshot, but
  // only from a snapshot of its own library that no longer lists the book: a
  // stale page, a merged page or a late old snapshot still listing it must
  // not revive the deleted row.
  useEffect(() => {
    if (!catalog || !snapshotQuery) return;
    const unnarrowed = !snapshotQuery.search && !snapshotQuery.discipline;
    const complete = catalog.complete && unnarrowed;
    const covers = (kbId: string) =>
      !snapshotQuery.kbId || snapshotQuery.kbId === kbId;
    const present = new Set(
      catalog.items.map((book) => `${book.kbId}\u0000${book.bookId}`),
    );
    // Tombstones are derived from the newest snapshot, so adjusting them when
    // it changes is this effect's purpose.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setDismissedBooks((previous) => {
      const kept = previous.filter((entry) => {
        if (!unnarrowed || !covers(entry.kbId)) return true;
        const listed = present.has(`${entry.kbId}\u0000${entry.bookId}`);
        // The server said this book is gone. Keep hiding it while a stale or
        // merged snapshot still lists it; only a snapshot that no longer does
        // can drop the tombstone.
        if (entry.confirmed) return listed;
        // Without a confirmation, only a complete snapshot can prove that an
        // omitted book is really gone.
        return !complete || listed;
      });
      return kept.length === previous.length ? previous : kept;
    });
  }, [catalog, snapshotQuery]);
  // A large library may never produce a complete snapshot. Ask the server
  // about each tombstoned document instead: an absent answer marks the entry
  // confirmed (one more snapshot clears it), and a present answer means the
  // same file was uploaded again, so the tombstone can go at once. A failed
  // lookup backs off per tombstone: a catalogue change or another
  // tombstone's confirmation must not stampede the retry. A queue-only
  // tombstone has no document key to ask about, so it waits for a complete
  // snapshot of its library.
  useEffect(() => {
    if (!catalog) return;
    const keyOf = (entry: { bookId: string; kbId: string }) =>
      `${entry.kbId}\u0000${entry.bookId}`;
    const pending = dismissedBooks.filter(
      (entry) => entry.documentKey && !entry.confirmed,
    );
    const live = new Set(pending.map(keyOf));
    for (const key of presenceRetriesRef.current.keys()) {
      if (!live.has(key)) presenceRetriesRef.current.delete(key);
    }
    if (!pending.length) return;

    const now = Date.now();
    const due: typeof pending = [];
    let retryAt: number | null = null;
    for (const entry of pending) {
      const retry = presenceRetriesRef.current.get(keyOf(entry));
      if (!retry) {
        due.push(entry);
        continue;
      }
      if (retry.attempts >= PRESENCE_MAX_ATTEMPTS) continue;
      if (retry.nextAt === Number.POSITIVE_INFINITY) continue;
      if (retry.nextAt <= now) {
        due.push(entry);
        continue;
      }
      retryAt = retryAt === null ? retry.nextAt : Math.min(retryAt, retry.nextAt);
    }
    if (!due.length) {
      if (retryAt === null) return;
      const timer = setTimeout(
        () => setPresenceTick((value) => value + 1),
        Math.max(0, retryAt - Date.now()),
      );
      return () => clearTimeout(timer);
    }

    presenceAbortRef.current ??= new AbortController();
    const signal = presenceAbortRef.current.signal;
    const sent = due.map((entry) => {
      const key = keyOf(entry);
      const token = ++presenceTokenRef.current;
      const attempts = (presenceRetriesRef.current.get(key)?.attempts ?? 0) + 1;
      presenceRetriesRef.current.set(key, {
        attempts,
        nextAt: Number.POSITIVE_INFINITY,
        token,
      });
      return { entry, token };
    });
    void Promise.all(
      sent.map(async ({ entry, token }) => {
        const documentKey = entry.documentKey;
        if (!documentKey) return { entry, token, presence: null };
        try {
          return {
            entry,
            token,
            presence: await KnowledgeCatalogClient.bookPresence(
              entry.kbId,
              documentKey,
              signal,
            ),
          };
        } catch {
          return { entry, token, presence: null };
        }
      }),
    ).then((answers) => {
      if (signal.aborted) return;
      const absent = new Set<string>();
      const present = new Set<string>();
      let retryAt: number | null = null;
      for (const { entry, token, presence } of answers) {
        const key = keyOf(entry);
        const retry = presenceRetriesRef.current.get(key);
        if (!retry || retry.token !== token) continue;
        if (!presence) {
          if (retry.attempts >= PRESENCE_MAX_ATTEMPTS) continue;
          const delay = PRESENCE_RETRY_BASE_MS * 2 ** (retry.attempts - 1);
          const nextAt = Date.now() + delay;
          presenceRetriesRef.current.set(key, { ...retry, nextAt });
          retryAt = retryAt === null ? nextAt : Math.min(retryAt, nextAt);
          continue;
        }
        presenceRetriesRef.current.delete(key);
        (presence.present ? present : absent).add(entry.bookId);
      }
      if (retryAt !== null) {
        setPresenceTick((value) => value + 1);
      }
      if (!absent.size && !present.size) return;
      setDismissedBooks((previous) =>
        previous
          .filter((entry) => !present.has(entry.bookId))
          .map((entry) =>
            absent.has(entry.bookId) ? { ...entry, confirmed: true } : entry,
          ),
      );
    });
    // The batch above can still be in flight; another tombstone waiting out
    // its own backoff must not be held hostage by it.
    if (retryAt !== null) {
      const timer = setTimeout(
        () => setPresenceTick((value) => value + 1),
        Math.max(0, retryAt - Date.now()),
      );
      return () => clearTimeout(timer);
    }
  }, [catalog, dismissedBooks, presenceTick]);
  // Only the tab on screen can show a pending row, so only its libraries are
  // polled; "all libraries" polls every library whose rows the page read.
  const ocrPollKbIds = useMemo(
    () =>
      activeLibrary
        ? [activeLibrary.kbId]
        : ocrSources.map((source) => source.kbId),
    [activeLibrary, ocrSources],
  );
  // A library whose catalogue rows are still queued or running stays polled
  // even when its queue lists no pending row yet.
  const ocrCatalogPendingKbIds = useMemo(
    () => catalog?.ocrPendingKbIds(ocrPollKbIds) ?? [],
    [catalog, ocrPollKbIds],
  );
  const ocrQueue = useOcrQueue(
    ocrSources,
    ocrPollKbIds,
    ocrCatalogPendingKbIds,
  );
  // A catalogue row the queue has already settled but the catalogue has not
  // updated keeps the poll alive, so the stale word is never the last one.
  const ocrUnsettledKbIds = useMemo(
    () =>
      catalog?.ocrUnsettledKbIds(ocrPollKbIds, (kbId, book) =>
        ocrQueue.index.stateFor(kbId, book),
      ) ?? [],
    [catalog, ocrPollKbIds, ocrQueue.index],
  );
  const activeTab = useMemo(
    () =>
      tabs.find((tab) => tab.id === (activeLibrary?.kbId ?? null)) ?? null,
    [activeLibrary, tabs],
  );
  const activePermissions = useKnowledgePermissions(activeLibrary);
  const writableLibraries = useMemo(
    () =>
      catalog
        ? LibraryPermissions.writableLibraries(catalog.libraries, auth.isAdmin)
        : [],
    [catalog, auth.isAdmin],
  );
  const canUpload = activeLibrary
    ? activePermissions.canUpload
    : writableLibraries.length > 0;
  const selectedLibrary = selectedBook
    ? (catalog?.library(selectedBook.kbId) ?? null)
    : null;
  const selectedPermissions = new LibraryPermissions(
    selectedLibrary,
    auth.isAdmin,
  );
  const selectedCanReupload = Boolean(
    selectedBook && selectedPermissions.canUpload,
  );
  // The detail reads the same status the list does.
  const selectedQueue = selectedBook
    ? ocrQueue.index.statusFor(selectedBook.kbId, selectedBook)
    : null;
  const selectedQueueState = selectedBook
    ? ocrQueue.index.stateFor(selectedBook.kbId, selectedBook)
    : null;
  const selectedFailedFileId =
    selectedQueue?.failed && selectedQueue.fileId
      ? selectedQueue.fileId
      : null;
  const selectedReaderId = selectedBook
    ? selectedPermissions.readerBookId(selectedBook)
    : null;
  const selectedReaderHref = selectedReaderId
    ? readerPageRoute(selectedReaderId)
    : undefined;
  const hasFilter = Boolean(search.term.trim() || discipline);
  const bookRows = useMemo(
    () =>
      KnowledgeBookRows.build(catalog, ocrQueue.index, {
        allTab: !activeLibrary,
        kbId: activeLibrary?.kbId ?? null,
        etAlLabel: t("et al."),
      }),
    [catalog, ocrQueue.index, activeLibrary, t],
  );
  const rows = bookRows.rows.filter(
    (row) =>
      !dismissedBooks.some(
        (entry) =>
          entry.bookId === row.book.bookId && entry.kbId === row.book.kbId,
      ),
  );
  const pendingRows = hasFilter ? [] : bookRows.pending;

  const refreshSilently = useCallback(() => {
    void refresh({ silent: true });
  }, [refresh]);

  // The address bar is the page's selection state: `kb` names the tab and
  // `book` the open detail, so a shared link lands on the same book.
  const replaceCatalogue = useCallback(
    (next: { kb?: string | null; book?: string | null }) => {
      const params = new URLSearchParams();
      if (next.kb?.trim()) params.set("kb", next.kb.trim());
      if (next.book?.trim()) params.set("book", next.book.trim());
      const query = params.toString();
      router.replace(
        query ? `${CATALOGUE_PATH}?${query}` : CATALOGUE_PATH,
        { scroll: false },
      );
    },
    [router],
  );

  useCatalogPolling({
    libraries: catalog?.libraries ?? [],
    refresh: refreshSilently,
    refreshQueue: ocrQueue.poll,
    selectedUnavailable: activeLibrary
      ? !activeLibrary.available
      : catalog?.total === 0 && catalog.libraries.some((library) => !library.available),
    queuePending:
      ocrQueue.polling ||
      ocrUnsettledKbIds.length > 0 ||
      catalog?.processing === true,
  });

  // The old knowledge-centre settings are gone in this layout: retrieval is
  // library_search only, so the engine picker cannot change anything here.
  useEffect(() => {
    if (!redirecting || auth.loading) return;
    router.replace(auth.isAdmin ? "/settings" : "/knowledge-bases", {
      scroll: false,
    });
  }, [auth.isAdmin, auth.loading, redirecting, router]);

  // Saved `/knowledge-bases/<name>` links resolve to the qualified id; a
  // library that is gone or hidden falls back to "all" with one plain line.
  useEffect(() => {
    if (status !== "ready" || !catalog) return;
    if (legacyName && pathname !== "/knowledge-bases") {
      const target = catalog.resolveLegacy(legacyName);
      if (target) {
        replaceCatalogue({ kb: target.kbId, book: bookParam });
      } else {
        queueMicrotask(() => {
          setStaleLink(true);
          router.replace("/knowledge-bases", { scroll: false });
        });
      }
      return;
    }
    if (!kbParam || catalog.library(kbParam)) return;
    // A `?kb=` may still carry a library name (the reader only knows the name);
    // resolve it once to the qualified id and keep the opened book.
    const resolved = catalog.resolveLegacy(kbParam);
    if (resolved) {
      replaceCatalogue({ kb: resolved.kbId, book: bookParam });
      return;
    }
    queueMicrotask(() => {
      setStaleLink(true);
      router.replace("/knowledge-bases", { scroll: false });
    });
  }, [
    bookParam,
    catalog,
    kbParam,
    legacyName,
    pathname,
    replaceCatalogue,
    router,
    status,
  ]);

  // A `book=` deep link opens that book's detail once the catalogue lists it.
  useEffect(() => {
    if (status !== "ready" || !catalog) return;
    if (appliedBookParamRef.current === bookParam) return;
    if (!bookParam) {
      appliedBookParamRef.current = null;
      return;
    }
    // A named library waits for its id: the first request may have answered
    // 404 and fallen back to every library.
    if (kbParam && !activeLibrary) return;
    const match = catalog.items.find(
      (book) =>
        book.documentKey === bookParam &&
        (!activeLibrary || book.kbId === activeLibrary.kbId),
    );
    if (!match) return;
    appliedBookParamRef.current = bookParam;
    if (match.bookId === selectedBookId) return;
    // Mirroring the address bar's book into local selection is this effect's
    // whole purpose, not a render-time derivation.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setSelectedBookId(match.bookId);
  }, [activeLibrary, bookParam, catalog, kbParam, selectedBookId, status]);

  const selectTab = useCallback(
    (id: string | null) => {
      setStaleLink(false);
      setSelectedBookId(null);
      replaceCatalogue({ kb: id });
      if (id) {
        setShownKbIds((previous) =>
          previous.includes(id) ? previous : [...previous, id],
        );
      }
    },
    [replaceCatalogue],
  );

  const changeDiscipline = (value: string | null) => {
    setSelectedBookId(null);
    setDiscipline(value);
    if (bookParam) replaceCatalogue({ kb: activeLibrary?.kbId ?? kbParam });
  };

  const changeSearch = (value: string) => {
    setSelectedBookId(null);
    search.update(value);
    if (bookParam) replaceCatalogue({ kb: activeLibrary?.kbId ?? kbParam });
  };

  const clearFilters = () => {
    setSelectedBookId(null);
    search.clear();
    setDiscipline(null);
    if (bookParam) replaceCatalogue({ kb: activeLibrary?.kbId ?? kbParam });
  };

  const openUpload = () => {
    if (!canUpload) return;
    setUploadOpen(true);
  };

  // Cancelling (or dismissing) the dialog drops the row it was opened from,
  // so the next upload starts from the page's own default library again.
  const closeUpload = () => {
    setUploadOpen(false);
    setUploadTargetId(null);
  };

  const canReuploadRow = useCallback(
    (row: CatalogBookRow) =>
      new LibraryPermissions(
        catalog?.library(row.book.kbId) ?? null,
        auth.isAdmin,
      ).canUpload,
    [catalog, auth.isAdmin],
  );

  const reuploadBook = useCallback(
    (row: CatalogBookRow) => {
      if (!canReuploadRow(row)) return;
      // A re-upload of the same file (same sha256) into the same KB is the
      // same queue row: `_file_id(kb, sha256)` keys it, and enqueueing a
      // `failed_or_manual` row returns it to `queued` with its error history
      // kept (deeptutor/services/ocr_incremental/queue.py:123,499). A
      // different file hashes to a different id and becomes a new row, which
      // is intended.
      setUploadTargetId(row.book.kbId);
      setUploadOpen(true);
    },
    [canReuploadRow],
  );

  // A failed upload is cleared through its queue row: the queue owns the
  // staged copy and the library state an interrupted ingest left behind. A
  // catalogue refresh then moves the library's counts.
  const deleteFailedFile = useCallback(
    async (kbId: string, fileId: string, book: CatalogBook) => {
      // The DELETE is the only step whose failure means "Delete failed".
      await OcrQueueClient.remove(kbId, fileId);
      ocrQueue.discard(kbId, fileId);
      setDismissedBooks((previous) =>
        previous.some(
          (entry) => entry.bookId === book.bookId && entry.kbId === book.kbId,
        )
          ? previous
          : [
              ...previous,
              {
                bookId: book.bookId,
                kbId: book.kbId,
                documentKey: book.documentKey,
              },
            ],
      );
      if (selectedBookId === book.bookId) {
        setSelectedBookId(null);
        replaceCatalogue({ kb: activeLibrary?.kbId ?? kbParam });
      }
      // Follow-up reads are advisory: a failed refresh must not turn a
      // successful delete into an error. The row stays removed optimistically
      // and the next poll or focus reads the queue again.
      ocrQueue.refresh(kbId);
      try {
        await refresh({ silent: true });
      } catch {
        // The catalogue keeps its previous snapshot; polling/focus retries.
      }
    },
    [
      activeLibrary?.kbId,
      kbParam,
      ocrQueue,
      refresh,
      replaceCatalogue,
      selectedBookId,
    ],
  );

  const deleteFailedBook = useCallback(
    async (row: CatalogBookRow) => {
      const fileId = row.queueStatus?.fileId;
      if (!fileId || !canReuploadRow(row)) return;
      await deleteFailedFile(row.book.kbId, fileId, row.book);
    },
    [canReuploadRow, deleteFailedFile],
  );

  const openNewLibrary = () => {
    const ownsLibrary = catalog?.libraries.some(
      (library) => library.source === "user",
    );
    setNewLibraryName(
      !auth.isAdmin && !ownsLibrary ? t("My materials") : "",
    );
    setNewLibraryOpen(true);
  };

  const handleUploaded = async (count: number, libraryId: string) => {
    closeUpload();
    setUploadedCount(count > 0 ? count : null);
    // An upload from the all-libraries view may target a library no tab has
    // shown. Read its queue now and keep reading it like a shown library, so
    // the new row appears without opening that tab.
    setShownKbIds((previous) =>
      previous.includes(libraryId) ? previous : [...previous, libraryId],
    );
    ocrQueue.refresh(libraryId);
    await refresh({ silent: true });
  };

  const handleCreated = async (created: {
    id: string | null;
    name: string;
  }) => {
    setNewLibraryOpen(false);
    const next = await refresh({ silent: true });
    const id =
      created.id ??
      next?.libraries.find((library) => library.name === created.name)?.kbId ??
      null;
    if (id) selectTab(id);
  };

  const deleteBook = async (book: CatalogBook) => {
    if (!book.documentKey) return;
    await deleteKbFile(book.kbId, book.documentKey);
    await refresh({ silent: true });
  };

  const selectRow = (row: CatalogBookRow, trigger: HTMLElement) => {
    rowFocusRef.current = trigger;
    setSelectedBookId(row.book.bookId);
    replaceCatalogue({
      kb: activeLibrary?.kbId ?? kbParam,
      book: row.book.documentKey,
    });
    setShownKbIds((previous) =>
      previous.includes(row.book.kbId)
        ? previous
        : [...previous, row.book.kbId],
    );
  };

  return (
    <section
      className="tm-page-scroll kn-page-scroll"
      aria-labelledby="tm-knowledge-title"
    >
      <TmPageHead
        title={
          <h1 id="tm-knowledge-title" className="tm-chat-title">
            {t("Knowledge bases")}
          </h1>
        }
        actions={
          redirecting ? undefined : (
            <button
              type="button"
              className="tm-page-action"
              aria-haspopup="dialog"
              onClick={openNewLibrary}
            >
              <Plus size={16} strokeWidth={1.8} aria-hidden />
              <span>{t("New knowledge base")}</span>
            </button>
          )
        }
      />

      {/* The page keeps two fixed columns on a desktop whether or not a book
          is open: opening one only swaps the right column's content, so the
          list, search and tabs never move. */}
      <div className="tm-page kn-page">
        {redirecting ? (
          <div className="tm-skeleton kn-page-skeleton" aria-busy="true" />
        ) : (
          <>
            {uploadedCount !== null ? (
              <p className="kn-notice" role="status">
                {t("Uploaded {{count}} files. Recognition is running.", {
                  count: uploadedCount,
                })}
              </p>
            ) : null}
            {staleLink ? (
              <p className="kn-notice" role="status">
                {t("This knowledge base could not be found. It may have been deleted, or you may not have access.")}
              </p>
            ) : null}

            <div className="kn-layout">
              <div className="kn-main">
                <div className="kn-controls">
                  <div className="kn-tabs-row">
                    {catalog ? (
                      <KnowledgeTabs
                        tabs={tabs}
                        activeId={activeLibrary?.kbId ?? null}
                        onSelect={selectTab}
                        idPrefix={idPrefix}
                      />
                    ) : (
                      <div
                        className="kn-tablist kn-tablist-placeholder"
                        aria-hidden
                      >
                        <span />
                        <span />
                        <span />
                      </div>
                    )}
                    {/* The selected library's options end the tab row, so
                        the row spans the same width as the search row and
                        no space is reserved when there is no menu. */}
                    {activeLibrary && activeTab ? (
                      <KnowledgeLibraryMenu
                        library={activeLibrary}
                        permissions={activePermissions}
                        onChanged={refreshSilently}
                        onDeleted={() => {
                          setSelectedBookId(null);
                          setStaleLink(false);
                          router.replace("/knowledge-bases", {
                            scroll: false,
                          });
                          refreshSilently();
                        }}
                      />
                    ) : null}
                  </div>

                  <KnowledgeSearchBar
                    search={search.input}
                    onSearchChange={changeSearch}
                    discipline={discipline}
                    onDisciplineChange={changeDiscipline}
                    facets={catalog?.facets() ?? []}
                    canUpload={canUpload}
                    onUpload={openUpload}
                  />
                </div>

                <KnowledgeBookList
                  status={status}
                  catalog={catalog}
                  rows={rows}
                  pendingRows={pendingRows}
                  activeTab={activeTab}
                  idPrefix={idPrefix}
                  hasFilter={hasFilter}
                  unavailableLibrary={Boolean(
                    activeLibrary && !activeLibrary.available,
                  )}
                  canUploadHere={Boolean(
                    activeLibrary && activePermissions.canUpload,
                  )}
                  onOpen={selectRow}
                  onReupload={reuploadBook}
                  onDeleteFailed={deleteFailedBook}
                  canReupload={canReuploadRow}
                  canDeleteFailed={canReuploadRow}
                  onLoadMore={() => void loadMore()}
                  onRetry={() => void refresh({ silent: false })}
                  onClearFilters={clearFilters}
                  onNewLibrary={openNewLibrary}
                  onUpload={openUpload}
                />
                {loadingMore ? (
                  <p className="kn-loading-more" role="status">
                    {t("Loading…")}
                  </p>
                ) : null}
              </div>

              {selectedBook && selectedLibrary ? (
                <KnowledgeBookDetail
                  book={selectedBook}
                  library={selectedLibrary}
                  permissions={selectedPermissions}
                  queue={selectedQueue}
                  queueState={selectedQueueState}
                  readerHref={selectedReaderHref}
                  returnFocusRef={rowFocusRef}
                  onClose={() => {
                    setSelectedBookId(null);
                    replaceCatalogue({
                      kb: activeLibrary?.kbId ?? kbParam,
                    });
                  }}
                  onDeleted={() => deleteBook(selectedBook)}
                  onDeleteFailed={
                    selectedCanReupload && selectedFailedFileId
                      ? () =>
                          deleteFailedFile(
                            selectedBook.kbId,
                            selectedFailedFileId,
                            selectedBook,
                          )
                      : undefined
                  }
                  onReupload={
                    selectedCanReupload && selectedBook
                      ? () => {
                          setUploadTargetId(selectedBook.kbId);
                          setUploadOpen(true);
                        }
                      : undefined
                  }
                />
              ) : rows.length > 0 ? (
                <p className="kn-detail-placeholder">
                  {t("Select a book to see details")}
                </p>
              ) : null}
            </div>
          </>
        )}
      </div>

      {uploadOpen ? (
        <TmUploadDialog
          libraries={writableLibraries}
          defaultLibraryId={
            uploadTargetId ??
            (activeLibrary && activePermissions.canUpload
              ? activeLibrary.kbId
              : (writableLibraries[0]?.kbId ?? null))
          }
          returnFocusRef={uploadFocusRef}
          onClose={closeUpload}
          onUploaded={handleUploaded}
        />
      ) : null}

      {newLibraryOpen ? (
        <TmNewLibraryDialog
          initialName={newLibraryName}
          returnFocusRef={newLibraryFocusRef}
          onClose={() => setNewLibraryOpen(false)}
          onCreated={handleCreated}
        />
      ) : null}
    </section>
  );
}
