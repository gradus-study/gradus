"use client";
// Modified by the Gradus project, 2026.

import type { StreamEvent } from "@/features/chat/model/protocol";
import SubagentTabBody from "./SubagentTabBody";

export default function ConsultationTabBody({
  tabEvents,
  sessionId,
}: {
  tabEvents: StreamEvent[];
  sessionId: string | null;
}) {
  return <SubagentTabBody tabEvents={tabEvents} sessionId={sessionId} />;
}
