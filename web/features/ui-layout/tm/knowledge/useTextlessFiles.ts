// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { listKnowledgeBaseFiles } from "@/features/knowledge/api/client";

import type { KnowledgeCatalog } from "./catalog-model";

/**
 * A new file counts as a book before it has been read, and one that never
 * enters recognition changes no number once it has.
 */
const ASK_AGAIN_MS = 60_000;

/** Persistent document ids by library id. */
type NamesByLibrary = ReadonlyMap<string, ReadonlySet<string>>;

/**
 * The catalogue with the student's own files marked that were stored without
 * searchable text or are still being read. The catalogue does not say so
 * itself; a library is asked again when its number of books or its recognition
 * changes, with every new snapshot while files are being read, and otherwise
 * with the first one after `ASK_AGAIN_MS`.
 */
export function useTextlessFiles(
  catalog: KnowledgeCatalog | null,
  /** The library on screen; null for all of them. */
  kbId: string | null,
): KnowledgeCatalog | null {
  const [textless, setTextless] = useState<NamesByLibrary>(() => new Map());
  const [processing, setProcessing] = useState<NamesByLibrary>(() => new Map());
  const alive = useRef(true);
  const requests = useRef(0);
  /** The state of each library when it was last asked, and when that was. */
  const asked = useRef(
    new Map<string, { state: string; at: number; busy: boolean }>(),
  );
  /** The newest request that was answered; an older one says nothing new. */
  const answered = useRef(new Map<string, number>());

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  useEffect(() => {
    for (const library of catalog?.libraries ?? []) {
      const id = library.kbId;
      if (library.source !== "user" || !library.available) continue;
      if (kbId && id !== kbId) continue;
      const state = JSON.stringify([library.bookCount, library.ocr]);
      const last = asked.current.get(id);
      const now = Date.now();
      if (last?.state === state && !last.busy && now - last.at < ASK_AGAIN_MS) {
        continue;
      }
      const asking = { state, at: now, busy: false };
      asked.current.set(id, asking);
      const request = ++requests.current;
      void listKnowledgeBaseFiles(id, { force: true }).then(
        (files) => {
          if (!alive.current || (answered.current.get(id) ?? 0) > request) return;
          answered.current.set(id, request);
          const namesOf = (mark: "textless" | "processing") =>
            new Set(files.flatMap((file) => file.type === "file" && file[mark] ? [file.document_id] : []));
          const unread = namesOf("processing");
          asking.busy = unread.size > 0;
          setTextless((previous) => new Map(previous).set(id, namesOf("textless")));
          setProcessing((previous) => new Map(previous).set(id, unread));
        },
        () => {
          // The last known marks stay, and the next snapshot asks again.
          if (asked.current.get(id) === asking) asked.current.delete(id);
        },
      );
    }
  }, [catalog, kbId]);

  return useMemo(
    () => catalog?.withTextless(textless).withProcessing(processing) ?? null,
    [catalog, processing, textless],
  );
}
