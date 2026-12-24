// Modified by the Gradus project, 2026.
import { LEARNING_HUB } from "@/lib/learning-routes";
/**
 * Model capability a feature depends on. As of the multi-user release, the only
 * per-user-grantable model capability is the LLM — embedding/search are shared
 * admin infrastructure and are never gated per user.
 */
export type Capability = "llm";

/**
 * Single source of truth mapping a workspace feature route to the model
 * capability it needs in order to function. Features absent from this list
 * require no per-user model and are always available (Knowledge, Space,
 * Memory, Notebook, Settings, …).
 *
 * Both the sidebar (to lock nav items) and the route-level CapabilityGate
 * (to lock the page itself) read from here, so a new gated feature only has
 * to be declared once.
 */
export const ROUTE_CAPABILITIES: ReadonlyArray<{
  prefix: string;
  capability: Capability;
}> = [
  { prefix: "/chat", capability: "llm" },
  { prefix: "/co-writer", capability: "llm" },
  { prefix: LEARNING_HUB, capability: "llm" },
];

/**
 * Returns the capability required for a pathname, or null if none is needed.
 * Matches on a path-segment boundary (exact, or prefix followed by "/") so a
 * sibling route like "/chatroom" can never be swallowed by the "/chat" prefix.
 */
export function capabilityForPath(pathname: string): Capability | null {
  const match = ROUTE_CAPABILITIES.find(
    (r) => pathname === r.prefix || pathname.startsWith(`${r.prefix}/`),
  );
  return match ? match.capability : null;
}

/**
 * The "ask your admin" copy for each capability, as one whole sentence (an
 * i18n key). A phrase spliced into a shared sentence left that phrase
 * untranslated in every language and mixed the two on screen.
 */
export const CAPABILITY_LOCKED_MESSAGE: Record<Capability, string> = {
  llm: "No chat model is assigned to your account yet. Ask your administrator for access.",
};
