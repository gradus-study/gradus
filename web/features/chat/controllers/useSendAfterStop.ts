// MIT-licensed project file (not derived from DeepTutor sources).
import { type RefObject, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

interface Wait {
  conversation: number;
  /** Goes out as a message whatever the tutor asks. */
  asMessage: boolean;
  /** The other version is over. */
  isFree: boolean;
}

/**
 * A message written below one version while another is still being answered waits here until that
 * one has stopped. It stays in the composer when the other does not stop, or when another
 * conversation is opened.
 */
export function useSendAfterStop({
  prepareSend,
  conversation,
  sendRef,
}: {
  /** Stops the other version. Undefined when nothing has to stop. */
  prepareSend?: () => Promise<boolean> | undefined;
  /** Changes with the conversation the composer writes to. */
  conversation: number;
  sendRef: RefObject<(options: { asMessage: boolean }) => void>;
}): {
  waiting: boolean;
  /** False when nothing has to stop, so the message can go out now. */
  wait: (options: { asMessage: boolean }) => boolean;
  cancel: () => void;
} {
  const [wait, setWait] = useState<Wait | null>(null);
  const currentRef = useRef<Wait | null>(null);
  const waiting = wait !== null && wait.conversation === conversation;
  if (wait && !waiting) setWait(null);

  const cancel = useCallback(() => {
    currentRef.current = null;
    setWait(null);
  }, []);
  useLayoutEffect(() => () => {
    currentRef.current = null;
  }, [conversation]);

  const start = useCallback(({ asMessage }: { asMessage: boolean }) => {
    const free = prepareSend?.();
    if (!free) return false;
    const own: Wait = { conversation, asMessage, isFree: false };
    currentRef.current = own;
    setWait(own);
    void free.then((isFree) => {
      if (currentRef.current !== own) return;
      if (isFree) setWait({ ...own, isFree });
      else cancel();
    });
    return true;
  }, [cancel, conversation, prepareSend]);

  // After a render, because a waiting message can have started the next answer meanwhile.
  useEffect(() => {
    if (!waiting || !wait.isFree) return;
    let isCurrent = true;
    queueMicrotask(() => {
      if (!isCurrent || !currentRef.current) return;
      cancel();
      sendRef.current({ asMessage: wait.asMessage });
    });
    return () => {
      isCurrent = false;
    };
  }, [cancel, sendRef, wait, waiting]);

  return { waiting, wait: start, cancel };
}
