"use client";
// Modified by the Gradus project, 2026.

import { MessagesSquare, Route } from "lucide-react";
import { useTranslation } from "react-i18next";

import { ArchivedConversationRow } from "@/components/space/ArchiveRows";
import {
  archiveCount,
  type ArchiveBuckets,
  type ArchivedConversation,
} from "@/lib/session-archive";

interface ArchivedConversationsProps {
  buckets: ArchiveBuckets;
  /** Conversation being restored right now, so its row can say so. */
  restoringId?: string | null;
  deletingId?: string | null;
  disabled?: boolean;
  onDelete?: (sessionId: string) => void;
  onOpen: (sessionId: string) => void;
  onRestore: (sessionId: string) => void;
}

/**
 * The archive, partitioned by the surface each conversation was held in.
 */
export default function ArchivedConversations({
  buckets,
  restoringId = null,
  deletingId = null,
  disabled = false,
  onDelete,
  onOpen,
  onRestore,
}: ArchivedConversationsProps) {
  const { t } = useTranslation();

  if (archiveCount(buckets) === 0) {
    return (
      <p className="px-2 py-6 text-center text-[12.5px] text-[var(--muted-foreground)]">
        {t("Nothing is archived yet.")}
      </p>
    );
  }

  const renderRow = (row: ArchivedConversation) => {
    const { session } = row;
    return (
      <ArchivedConversationRow
        key={session.session_id}
        row={row}
        restoring={restoringId === session.session_id}
        deleting={deletingId === session.session_id}
        disabled={disabled}
        onOpen={onOpen}
        onRestore={onRestore}
        onDelete={onDelete}
      />
    );
  };

  const renderPartition = (
    key: string,
    Icon: typeof Route,
    label: string,
    rows: ArchivedConversation[],
  ) =>
    rows.length > 0 ? (
      <div key={key} className="mt-5 first:mt-0">
        <div className="flex items-center gap-1.5 px-1 pb-1.5 text-[12px] font-medium text-[var(--muted-foreground)]">
          <Icon size={13} strokeWidth={1.8} className="shrink-0" />
          <span className="min-w-0 truncate">{label}</span>
          <span className="tabular-nums opacity-60">{rows.length}</span>
        </div>
        <div className="rounded-xl border border-[var(--border)]/60 px-3">
          {rows.map(renderRow)}
        </div>
      </div>
    ) : null;

  return (
    <div className="px-1 py-1">
      <p className="mb-4 px-1 text-[12px] leading-relaxed text-[var(--muted-foreground)]">
        {t(
          "Archiving a conversation only clears it out of the sidebar — nothing is deleted. Restore one here and it goes back where it was.",
        )}
      </p>
      {renderPartition(
        "chat",
        MessagesSquare,
        t("Conversations"),
        buckets.chat,
      )}
      {renderPartition("mastery", Route, t("Mastery Path"), buckets.mastery)}
    </div>
  );
}
