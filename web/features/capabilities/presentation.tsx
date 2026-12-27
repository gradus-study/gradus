// Modified by the Gradus project, 2026.
import {
  BrainCircuit,
  Code2,
  FileSearch,
  Globe,
  GraduationCap,
  Lightbulb,
  MessageSquare,
  Microscope,
  Sparkles,
  type LucideIcon,
} from "lucide-react";

import type { CapabilityDescriptor } from "./model";
import { isMasteryCapability } from "@/core/turn/mastery-capability";

export { MASTERY_CAPABILITY_VALUE } from "@/core/turn/mastery-capability";

export type ToolName =
  | "brainstorm"
  | "web_search"
  | "exec"
  | "reason"
  | "paper_search";

export interface ToolDef {
  name: ToolName;
  label: string;
  icon: LucideIcon;
}

export const ALL_TOOLS: ToolDef[] = [
  { name: "brainstorm", label: "Brainstorm", icon: Lightbulb },
  { name: "web_search", label: "Web Search", icon: Globe },
  { name: "exec", label: "Execute", icon: Code2 },
  { name: "reason", label: "Reason", icon: Sparkles },
  { name: "paper_search", label: "Arxiv Search", icon: FileSearch },
];

export interface CapabilityDef {
  value: string;
  label: string;
  description: string;
  icon: LucideIcon;
  allowedTools: string[];
  secondary?: boolean;
  legacy?: boolean;
}

export interface ChatCapabilityDef extends CapabilityDef {
  allowedTools: ToolName[];
  defaultTools: ToolName[];
  /** Direct CLI/SDK capability retained for existing callers, not a browser action. */
  legacy?: boolean;
}

/** Authoritative capability catalog shared by Home and learning workspaces. */
export const CHAT_CAPABILITIES: ChatCapabilityDef[] = [
  {
    value: "",
    label: "Chat",
    description: "Flexible conversation with any tool",
    icon: MessageSquare,
    allowedTools: [
      "brainstorm",
      "web_search",
      "exec",
      "reason",
      "paper_search",
    ],
    defaultTools: [],
  },
  {
    value: "deep_research",
    label: "Research",
    description: "Comprehensive multi-agent research",
    icon: Microscope,
    allowedTools: ["web_search", "paper_search", "exec"],
    defaultTools: ["web_search", "paper_search", "exec"],
    secondary: true,
  },
  {
    value: "tm_mastery",
    label: "Mastery Path",
    description: "Mastery-based tutoring with a hard gate",
    icon: GraduationCap,
    // The tutor runs its own loop, but on the same tool surface a chat turn
    // gets: entering a course must not quietly take away a tool the learner
    // turned on for themselves. Keep this in step with Chat's list above.
    allowedTools: [
      "brainstorm",
      "web_search",
      "exec",
      "reason",
      "paper_search",
    ],
    defaultTools: [],
    // Not offered in Home's action menu: it is the Mastery workspace's own
    // loop, selected by being there rather than picked from a list.
    legacy: true,
  },
  {
    // Historical/direct-call identity kept so old sessions and existing
    // CLI/SDK callers retain their presentation and backend builtin.
    value: "mastery_path",
    label: "Mastery Path",
    description: "Mastery-based tutoring with a hard gate",
    icon: GraduationCap,
    allowedTools: [
      "brainstorm",
      "web_search",
      "exec",
      "reason",
      "paper_search",
    ],
    defaultTools: [],
    legacy: true,
  },
];

export const VISIBLE_CHAT_CAPABILITIES = CHAT_CAPABILITIES.filter(
  (capability) => !capability.legacy,
);

/** Actions offered inside Mastery; workspace identity is separate. */
export const WORKSPACE_CHAT_CAPABILITIES = CHAT_CAPABILITIES.filter(
  (capability) => !isMasteryCapability(capability.value),
);

export function getChatCapability(value: string | null): ChatCapabilityDef {
  return (
    CHAT_CAPABILITIES.find(
      (capability) => capability.value === (value || ""),
    ) ?? CHAT_CAPABILITIES[0]
  );
}

const UNKNOWN_PRESENTATION: Omit<
  ChatCapabilityDef,
  "value" | "label" | "description"
> = {
  icon: BrainCircuit,
  allowedTools: [],
  defaultTools: [],
  secondary: true,
};

function humanizeCapabilityId(id: string): string {
  return id
    .split(/[_-]+/)
    .filter(Boolean)
    .map((part) => `${part.charAt(0).toUpperCase()}${part.slice(1)}`)
    .join(" ");
}

export function mergeCapabilityPresentations(
  capabilities: readonly CapabilityDescriptor[],
): ChatCapabilityDef[] {
  const byId = new Map(
    CHAT_CAPABILITIES.map((entry) => [entry.value || "chat", entry] as const),
  );

  return capabilities
    .filter((capability) => capability.available)
    .map((capability) => {
      const known = byId.get(capability.id);
      if (known) {
        return {
          ...known,
          allowedTools: [...known.allowedTools],
          defaultTools: [...known.defaultTools],
        };
      }
      // Extension manifests routinely set ``name`` to the capability id, so
      // A manifest name only wins when it says something the id does not; the
      // humanized form is also what the locale files key on.
      const humanized = humanizeCapabilityId(capability.id);
      const manifestName =
        typeof capability.manifest?.name === "string"
          ? capability.manifest.name.trim()
          : "";
      const label =
        manifestName && manifestName !== capability.id
          ? manifestName
          : humanized;
      return {
        ...UNKNOWN_PRESENTATION,
        value: capability.id,
        label,
        description:
          typeof capability.manifest?.description === "string"
            ? capability.manifest.description
            : "Extension capability",
        allowedTools: [],
        defaultTools: [],
      };
    });
}

export function visibleCapabilityPresentations(
  capabilities: readonly ChatCapabilityDef[],
): ChatCapabilityDef[] {
  const catalogOrder = new Map(
    CHAT_CAPABILITIES.map((capability, index) => [capability.value, index]),
  );

  return capabilities
    .filter(
      (capability) =>
        !capability.legacy,
    )
    .map((capability, sourceIndex) => ({ capability, sourceIndex }))
    .sort((left, right) => {
      const leftOrder = catalogOrder.get(left.capability.value);
      const rightOrder = catalogOrder.get(right.capability.value);
      if (leftOrder === undefined && rightOrder === undefined) {
        return left.sourceIndex - right.sourceIndex;
      }
      if (leftOrder === undefined) return 1;
      if (rightOrder === undefined) return -1;
      return leftOrder - rightOrder;
    })
    .map(({ capability }) => capability);
}
