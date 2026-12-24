"use client";
// Modified by the Gradus project, 2026.

/**
 * The mark for whoever answers a side chat: a connected agent's glyph
 * or Dito's speech bubbles. Tabs and the
 * composer's responder menu both draw it, so a side chat looks like the one
 * it is with wherever it shows.
 */

import { Bot, MessagesSquare } from "lucide-react";
import { agentGlyph } from "@/components/agents/agent-icons";
import type { SideChatResponder } from "@/lib/side-chat";

export default function ResponderFace({
  responder,
  agents = [],
  size = 14,
}: {
  responder: SideChatResponder;
  /** Connected agents, to tell one agent's kind (and glyph) from another's. */
  agents?: { name: string; kind?: string }[];
  size?: number;
}) {
  if (responder.kind === "subagent") {
    const kind = agents.find((item) => item.name === responder.id)?.kind;
    // Held in an object: the glyph is a module constant, not a component made here.
    const glyph = { Icon: agentGlyph(kind) ?? Bot };
    return <glyph.Icon size={size} className="shrink-0" />;
  }
  return <MessagesSquare size={size} strokeWidth={1.8} className="shrink-0" />;
}
