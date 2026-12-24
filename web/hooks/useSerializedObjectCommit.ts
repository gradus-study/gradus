// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useRef, useState } from "react";
import { createSerialQueue } from "@/lib/serial-queue";

/**
 * Serializes whole-object commits so concurrent field edits merge against the
 * latest server-confirmed snapshot rather than a stale render closure.
 */
export function useSerializedObjectCommit<T>() {
  const serverRef = useRef<T | null>(null);
  const [enqueue] = useState(() => createSerialQueue());

  const setServerValue = useCallback((value: T | null) => {
    serverRef.current = value;
  }, []);

  const commitWithLatest = useCallback(
    async <R = T>(
      task: (current: T) => Promise<{ saved: T; result?: R }>,
    ): Promise<R | undefined> => {
      return enqueue(async () => {
        const current = serverRef.current;
        if (!current) return undefined;
        const { saved, result } = await task(current);
        serverRef.current = saved;
        return result;
      });
    },
    [enqueue],
  );

  return { serverRef, setServerValue, commitWithLatest };
}
