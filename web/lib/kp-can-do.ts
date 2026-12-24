"use client";

// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The “what the learner can do” sentence on a knowledge point.
 *
 * The product path reads one thing only: the API payload's optional `can_do`. When the
 * field is missing the point shows its name alone; nothing is read from the browser.
 *
 * A demo-only bridge while the server does not store `can_do`; delete it once it does.
 * When `NEXT_PUBLIC_KP_CAN_DO_DEMO` is set at build/start time to a JSON object of
 * knowledge-point id -> sentence, those sentences fill the gap for the demo. Unset, the bridge is
 * inert; malformed JSON is ignored.
 */

const EMPTY: Record<string, string> = {};

export interface CanDoPoint {
  id?: string;
  can_do?: string;
}

function parseOverlay(raw: string | null): Record<string, string> {
  if (!raw) return EMPTY;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return EMPTY;
    const out: Record<string, string> = {};
    for (const [id, value] of Object.entries(parsed)) {
      if (id && typeof value === "string" && value.trim()) out[id] = value.trim();
    }
    return out;
  } catch {
    return EMPTY;
  }
}

let cachedRaw: string | undefined;
let cachedValue: Record<string, string> = EMPTY;

/**
 * The demo overlay from the build-time environment: knowledge-point id -> sentence.
 *
 * The `process.env.NEXT_PUBLIC_…` member access must stay literal so Next inlines the value when
 * the app is built; with nothing set this returns an empty map and callers see the API field only.
 */
export function demoCanDoOverlay(): Readonly<Record<string, string>> {
  const raw = process.env.NEXT_PUBLIC_KP_CAN_DO_DEMO ?? "";
  if (raw !== cachedRaw) {
    cachedRaw = raw;
    cachedValue = parseOverlay(raw);
  }
  return cachedValue;
}

/**
 * The sentence to show for one point, or `""` when there is none — callers then render the name
 * alone. The payload wins so a stored field takes over without touching the pages.
 */
export function canDoText(
  point: CanDoPoint,
  overlay: Readonly<Record<string, string>> = {},
): string {
  const own = typeof point.can_do === "string" ? point.can_do.trim() : "";
  if (own) return own;
  return point.id ? (overlay[point.id] ?? "") : "";
}
