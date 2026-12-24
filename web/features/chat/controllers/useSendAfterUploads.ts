// MIT-licensed project file (not derived from DeepTutor sources).
import { type RefObject, useCallback, useEffect, useState } from "react";

interface Wait {
  conversation: number;
  /** Goes out as a message whatever the tutor asks: its answer was refused. */
  asMessage: boolean;
}

/**
 * A message sent before its files have arrived waits here and goes out with the last of them.
 * When one fails, another conversation is opened or the tutor asks something, it stays in the
 * composer: sent now, it would become the answer.
 */
export function useSendAfterUploads({
  running,
  failed,
  conversation,
  questionOpen,
  sendRef,
}: {
  running: boolean;
  failed: boolean;
  /** Changes with the conversation the composer writes to. */
  conversation: number;
  /** The tutor waits for an answer. */
  questionOpen: boolean;
  sendRef: RefObject<(options: { asMessage: boolean }) => void>;
}): { waiting: boolean; wait: (options: { asMessage: boolean }) => void; cancel: () => void } {
  const [wait, setWait] = useState<Wait | null>(null);
  const waiting =
    wait !== null && wait.conversation === conversation && (wait.asMessage || !questionOpen);
  // For good: the question may be answered while the files still upload.
  if (wait && !waiting) setWait(null);

  useEffect(() => {
    if (!waiting || running) return;
    let current = true;
    queueMicrotask(() => {
      if (!current) return;
      setWait(null);
      if (!failed) sendRef.current({ asMessage: wait.asMessage });
    });
    return () => {
      current = false;
    };
  }, [failed, running, sendRef, wait, waiting]);

  const start = useCallback(
    ({ asMessage }: { asMessage: boolean }) => setWait({ conversation, asMessage }),
    [conversation],
  );
  const cancel = useCallback(() => setWait(null), []);
  return { waiting, wait: start, cancel };
}
