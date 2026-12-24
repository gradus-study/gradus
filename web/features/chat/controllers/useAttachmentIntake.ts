// MIT-licensed project file (not derived from DeepTutor sources).
import {
  type Dispatch,
  type SetStateAction,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type { TFunction } from "i18next";
import { uploadExists } from "@/features/chat/api/file-uploads";
import type { AttachmentLimits } from "@/lib/attachment-limits";
import { inlineFile, inlineText } from "@/lib/inline-files";
import { QUOTE_ATTACHMENT_FILENAME, quoteAttachment } from "@/lib/quote-attachments";
import type { DraftAttachment } from "@/lib/workspace-drafts";
import {
  attachmentRejectionMessage,
  fileToPendingAttachment,
  type PendingAttachment,
  pendingUpload,
  prepareAttachmentFiles,
  selectAttachmentFiles,
} from "./pending-attachments";

/** What the server already has from earlier messages does not count as new. */
function newFiles(items: PendingAttachment[]): { bytes: number; photos: number } {
  const files = items.filter((item) => !item.sent);
  return {
    bytes: files.reduce((total, item) => total + (item.size ?? 0), 0),
    photos: files.filter((item) => item.type === "image").length,
  };
}

/** Drafts of older pages hold a quote as a small Markdown file. */
function inlineQuote({ filename, base64 }: DraftAttachment): PendingAttachment | null {
  return filename === QUOTE_ATTACHMENT_FILENAME && base64
    ? quoteAttachment(inlineText(base64))
    : null;
}

/** A draft's attachment as the composer holds it; null when only its name is left. */
function keptAttachment(item: DraftAttachment): PendingAttachment | null {
  if (item.text) return quoteAttachment(item.text);
  if (item.base64) return inlineQuote(item);
  const { type = "file", filename, size, mimeType, uploadKey, stored, sent } = item;
  const kept = { type, filename, size, mimeType };
  if (sent) return { ...kept, sent };
  const running = { ...kept, uploadKey };
  // Known only on the page that started it; elsewhere an unfinished upload is gone.
  if (pendingUpload(running)) return running;
  return stored ? { ...kept, stored } : null;
}

/**
 * Adds files to a composer's attachments: photos are redrawn, limits applied, uploads started.
 * `cancel` drops the photos in progress when the composer moves on to another conversation;
 * uploads that have started go on for its draft.
 */
export function useAttachmentIntake({
  attachments,
  setAttachments,
  limits,
  showError,
  t,
}: {
  attachments: PendingAttachment[];
  setAttachments: Dispatch<SetStateAction<PendingAttachment[]>>;
  limits: AttachmentLimits;
  showError: (message: string) => void;
  t: TFunction;
}): {
  preparing: boolean;
  addFiles: (files: File[]) => Promise<void>;
  /** Put the attachments of a saved draft back; those that are gone are named. */
  restore: (items: DraftAttachment[]) => Promise<void>;
  cancel: () => void;
} {
  const [batches, setBatches] = useState(0);
  // Redrawing takes seconds; the total is checked against the list as it is afterwards.
  const latest = useRef(attachments);
  useLayoutEffect(() => {
    latest.current = attachments;
  }, [attachments]);

  const current = useRef({ active: true });
  const cancel = useCallback(() => {
    current.current.active = false;
    current.current = { active: true };
    setBatches(0);
  }, []);
  useEffect(() => {
    current.current = { active: true };
    return () => {
      current.current.active = false;
    };
  }, []);

  const add = useCallback(
    (items: PendingAttachment[]) => {
      if (!items.length) return;
      latest.current = [...latest.current, ...items];
      setAttachments((prev) => [...prev, ...items]);
    },
    [setAttachments],
  );

  const addFiles = useCallback(
    async (files: File[]) => {
      if (!files.length) return;
      const intake = current.current;
      setBatches((count) => count + 1);
      try {
        const { prepared, unreadable } = await prepareAttachmentFiles(files, () => intake.active);
        if (!intake.active) return;
        const { accepted, rejected } = selectAttachmentFiles(
          prepared,
          newFiles(latest.current),
          limits,
        );
        const problems = [...unreadable, ...rejected];
        if (problems.length) showError(attachmentRejectionMessage(problems, limits, t));
        add(accepted.map(fileToPendingAttachment));
      } finally {
        // A cancelled batch is no longer counted.
        if (intake.active) setBatches((count) => count - 1);
      }
    },
    [add, limits, showError, t],
  );

  const restore = useCallback(
    async (items: DraftAttachment[]) => {
      const intake = current.current;
      const kept = items.map(keptAttachment);
      add(kept.filter((item) => item !== null));
      const missing: string[] = [];
      const inline: File[] = [];
      items.forEach((item, index) => {
        if (kept[index]) return;
        const file = inlineFile(item);
        if (file) inline.push(file);
        else missing.push(item.filename);
      });
      const [gone] = await Promise.all([
        Promise.all(
          kept.map(async (item) => {
            const id = item?.stored?.id;
            return id && !(await uploadExists(id)) ? item : null;
          }),
        ),
        addFiles(inline),
      ]);
      if (!intake.active) return;
      const expired = gone.filter((item) => item !== null);
      if (expired.length) setAttachments((prev) => prev.filter((item) => !expired.includes(item)));
      const names = [...missing, ...expired.map((item) => item.filename)];
      if (names.length) {
        showError(
          t("These files were not kept. Please add them again: {{names}}", {
            names: names.join(", "),
          }),
        );
      }
    },
    [add, addFiles, setAttachments, showError, t],
  );

  return { preparing: batches > 0, addFiles, restore, cancel };
}
