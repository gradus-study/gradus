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
import { pageAccount } from "@/lib/recovery-principal";
import {
  addToWorkspaceDraft,
  conversationDraftLocation,
  type DraftAttachment,
  type WorkspaceDraftLocation,
} from "@/lib/workspace-drafts";
import {
  attachmentRejectionMessage,
  fileToPendingAttachment,
  type PendingAttachment,
  pendingUpload,
  prepareAttachmentFiles,
  selectAttachmentFiles,
  toDraftAttachment,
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

/** The composer while it shows one conversation. */
interface Place {
  /** Of its draft; null where a composer has none. */
  draft: WorkspaceDraftLocation | null;
  items: PendingAttachment[];
  isLeft: boolean;
}

const isSameDraft = (a: Place, b: Place) =>
  Boolean(a.draft && b.draft) &&
  a.draft!.pathname === b.draft!.pathname &&
  a.draft!.workspaceId === b.draft!.workspaceId &&
  a.draft!.account === b.draft!.account;

/**
 * Adds files to a composer's attachments: photos are redrawn, limits applied, uploads started.
 * A photo that is ready only after the student has gone on to another conversation goes to the
 * draft of the one it was added in.
 */
export function useAttachmentIntake({
  attachments,
  setAttachments,
  conversation,
  limits,
  showError,
  t,
}: {
  attachments: PendingAttachment[];
  setAttachments: Dispatch<SetStateAction<PendingAttachment[]>>;
  /** The one shown, for a composer that keeps drafts: `number` stays the same when a new one gets
   *  its id. */
  conversation?: { number: number; sessionId: string };
  limits: AttachmentLimits;
  showError: (message: string) => void;
  t: TFunction;
}): {
  preparing: boolean;
  addFiles: (files: File[]) => Promise<void>;
  /** Put the attachments of a saved draft back; those that are gone are named. */
  restore: (items: DraftAttachment[]) => Promise<void>;
} {
  /** Files being prepared, by the conversation they were added in. */
  const [batches, setBatches] = useState<{ number?: number; sessionId?: string }[]>([]);
  const number = conversation?.number;
  const sessionId = conversation?.sessionId;
  // Redrawing takes seconds; the total is checked against the list as it is afterwards.
  const current = useRef<Place>({ draft: null, items: attachments, isLeft: false });
  useLayoutEffect(() => {
    const place: Place = { draft: null, items: [], isLeft: false };
    current.current = place;
    return () => {
      place.isLeft = true;
    };
  }, [number]);
  useLayoutEffect(() => {
    if (sessionId !== undefined) current.current.draft = conversationDraftLocation(sessionId);
  }, [number, sessionId]);
  useLayoutEffect(() => {
    current.current.items = attachments;
  }, [attachments, number]);

  const add = useCallback(
    (items: PendingAttachment[]) => {
      if (!items.length) return;
      current.current.items = [...current.current.items, ...items];
      setAttachments((prev) => [...prev, ...items]);
    },
    [setAttachments],
  );

  const addFiles = useCallback(
    async (files: File[]) => {
      if (!files.length) return;
      const place = current.current;
      const account = pageAccount();
      const isWanted = () => !place.isLeft || (place.draft !== null && pageAccount() === account);
      const batch = { number, sessionId };
      setBatches((all) => [...all, batch]);
      try {
        const { prepared, unreadable } = await prepareAttachmentFiles(files, isWanted);
        if (!isWanted()) return;
        // The student may have come back meanwhile.
        const isShown = !current.current.isLeft &&
          (current.current === place || isSameDraft(current.current, place));
        const { accepted, rejected } = selectAttachmentFiles(
          prepared,
          newFiles(isShown ? current.current.items : place.items),
          limits,
        );
        const problems = [...unreadable, ...rejected];
        if (problems.length) showError(attachmentRejectionMessage(problems, limits, t));
        const items = accepted.map(fileToPendingAttachment);
        if (isShown) add(items);
        else if (items.length) {
          place.items = [...place.items, ...items];
          const attachments = items.map(toDraftAttachment);
          await addToWorkspaceDraft({ text: "", attachments }, place.draft!).catch(() => {
            showError(
              t("These files were not kept. Please add them again: {{names}}", {
                names: items.map((item) => item.filename).join(", "),
              }),
            );
          });
        }
      } finally {
        setBatches((all) => all.filter((item) => item !== batch));
      }
    },
    [add, limits, number, sessionId, showError, t],
  );

  const restore = useCallback(
    async (items: DraftAttachment[]) => {
      const place = current.current;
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
      if (place.isLeft) return;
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

  const preparing = batches.some(
    (batch) => batch.number === number || batch.sessionId === sessionId,
  );
  return { preparing, addFiles, restore };
}
