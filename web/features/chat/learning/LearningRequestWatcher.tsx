"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useSearchParams } from "next/navigation";
import { Suspense, useEffect } from "react";

import { learningChatRequest } from "@/lib/learning-routes";

type LearningRequest = ReturnType<typeof learningChatRequest>;

/** A stable key for what a `/chat` URL asks a new conversation to be. */
export function learningRequestKey(request: LearningRequest): string {
  return request ? `learning:${request.pathId ?? ""}:${request.kind}` : "normal";
}

function Watch({ onChange }: { onChange: (request: LearningRequest) => void }) {
  const search = useSearchParams();
  const request = learningChatRequest(search);
  const key = learningRequestKey(request);
  useEffect(() => {
    onChange(request);
    // The key carries everything the request says.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, onChange]);
  return null;
}

/**
 * Reports what the `/chat` URL asks a new conversation to be:
 * `?mode=learning[&path=…][&kind=…]` for learning mode, nothing for normal
 * mode. Its own Suspense boundary keeps the search params from holding back
 * the chat page's first render.
 */
export function LearningRequestWatcher({ onChange }: { onChange: (request: LearningRequest) => void }) {
  return (
    <Suspense fallback={null}>
      <Watch onChange={onChange} />
    </Suspense>
  );
}
