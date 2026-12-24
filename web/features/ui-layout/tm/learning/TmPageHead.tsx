// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import type { ReactNode } from "react";

import { PageBarSlot } from "@/components/layout/PageChrome";

/**
 * A Gradus page's header, the same as the chat page's: what is open on the
 * left (a title, or the way back) and the page's actions on the right. On a
 * wide screen both go up into the top bar; on a phone they stay in this row.
 */
export function TmPageHead({ title, actions }: { title: ReactNode; actions?: ReactNode }) {
  return (
    <div className="tm-chat-head tm-page-head">
      <PageBarSlot name="instance" className="tm-chat-head-instance">
        {title}
      </PageBarSlot>
      {actions ? (
        <PageBarSlot name="actions" className="tm-chat-head-actions">
          {actions}
        </PageBarSlot>
      ) : null}
    </div>
  );
}
