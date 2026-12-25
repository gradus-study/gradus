"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { LoaderCircle, TriangleAlert } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { UploadState } from "@/features/chat/controllers/uploads";

type FailedUpload = Extract<UploadState, { state: "failed" }>;

export interface UploadProblem {
  key: string;
  filename: string;
  problem: FailedUpload;
  onRetry?: () => void;
  onRemove: () => void;
}

const ACTION =
  "min-h-6 shrink-0 rounded px-1.5 font-medium text-[var(--primary)] hover:bg-[var(--muted)] focus-visible:outline focus-visible:outline-2";

function reasonOf(problem: FailedUpload, t: (key: string) => string): string {
  if (problem.message) return problem.message;
  switch (problem.failure) {
    case "expired":
      return t("Not sent within 24 hours, so it was removed. Upload it again.");
    case "signed_out":
      return t("Your sign-in has expired. Please sign in again, then retry.");
    default:
      return t("The upload was interrupted. Check your connection and retry.");
  }
}

/** Files that did not arrive, each with its way out, and what the message waits for. */
export default function ComposerUploads({
  problems,
  waiting,
  onCancelWaiting,
}: {
  problems: UploadProblem[];
  waiting: "uploads" | "otherVersion" | null;
  onCancelWaiting: () => void;
}) {
  const { t } = useTranslation();
  if (!problems.length && !waiting) return null;
  return (
    <div className="space-y-1 px-4 pb-1 pt-1.5 text-[12px] leading-relaxed">
      {problems.map(({ key, filename, problem, onRetry, onRemove }) => (
        <div key={key} role="alert" className="flex items-start gap-1.5">
          <TriangleAlert
            size={13}
            aria-hidden="true"
            className="mt-[3px] shrink-0 text-[var(--warning)]"
          />
          <span className="min-w-0 flex-1 break-words text-[var(--foreground)]">
            <span className="font-medium">{filename}</span>{" "}
            <span className="text-[var(--muted-foreground)]">{reasonOf(problem, t)}</span>
          </span>
          {onRetry ? (
            <button type="button" className={ACTION} onClick={onRetry}>
              {t("Retry")}
            </button>
          ) : null}
          <button
            type="button"
            className={ACTION}
            onClick={onRemove}
            aria-label={`${t("Remove")} ${filename}`}
          >
            {t("Remove")}
          </button>
        </div>
      ))}
      {waiting ? (
        <div role="status" className="flex items-center gap-1.5">
          <LoaderCircle
            size={13}
            aria-hidden="true"
            className="shrink-0 animate-spin text-[var(--primary)]"
          />
          <span className="min-w-0 flex-1 text-[var(--muted-foreground)]">
            {waiting === "uploads"
              ? t("Files are uploading. The message is sent when they are done.")
              : t("The other version is being stopped. Your message is sent after that.")}
          </span>
          <button type="button" className={ACTION} onClick={onCancelWaiting}>
            {t("Don't send yet")}
          </button>
        </div>
      ) : null}
    </div>
  );
}
