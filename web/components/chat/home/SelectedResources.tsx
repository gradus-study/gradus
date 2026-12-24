"use client";
// Modified by the Gradus project, 2026.
/* eslint-disable @next/next/no-img-element -- Local attachment previews use object URLs. */
import { useState } from "react";
import { AnimatePresence, m as motion, useReducedMotion } from "framer-motion";
import { Pin, TriangleAlert, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useResourceReuse, ResourceReuseControl } from "./ResourceReuse";
import type { ContextTreeItem } from "./ContextReferenceTree";
import type { ResourceKind } from "@/lib/resource-reuse";
import Tooltip from "@/shared/ui/Tooltip";

const kinds: Record<string, ResourceKind> = {
  file: "attachments",
  hist: "chat_history",
  agent: "my_agents",
  q: "question_bank",
  kb: "knowledge",
  persona: "persona",
};
export default function SelectedResources({
  items,
}: {
  items: ContextTreeItem[];
}) {
  const { t } = useTranslation();
  const reuse = useResourceReuse();
  const reduced = useReducedMotion();
  const [expanded, setExpanded] = useState(false);
  const [editFiles, setEditFiles] = useState(false);
  if (!items.length) return null;
  // A file on its way is never folded away.
  const visible = expanded
    ? items
    : items.filter((item, index) => index < 4 || (item.upload && item.upload.state !== "stored"));
  return (
    <div className="px-3 pt-2.5 pb-1" aria-label={t("Selected resources")}>
      <div className="flex flex-wrap gap-1.5">
        <AnimatePresence initial={false}>
          {visible.map((item) => {
            const kind = kinds[item.key.split("-")[0]];
            const repeat = kind && reuse?.policy[kind];
            return (
              <motion.div
                key={item.key}
                layout="position"
                initial={{ opacity: 0, scale: reduced ? 1 : 0.96 }}
                animate={{ opacity: 1, scale: 1 }}
                exit={{ opacity: 0, scale: reduced ? 1 : 0.96 }}
                transition={{ duration: reduced ? 0 : 0.14 }}
                className="inline-flex max-w-[240px] items-center gap-1 rounded-lg border border-[var(--border)] bg-[var(--muted)]/35 px-2 py-1 text-[11px]"
              >
                <button
                  type="button"
                  disabled={!item.onClick}
                  onClick={item.onClick}
                  aria-label={`${item.kind} · ${item.label}`}
                  className="flex min-w-0 items-center gap-1.5 text-left disabled:cursor-default"
                >
                  {item.thumbnailUrl ? (
                    <img
                      src={item.thumbnailUrl}
                      alt=""
                      className="h-4 w-4 rounded object-cover"
                    />
                  ) : item.upload?.state === "failed" ? (
                    <TriangleAlert size={12} className="shrink-0 text-[var(--warning)]" />
                  ) : (
                    <item.icon
                      size={12}
                      className="shrink-0 text-[var(--primary)]"
                    />
                  )}
                  <span className="truncate">{item.label}</span>
                </button>
                {item.upload?.state === "uploading" ? (
                  <span
                    role="progressbar"
                    aria-label={`${t("Uploading")} ${item.label}`}
                    aria-valuenow={item.upload.percent}
                    className="shrink-0 tabular-nums text-[var(--primary)]"
                  >
                    {item.upload.percent}%
                  </span>
                ) : (
                <Tooltip label={t(repeat ? "Every turn" : "This turn only")} side="top">
                  <span
                    role="img"
                    aria-label={t(repeat ? "Every turn" : "This turn only")}
                    className="shrink-0 text-[var(--muted-foreground)]"
                  >
                    {repeat ? (
                      <Pin size={11} aria-hidden="true" />
                    ) : (
                      <span className="text-[10px]">{t("This turn only")}</span>
                    )}
                  </span>
                </Tooltip>
                )}
                {item.onRemove && (
                  <Tooltip label={`${t("Remove")} ${item.label}`} side="top">
                    <button
                      type="button"
                      aria-label={`${t("Remove")} ${item.label}`}
                      onClick={item.onRemove}
                      className="rounded p-0.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
                    >
                      <X size={12} />
                    </button>
                  </Tooltip>
                )}
              </motion.div>
            );
          })}
        </AnimatePresence>
        {(expanded || visible.length < items.length) && items.length > 4 && (
          <button
            type="button"
            onClick={() => setExpanded(!expanded)}
            className="rounded-lg px-2 text-[11px] text-[var(--muted-foreground)] hover:bg-[var(--muted)]"
          >
            {expanded ? t("Collapse") : `+${items.length - visible.length}`}
          </button>
        )}
        {items.some((item) => item.key.startsWith("file-")) && (
          <button
            type="button"
            onClick={() => setEditFiles(!editFiles)}
            className="rounded-lg px-2 text-[11px] text-[var(--muted-foreground)] hover:bg-[var(--muted)]"
          >
            {t("Attachment options")}
          </button>
        )}
      </div>
      {editFiles && (
        <div className="mt-1.5">
          <ResourceReuseControl kind="attachments" />
        </div>
      )}
    </div>
  );
}
