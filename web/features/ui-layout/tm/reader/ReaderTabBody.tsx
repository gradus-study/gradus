// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useMemo } from "react";

import {
  createReaderDataSource,
  READER_SOURCE_PARAM,
  type ReaderTabTarget,
} from "@/lib/reader";

import { ReaderScreen } from "./ReaderScreen";

export interface ReaderTabBodyProps {
  target: ReaderTabTarget;
  userId: string | null;
  onPageChange: (pageId: string) => void;
  onOpenInLibrary: (pageId: string) => void;
  /** Absent for a book that has no catalogue entry. */
  onViewInLibrary?: () => void;
  onBack: () => void;
}

/**
 * The side panel's reader tab: the same surface and preference stores as the
 * full-screen route, only narrower. It always opens at the cited page and
 * marks that page until the learner scrolls away from it.
 */
export function ReaderTabBody({
  target,
  userId,
  onPageChange,
  onOpenInLibrary,
  onViewInLibrary,
  onBack,
}: ReaderTabBodyProps) {
  const source = target.source?.trim() || null;
  const dataSource = useMemo(
    () =>
      createReaderDataSource(
        { get: (key) => (key === READER_SOURCE_PARAM ? source : null) },
        target.bookId,
      ),
    [source, target.bookId],
  );
  const citedPageId = target.citedPageId?.trim() || target.pageId?.trim() || null;
  const initialPageId = target.pageId?.trim() || citedPageId;

  return (
    <ReaderScreen
      bookId={target.bookId}
      dataSource={dataSource}
      initialPageId={initialPageId}
      citedPageId={citedPageId}
      userId={userId}
      compact
      onBack={onBack}
      onPageChange={onPageChange}
      onOpenInLibrary={onOpenInLibrary}
      onViewInLibrary={onViewInLibrary}
    />
  );
}
